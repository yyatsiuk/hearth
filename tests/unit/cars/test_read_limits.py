"""A rate limit is a wait and a proxy's 407 is hearth's own setup: neither is a refusal."""

from datetime import UTC, datetime

import pytest

from hearth.models import BlockInfo, Document
from hearth.offers.cars import source_reads
from hearth.offers.cars.contracts import Batch, CarQuery, Coverage, Provider, ReadTarget
from hearth.offers.cars.dealers import PROVIDERS as DEALERS
from hearth.offers.cars.marketplaces.coverage import failure_coverage
from hearth.offers.cars.official import PROVIDERS as OFFICIAL
from hearth.offers.cars.registry import providers
from hearth.offers.jobs.outcome import _failure
from hearth.offers.jobs.sources import SOURCES
from hearth.request_context import PUBLIC_REFUSALS

AT = datetime(2026, 12, 19, tzinfo=UTC)
OPEN_IN_BROWSER = "Open this public page in your browser."
LITHIA = DEALERS[0]
LITHIA_URL = "https://www.lithia.com/used-inventory/index.htm?make=Toyota&model=Camry"
BY_KEY = {p.key: p for p in providers()}
GUIDE_URL = "https://www.kbb.com/toyota/camry/2020/"
AUCTION_URL = "https://en.bidhistory.org/"
RECORD_URL = "https://api.nhtsa.gov/recalls/recallsByVehicle?make=Toyota&model=Camry&modelYear=2020"

LIMIT = Document(
    url=LITHIA_URL,
    final_url=LITHIA_URL,
    status="blocked",
    http_status=429,
    block=BlockInfo(kind="http_429", evidence="HTTP 429", suggestion="Wait."),
    fetched_at=AT,
)
PROXY = Document(
    url=LITHIA_URL,
    final_url=LITHIA_URL,
    status="error",
    http_status=407,
    block=BlockInfo(kind="http_error", evidence="HTTP 407", suggestion="Check."),
    fetched_at=AT,
)


def _read(provider: Provider, url: str, doc: Document, role: str = "subject") -> Coverage:
    target = ReadTarget(source=provider.key, url=url, role=role)
    q = CarQuery(kind="listings", make="Toyota", model="Camry", urls=(url,))
    batch: Batch = provider.parse(q, target, doc.model_copy(update={"url": url, "final_url": url}))
    return batch.coverage[0]


def _sites() -> list[tuple[str, Provider, str, str]]:
    official = {p.key: p for p in OFFICIAL}
    return [
        ("dealers", LITHIA, LITHIA_URL, "subject"),
        ("auctions", BY_KEY["bidhistory"], AUCTION_URL, "subject"),
        ("guides", BY_KEY["kbb"], GUIDE_URL, "guide"),
        ("official", official["nhtsa"], RECORD_URL, "record"),
    ]


@pytest.mark.parametrize("site", _sites(), ids=lambda s: s[0])
def test_a_429_says_wait_and_never_open_in_your_browser(
    site: tuple[str, Provider, str, str],
) -> None:
    _, provider, url, role = site
    coverage = _read(provider, url, LIMIT, role)
    assert coverage.status == "refused"
    assert "rate limit" in coverage.reason.lower() and "429" in coverage.reason
    assert coverage.human_action is not None and "wait" in coverage.human_action.lower()
    assert coverage.human_action != OPEN_IN_BROWSER


@pytest.mark.parametrize("site", _sites(), ids=lambda s: s[0])
def test_a_407_is_a_proxy_setup_problem_and_never_the_publishers_refusal(
    site: tuple[str, Provider, str, str],
) -> None:
    _, provider, url, role = site
    coverage = _read(provider, url, PROXY, role)
    assert coverage.status == "error"
    assert "proxy" in coverage.reason.lower() and "407" in coverage.reason
    assert "refused" not in coverage.reason.lower() and coverage.human_action is None


@pytest.mark.parametrize("code", [401, 403])
def test_a_publisher_refusal_still_asks_for_the_browser(code: int) -> None:
    doc = LIMIT.model_copy(
        update={
            "http_status": code,
            "block": BlockInfo(kind=f"http_{code}", evidence=f"HTTP {code}", suggestion="Stop."),
        }
    )
    coverage = _read(LITHIA, LITHIA_URL, doc)
    assert coverage.status == "refused" and coverage.human_action == OPEN_IN_BROWSER


def test_the_shared_public_read_path_words_a_429_and_a_407_the_same_way() -> None:
    target = ReadTarget(source="lithia", url=LITHIA_URL, role="subject")
    q = CarQuery(kind="listings", make="Toyota", model="Camry", urls=(LITHIA_URL,))
    limited = source_reads._public_result(q, LITHIA, target, LIMIT).coverage[0]
    assert limited.status == "refused" and "rate limit" in limited.reason.lower()
    assert limited.human_action is not None and limited.human_action != OPEN_IN_BROWSER
    proxy = source_reads._public_result(q, LITHIA, target, PROXY).coverage[0]
    assert proxy.status == "error" and "proxy" in proxy.reason.lower()
    assert proxy.human_action is None


def test_a_503_that_named_a_wait_reads_as_a_wait_not_a_publisher_refusal() -> None:
    waiting = LIMIT.model_copy(
        update={
            "http_status": 503,
            "block": BlockInfo(kind="rate_limited", evidence="HTTP 503", suggestion="Wait."),
        }
    )
    coverage = _read(LITHIA, LITHIA_URL, waiting)
    assert coverage.status == "refused" and "503" in coverage.reason
    assert coverage.human_action is not None and "wait" in coverage.human_action.lower()


def test_a_407_is_not_a_public_refusal_status() -> None:
    assert 407 not in PUBLIC_REFUSALS and {401, 403, 429} <= PUBLIC_REFUSALS
    assert source_reads.wall_status(PROXY) is None


def _marketplace_coverage(doc: Document) -> Coverage | None:
    return failure_coverage(doc, ReadTarget(source="autotrader", url=LITHIA_URL, role="inventory"))


def test_the_marketplace_path_says_wait_on_a_429_and_names_the_proxy_on_a_407() -> None:
    limited = _marketplace_coverage(LIMIT)
    assert limited and limited.status == "refused" and "rate limit" in limited.reason.lower()
    assert limited.human_action == "Wait, then read this public page again."
    proxy = _marketplace_coverage(PROXY)
    assert proxy and proxy.status == "error" and "proxy" in proxy.reason.lower()
    assert proxy.human_action is None
    refused = _marketplace_coverage(LIMIT.model_copy(update={"http_status": 403, "block": None}))
    assert refused and refused.human_action == OPEN_IN_BROWSER


def _job_coverage(doc: Document) -> Coverage:
    source = next(iter(SOURCES.values()))
    target = ReadTarget(source=source.key, url="https://example.com/jobs", role="detail")
    return _failure(source, target, doc)


def test_the_job_path_words_a_429_and_a_407_the_same_way() -> None:
    limited = _job_coverage(LIMIT)
    assert limited.status == "refused" and "rate limit" in limited.reason.lower()
    assert limited.human_action == "Wait, then read this public page again."
    proxy = _job_coverage(PROXY)
    assert proxy.status == "error" and "proxy" in proxy.reason.lower()
    assert proxy.human_action is None
