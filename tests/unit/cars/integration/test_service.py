"""The shared scheduler admits supported originals and retains every withheld read."""

import asyncio
from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarArgumentError, CarQuery, Coverage, ReadTarget
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.render import render
from hearth.offers.cars.service import research


async def test_empty_salvage_search_names_the_observations_and_working_next_steps() -> None:
    query = CarQuery(kind="listings", make="Toyota", model="Camry", market="salvage")
    families = tuple(p for p in require_providers() if p.key in {"copart", "iaa"})

    async def read(target: ReadTarget) -> Document:
        return Document(
            url=target.url,
            final_url=target.url,
            status="ok",
            http_status=200,
            markdown="Showing 0 to 0 of 0 entries" if target.source == "copart" else "",
            fetched_at=datetime(2026, 11, 25, tzinfo=UTC),
        )

    report = await research(query, read, families=families)
    reply = render(report, query)
    assert report.rows == ()
    assert [c.status for c in report.coverage] == ["empty", "empty"]
    assert "Showing 0 to 0 of 0 entries" in reply
    assert "HTTP 200 with no readable text or lots" in reply
    assert reply.count("Open this public page in your browser") == 2
    assert "Supply a lot URL for auction history, or a VIN for cars facts --vin." in reply


class FixtureProvider:
    def __init__(self, key: str, host: str, route: str = "/automatic") -> None:
        self.key = key
        self.base = f"https://{host}"
        self.route = route

    def matches(self, url: str) -> bool:
        return url.startswith(self.base + "/")

    def target(self, path: str) -> ReadTarget:
        return ReadTarget(source=self.key, url=self.base + path, role="inventory")

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        return (self.target(self.route),)

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        return Batch(
            rows=(),
            coverage=(
                Coverage(
                    source=self.key, url=target.url, read_at=doc.fetched_at, status="ok", reason=""
                ),
            ),
            followups=(self.target("/next"),) if target.url.endswith("/automatic") else (),
        )


async def test_all_explicit_urls_validated_before_a_read() -> None:
    provider = FixtureProvider("one", "one.example.com")
    q = CarQuery(
        kind="listings",
        urls=(provider.base + "/one", "https://elsewhere.example.com/private"),
    )

    async def never(target: ReadTarget) -> Document:
        pytest.fail("Argument validation must precede any outbound read")

    with pytest.raises(CarArgumentError, match=r"urls\[2\]"):
        await research(q, never, families=(provider,))


async def test_wall_stops_property_and_preserves_unrelated_read() -> None:
    one = FixtureProvider("one", "one.example.com")
    two = FixtureProvider("two", "two.example.com")
    q = CarQuery(kind="listings", urls=(one.base + "/wall", one.base + "/later", two.base + "/ok"))
    reads: list[str] = []

    async def read(target: ReadTarget) -> Document:
        reads.append(target.url)
        return Document(
            url=target.url,
            final_url=target.url,
            status="ok",
            http_status=200,
            title="Verification failed" if target.url.endswith("/wall") else "Public inventory",
            fetched_at=datetime.now(UTC),
        )

    report = await research(q, read, families=(one, two))
    assert reads == [one.base + "/wall", two.base + "/ok"]
    assert [(c.source, c.status) for c in report.coverage] == [
        ("one", "refused"),
        ("one", "skipped"),
        ("two", "ok"),
    ]
    assert report.coverage[0].human_action == "Open this public page in your browser."


async def test_one_followup_and_shared_two_page_host_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0.0)
    one = FixtureProvider("one", "one.example.com")
    two = FixtureProvider("two", "one.example.com", "/other")

    async def read(target: ReadTarget) -> Document:
        return Document(
            url=target.url, final_url=target.url, status="ok", fetched_at=datetime.now(UTC)
        )

    single = await research(CarQuery(kind="listings"), read, families=(one,))
    assert [c.url for c in single.coverage] == [one.base + "/automatic", one.base + "/next"]
    shared = await research(CarQuery(kind="listings"), read, families=(one, two))
    assert [c.status for c in shared.coverage] == ["ok", "ok", "skipped"]


async def test_cancelled_research_releases_inflight_read() -> None:
    one = FixtureProvider("one", "one.example.com")
    started, released = asyncio.Event(), asyncio.Event()

    async def read(target: ReadTarget) -> Document:
        started.set()
        try:
            await asyncio.Future()
        finally:
            released.set()
        raise AssertionError("The read must be cancelled")

    task = asyncio.create_task(research(CarQuery(kind="listings"), read, families=(one,)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert released.is_set()
