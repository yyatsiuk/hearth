import asyncio
from datetime import UTC, datetime
from typing import Literal

import pytest

from hearth.models import BlockInfo, Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.marketplaces.provider import InventoryProvider
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.service import research


@pytest.mark.parametrize(
    ("outcome", "reads"),
    [
        ("empty", 2),
        ("error_page", 2),
        ("404", 2),
        ("403", 1),
        ("verification", 1),
        ("wall_with_application_error", 1),
        ("timeout", 1),
        ("policy", 1),
    ],
)
async def test_only_an_empty_or_failed_search_page_gets_a_distinct_form(
    outcome: str, reads: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    q = CarQuery(kind="listings", make="Ford", model="F-150", zip="75201", radius_mi=50)
    seen = []

    async def read(t: ReadTarget) -> Document:
        seen.append(t)
        status: Literal["ok", "error", "not_found"] = "ok"
        code = 200
        block = None
        title = ""
        body = "# No matches"
        if t.source == "truecar":
            body = (
                "### [Used 2021 Ford F-150](/used-cars-for-sale/listing/"
                "000TEST023X000341/2021-ford-f-150/)\n"
                "$20,000\nDallas, TX"
            )
        elif len(seen) == 1:
            if outcome in {"error_page", "timeout", "policy"}:
                status = "error"
                block = BlockInfo(kind=outcome, evidence="", suggestion="")
            elif outcome in {"403", "404"}:
                status = "not_found" if outcome == "404" else "error"
                code = int(outcome)
            elif outcome == "wall_with_application_error":
                title = "CAPTCHA verification"
                body = "## Application error: cannot load inventory"
            elif outcome == "verification":
                body = "# Verify you are human"
        return Document(
            title=title,
            url=t.url,
            final_url=t.url,
            status=status,
            http_status=code,
            markdown=body,
            block=block,
            fetched_at=datetime.now(UTC),
        )

    report = await research(
        q, read, families=(InventoryProvider("autotempest"), InventoryProvider("truecar"))
    )
    urls = [t.url for t in seen if t.source == "autotempest"]
    assert len(set(urls)) == len(urls) == reads
    assert report.rows
    if outcome == "error_page":
        assert "error page" in report.coverage[0].reason


async def test_carmax_refusal_teardown_cannot_close_a_sibling_read() -> None:
    q = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101")
    families = tuple(p for p in require_providers() if p.key in {"carvana", "carmax"})
    active: set[str] = set()
    overlapped = []

    async def read(t: ReadTarget) -> Document:
        active.add(t.source)
        await asyncio.sleep(0)
        overlapped.append(len(active))
        active.remove(t.source)
        return Document(
            url=t.url,
            final_url=t.url,
            http_status=403,
            status="blocked",
            fetched_at=datetime.now(UTC),
        )

    report = await research(q, read, families=families)
    assert max(overlapped) == 1
    assert len(report.coverage) == 2


async def test_every_missed_generated_source_can_use_its_second_spelling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    q = CarQuery(kind="listings", make="Ford", model="F-150", years=(2019, 2022), zip="75201")
    seen: dict[str, list[str]] = {}

    async def empty(t: ReadTarget) -> Document:
        seen.setdefault(t.source, []).append(t.url)
        return Document(
            url=t.url,
            final_url=t.url,
            status="ok",
            http_status=200,
            markdown="0 vehicles",
            fetched_at=datetime.now(UTC),
        )

    result = await research(q, empty, families=require_providers())
    assert len(seen) == 6
    assert all(len(set(urls)) == len(urls) == 2 for urls in seen.values())
    assert not any(c.status == "skipped" for c in result.coverage)


@pytest.mark.parametrize(("found", "lithia_reads"), [(20, 0), (19, 2)])
async def test_lithia_is_read_only_when_the_other_sources_found_under_twenty_cars(
    found: int, lithia_reads: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Lithia printed "0 Vehicles Matching" within 50 mi of 98101 and 75201 (2026-11-26).
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    q = CarQuery(kind="listings", make="Ford", model="F-150", zip="75201", radius_mi=50)
    lithia = next(p for p in require_providers() if p.key == "lithia")
    seen: list[str] = []

    async def read(t: ReadTarget) -> Document:
        seen.append(t.source)
        body = "0 Vehicles Matching"
        if t.source == "truecar":
            body = "\n".join(
                f"### [Used 2021 Ford F-150](/used-cars-for-sale/listing/1FTEW1E53LFTT{n:04d}/"
                "2021-ford-f-150/)\n$20,000\nDallas, TX"
                for n in range(found)
            )
        return Document(
            url=t.url,
            final_url=t.url,
            status="ok",
            http_status=200,
            markdown=body,
            fetched_at=datetime.now(UTC),
        )

    report = await research(q, read, families=(InventoryProvider("truecar"), lithia))
    assert sum("unchecked_bound" not in {c.field for c in r.claims} for r in report.rows) == found
    assert seen.count("lithia") == lithia_reads
    assert seen[0] == "truecar"
