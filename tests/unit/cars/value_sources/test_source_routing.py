"""The registered providers consume only dated, admitted Documents."""

from datetime import UTC, datetime

import pytest

from hearth.engine.content import Block, ContentTree, Inline
from hearth.engine.extract.markdown import to_markdown
from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.registry import providers

BY_KEY = {p.key: p for p in providers()}
AT = datetime(2026, 4, 12, 11, 30, tzinfo=UTC)


def _read(key: str, url: str, text: str, q: CarQuery) -> Batch:
    target = ReadTarget(source=key, url=url, role="terms")
    doc = Document(url=url, final_url=url, status="ok", markdown=text, fetched_at=AT)
    return BY_KEY[key].parse(q, target, doc)


def test_no_automatic_requests_for_directory_and_empty_routes() -> None:
    for make, key in (("Honda", "honda"), ("Toyota", "toyota"), ("Ford", "ford")):
        assert not BY_KEY[key].targets(
            CarQuery(kind="value", make=make, model="A", topic="incentives")
        )


@pytest.mark.parametrize(
    ("key", "url", "text", "status"),
    [
        ("honda", "https://automobiles.honda.com/tools/current-offers", "", "empty"),
        (
            "toyota",
            "https://www.toyota.com/deals-incentives/washington/",
            "Browse offers by model",
            "partial",
        ),
        (
            "ford",
            "https://www.ford.com/trucks/f150/incentives-and-offers/",
            "Estimated $450/mo. Contact your dealer.",
            "partial",
        ),
        (
            "edmunds",
            "https://www.edmunds.com/toyota/camry/2020/appraisal-value/",
            "Access denied",
            "refused",
        ),
    ],
)
def test_no_terms_have_explicit_dated_coverage(key: str, url: str, text: str, status: str) -> None:
    result = _read(key, url, text, CarQuery(kind="value", urls=(url,)))
    assert result.rows == result.followups == ()
    assert result.coverage[0].status == status
    assert (result.coverage[0].url, result.coverage[0].read_at) == (url, AT)


def test_msrp_reads_the_markdown_emitted_by_hearth() -> None:
    def node(tag: str, text: str) -> Block:
        return Block(tag, children=(Inline("#text", text),))

    url = "https://automobiles.honda.com/civic-sedan"
    tree = ContentTree(
        Block(
            "main",
            children=(
                node("h1", "2027 Civic Sedan"),
                node("h2", "Trims & Specs"),
                node("h3", "LX"),
                node("p", "$25,100 Starting MSRP*"),
                node("p", "* MSRP excludes destination."),
            ),
        ),
        url,
    )
    page = to_markdown(tree)
    q = CarQuery(kind="value", topic="msrp", make="Honda", model="Civic Sedan")
    assert [target.url for target in BY_KEY["honda"].targets(q)] == [url]
    (row,) = _read("honda", url, page, q).rows
    fields = {c.field: c.value for c in row.claims}
    assert fields["msrp_usd"] == 25100
    assert fields["fee_basis"] == "MSRP excludes destination."
