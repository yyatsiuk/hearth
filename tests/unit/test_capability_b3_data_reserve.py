"""Full R4's and T1's data slots continue from a frozen reserve when data.gov.au is unusable.

data.gov.au's format-filtered catalogue fell from 9,798 CSV and 5,597 XLSX datasets to 213 and
84 on 2026-12-13, and its pages took minutes or failed (PROTOCOL-3). The switch consumes no
attempt, the journal names the reserve as the pool, and every resume switches at the same point.
"""

import random
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from evals.capability import data_b3, sample
from evals.capability.design_b3 import B3, DATA_RESERVES
from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import CatalogueUnusable, PoolError, Reject
from evals.capability.pools_index import CATALOGUE_PAGE, Candidate, Index

from tests.unit.test_capability_b3_plan import Recording, write
from tests.unit.test_capability_dataset_pages import _rows
from tests.unit.test_capability_stop_replies import Handler, Reply, Server, _json, _net, serve

__all__ = ["serve"]

CSV_RESERVE = DATA_RESERVES["csv"]


class Catalogues(Recording):
    """data.gov.au's CSV order fails after `usable` candidates unless it has recovered."""

    def __init__(self, usable: int | None) -> None:
        super().__init__()
        self.usable = usable
        self.opened: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        self.opened.append(family)
        kind = "csv" if family in {"csv", CSV_RESERVE} else "xlsx"
        for number in range(1, 301):
            if family == "csv" and self.usable is not None and number > self.usable:
                raise CatalogueUnusable("catalogue holds 213 of the frame's 9798 datasets")
            yield Candidate(f"https://draw.example/{number}.{family}", kind)

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, dict[str, object]]:
        # The first three files of each order fail, so slot 1 spans the switch.
        if int(c.url.rsplit("/", 1)[1].split(".")[0]) <= 3:
            raise Reject("too few data rows")
        return super().capture(row, n, c, rng, tier=tier)


def _events(journal: list[dict[str, object]], ordinal: int) -> list[tuple[object, ...]]:
    return [
        (e["attempt"], e["pool"], e.get("shortfall_from"))
        for e in journal
        if e["ordinal"] == ordinal
    ]


def test_an_unusable_catalogue_switches_to_the_reserve_without_an_attempt() -> None:
    plan = {"R4": B3["R4"]}
    journal: list[dict[str, object]] = []
    tasks = sample.draw("seed", plan, Catalogues(usable=2), write, journal.append)
    assert len(tasks) == 30
    # Two data.gov.au CSVs, then the reserve continues the attempt count.
    assert _events(journal, 1) == [
        (1, "csv", None),
        (2, "csv", None),
        (3, CSV_RESERVE, None),
        (4, CSV_RESERVE, None),
        (5, CSV_RESERVE, None),
        (6, CSV_RESERVE, None),
    ]
    # Every later CSV slot opens on the reserve; the workbooks stay on data.gov.au.
    assert _events(journal, 3) == [(1, CSV_RESERVE, None)]
    assert _events(journal, 2)[-1][1] == "xlsx"


@pytest.mark.parametrize("cut", [3, 4, 10, None])
def test_a_resume_switches_at_the_journaled_point_even_if_the_catalogue_recovered(
    cut: int | None,
) -> None:
    plan = {"R4": B3["R4"]}
    journal: list[dict[str, object]] = []
    tasks = sample.draw("seed", plan, Catalogues(usable=2), write, journal.append)
    prior = journal[:cut] if cut is not None else journal
    more: list[dict[str, object]] = []
    recovered = Catalogues(usable=None)
    resumed = sample.draw(
        "seed", plan, recovered, write, more.append, restored=prior, kept_only=cut is None
    )
    if cut is None:
        assert resumed == tasks and more == []
    else:
        assert resumed == tasks and more == journal[cut:]


def test_a_resume_before_any_reserve_event_asks_the_catalogue_again() -> None:
    plan = {"R4": B3["R4"]}
    journal: list[dict[str, object]] = []
    sample.draw("seed", plan, Catalogues(usable=2), write, journal.append)
    more: list[dict[str, object]] = []
    sample.draw("seed", plan, Catalogues(usable=None), write, more.append, restored=journal[:2])
    # Nothing was journaled from the reserve, so the recovered catalogue continues.
    assert _events(more, 1)[0] == (3, "csv", None)


def test_an_unusable_catalogue_outside_a_full_data_row_still_pauses() -> None:
    with pytest.raises(CatalogueUnusable):
        sample.draw("seed", {"R4": ("csv",)}, Catalogues(usable=0), write, lambda _e: None)


def test_the_reserve_keeps_the_both_way_fallback() -> None:
    class ShortReserve(Catalogues):
        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            found = super().stream(family, rng)
            for n, c in enumerate(found):
                if family == CSV_RESERVE and n >= 3:
                    return
                yield c

    journal: list[dict[str, object]] = []
    sample.draw("seed", {"R4": B3["R4"]}, ShortReserve(usable=0), write, journal.append)
    # The CSV reserve holds three failing files; the slot continues in the workbook reserve.
    xlsx_reserve = DATA_RESERVES["xlsx"]
    assert [e[1] for e in _events(journal, 1)] == [CSV_RESERVE] * 3 + [xlsx_reserve] * 4
    assert {e[2] for e in _events(journal, 1)[3:]} == {"csv"}


def _uk(total: int, broken: Callable[[int, int], bool] = lambda _s, _n: False) -> Handler:
    def ckan(url: str, n: int) -> Reply:
        assert url.startswith(data_b3.RESERVE_CATALOGUE + "?")
        query = parse_qs(urlsplit(url).query)
        assert query["fq"] == ['res_format:"CSV"'] and query["sort"] == ["id asc"]
        rows, start = int(query["rows"][0]), int(query.get("start", ["0"])[0])
        found = [
            {"id": f"{i:05d}", "resources": [{"format": "CSV", "url": f"https://t.example/{i}"}]}
            for i in range(start, min(total, start + rows))
        ]
        if rows and broken(start, n):
            found = found[:10]
        return _json({"result": {"count": total, "results": found if rows else []}})

    return ckan


def test_the_reserve_is_built_from_a_few_pages_and_frozen(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    server = serve(_uk(6_000))
    index = Index(_net(tmp_path / "cache"), date(2026, 12, 13))
    freeze = InputFreeze(tmp_path / "freeze")
    order = list(data_b3.reserve("csv")(index, random.Random(5), freeze))
    assert _rows(server) == ["0"] + [str(CATALOGUE_PAGE)] * data_b3.CATALOGUE_PAGES
    assert len(order) == data_b3.CATALOGUE_PAGES * CATALOGUE_PAGE
    assert {c.kind for c in order} == {"csv"}
    assert freeze.record().keys() == {f"{CSV_RESERVE}.json"}
    # The frozen order is read back without a request, whatever the seed.
    again = list(data_b3.reserve("csv")(index, random.Random(9), freeze))
    assert again == order and len(server.urls) == 1 + data_b3.CATALOGUE_PAGES


def test_an_incomplete_reserve_page_freezes_and_caches_nothing(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    first: list[int] = []

    def once(start: int, _n: int) -> bool:
        # Only the first page reply of the whole build is short.
        first.append(start)
        return len(first) == 1

    serve(_uk(6_000, broken=once))
    index = Index(_net(tmp_path / "cache"), date(2026, 12, 13))
    freeze = InputFreeze(tmp_path / "freeze")
    with pytest.raises(PoolError, match="reserve catalogue page is incomplete"):
        data_b3.reserve("csv")(index, random.Random(5), freeze)
    assert freeze.record() == {} and not (tmp_path / "cache" / "http").exists()
    assert len(list(data_b3.reserve("csv")(index, random.Random(5), freeze))) == 3_000
