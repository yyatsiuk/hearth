"""Exercise grader regressions independently of sibling source packages."""

import importlib
import socket
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest

from hearth.cars.analysis import analyze
from hearth.cars.contracts import Batch, CarQuery, Claim, Coverage, ReadTarget, Ref, Row
from hearth.cars.render import render
from hearth.models import Document

ROOT = Path(__file__).resolve().parents[4] / "evals" / "cars"
URL = "https://carsandbids.com/past-auctions/"
READ_AT = datetime(2026, 11, 26, 0, 45, tzinfo=UTC)


@pytest.fixture
def modules(monkeypatch: pytest.MonkeyPatch) -> dict[str, ModuleType]:
    monkeypatch.syspath_prepend(str(ROOT))
    return {
        name: importlib.import_module(name)
        for name in ("checks", "gold", "panel", "replay", "transport")
    }


class AuctionFixture:
    """Minimal synthetic source parser, using the same injection contract as normal providers."""

    key = "cars_bids"

    def matches(self, url: str) -> bool:
        return url == URL

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        return ()

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        maker, state, price = doc.markdown.splitlines()
        ref = Ref(source=self.key, url=target.url, read_at=doc.fetched_at, locator="lot 42")
        row = Row(
            key="cars_bids/42",
            kind="lot",
            refs=(ref,),
            claims=(
                Claim(field="make", value=maker, unit=None, refs=(ref,)),
                Claim(field="year", value=1989, unit=None, refs=(ref,)),
                Claim(field="model", value="318i", unit=None, refs=(ref,)),
                Claim(field="auction_state", value=state, unit=None, refs=(ref,)),
                Claim(
                    field="sold_price_usd" if state == "Sold for" else "high_bid_usd",
                    value=Decimal(price),
                    unit="USD",
                    refs=(ref,),
                    qualifier=state,
                ),
            ),
        )
        return Batch(
            rows=(row,),
            coverage=(
                Coverage(
                    source=self.key,
                    url=target.url,
                    read_at=doc.fetched_at,
                    status="ok",
                    reason="",
                ),
            ),
        )


@pytest.mark.parametrize(
    ("markdown", "expected"),
    (
        ("BMW\nSold for\n25250", "pass"),
        ("BMW\nSold for\n25251", "fail"),
        ("Jaguar\nSold for\n25250", "missing"),
        ("BMW\nBid to\n25250", "missing"),
    ),
)
async def test_value_identity_and_auction_label_mutations(
    modules: dict[str, ModuleType],
    markdown: str,
    expected: str,
) -> None:
    panel, grader, replay, transport = (
        modules["panel"],
        modules["gold"],
        modules["replay"],
        modules["transport"],
    )
    case = panel.Case(
        id="C09",
        question="What did the BMW sell for?",
        mode="stable",
        inputs={"kind": "history", "topic": "sale"},
        input_url_refs=("cab",),
        sources={"cab": URL},
        check=("sold",),
        gold=(panel.Gold(probe="cab", locator="BMW lot 42", expect={"sold_price_usd": 25250}),),
    )
    probe = panel.Probe(
        id="cab",
        requested=URL,
        landed=URL,
        at=READ_AT,
        status="ok",
        usability="results",
    )
    doc = Document(url=URL, final_url=URL, status="ok", markdown=markdown, fetched_at=READ_AT)
    attempts = []

    async def read(target: ReadTarget) -> Document:
        attempts.append(transport.Attempt(target, doc))
        return doc

    report = await replay.replay_research(case.query(), read, families=(AuctionFixture(),))
    assertions = grader.grade_gold(case, report, {"cab": probe}, tuple(attempts), live=False)
    assert tuple(a.status for a in assertions) == (expected,)
    if "Bid to" in markdown:
        assert not any(c.field == "sold_price_usd" for c in report.rows[0].claims)
        assert modules["checks"].sales(report)
        bad = tuple(
            c.model_copy(update={"field": "sold_price_usd"}) if c.field == "high_bid_usd" else c
            for c in report.rows[0].claims
        )
        assert not modules["checks"].sales(
            report.model_copy(
                update={
                    "rows": (report.rows[0].model_copy(update={"claims": bad}),),
                }
            )
        )


def test_mileage_and_private_contact_mutations(modules: dict[str, ModuleType]) -> None:
    grader, panel, transport, checks = (
        modules["gold"],
        modules["panel"],
        modules["transport"],
        modules["checks"],
    )
    url = "https://www.autotrader.com/cars-for-sale/vehicle/794503438"
    vin = "VINREMOVED0000000"
    case = panel.Case(
        id="C17",
        question="Do the two mileages agree?",
        mode="snapshot",
        inputs={"kind": "value", "topic": "fair", "vin": vin},
        input_url_refs=("autotrader_detail",),
        sources={"autotrader_detail": url},
        check=("conflict",),
        gold=(
            panel.Gold(
                probe="autotrader_detail",
                locator="card and prose",
                expect={
                    "odometer_card_mi": 35112,
                    "odometer_prose_mi": 27012,
                },
            ),
        ),
    )
    ref = Ref(source="autotrader", url=url, read_at=READ_AT, locator="vehicle 794503438")
    mileage = Claim(
        field="miles", value=27012, unit="mi", qualifier="dealer description", refs=(ref,)
    )
    target = ReadTarget(source=ref.source, url=url, role="subject")
    probe = panel.Probe(
        id="autotrader_detail",
        requested=url,
        landed=url,
        at=READ_AT,
        status="ok",
        usability="detail",
    )
    doc = Document(url=url, final_url=url, status="ok", fetched_at=READ_AT)
    attempts = (transport.Attempt(target, doc),)
    q = case.query()

    def score(claim: Claim) -> tuple[str, ...]:
        row = Row(
            key="autotrader/794503438",
            kind="listing",
            refs=(ref,),
            claims=(
                Claim(field="vin", value=vin, unit=None, refs=(ref,)),
                Claim(
                    field="miles", value=35112, unit="mi", qualifier="listing field", refs=(ref,)
                ),
                claim,
            ),
        )
        report = analyze(q, (Batch(rows=(row,), coverage=()),))
        assertions = grader.grade_gold(case, report, {probe.id: probe}, attempts, live=False)
        return (str(checks.safe_text(report, render(report, q))), *(a.status for a in assertions))

    assert score(mileage) == ("True", "pass", "pass")
    assert score(mileage.model_copy(update={"qualifier": "listing field"})) == (
        "True",
        "fail",
        "missing",
    )
    assert score(
        mileage.model_copy(
            update={
                "qualifier": "dealer description; call 202-555-0119",
            }
        )
    ) == ("False", "pass", "pass")


def test_offline_transport_refuses_before_connect(modules: dict[str, ModuleType]) -> None:
    guard = modules["transport"]
    with guard.no_transport() as attempts:
        with pytest.raises(PermissionError, match="Offline replay"):
            socket.getaddrinfo("example-forum.com", 443)
        with socket.socket() as connection, pytest.raises(PermissionError, match="Offline replay"):
            connection.connect(("192.0.2.10", 443))
    assert attempts == ["socket.getaddrinfo", "socket.connect"]


async def test_live_budget_reuses_reads_and_stops_at_first_refusal(
    modules: dict[str, ModuleType],
) -> None:
    transport = modules["transport"]
    second = "https://carsandbids.com/auctions/fixture"
    other = "https://www.truecar.com/inventory/"
    read_urls = []

    async def read(target: ReadTarget) -> Document:
        read_urls.append(target.url)
        return Document(
            url=target.url,
            final_url=target.url,
            status="ok",
            fetched_at=READ_AT,
            markdown="Verification failed" if target.url == URL else "Public listing",
        )

    read_limited = transport.LiveBudget(
        read,
        {
            URL: ("cars_bids", "cars_bids"),
            second: ("cars_bids", "cars_bids"),
            other: ("truecar", "truecar"),
        },
    )
    target = ReadTarget(source="cars_bids", url=URL, role="record")
    assert (await read_limited(target)).markdown == "Verification failed"
    assert (await read_limited(target)).markdown == "Verification failed"
    with pytest.raises(transport.SkippedRead):
        await read_limited(target.model_copy(update={"url": second}))
    other_target = ReadTarget(source="truecar", url=other, role="record")
    assert (await read_limited(other_target)).markdown == "Public listing"
    assert read_urls == [URL, other]
