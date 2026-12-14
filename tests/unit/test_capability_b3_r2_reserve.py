"""Full R2's long-PDF reserves: OSTI records that state 100+ pages, and earlier court terms."""

import hashlib
import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from evals.capability import long_pdf_b3, sample
from evals.capability.design_b3 import B3, OSTI_LONG, OSTI_ORIGINAL, SCOTUS_RESERVE
from evals.capability.long_pdf_b3 import stated_pages
from evals.capability.network import Page, PoolError, Reject
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Record

from tests.unit.test_capability_b3_r8 import source, write

SEED = "0123456789abcdef"


@pytest.mark.parametrize(
    ("stated", "pages"),
    [
        ("262 p.", 262),
        ("Pages: 140", 140),
        ("[118] p.", 118),
        ("103", 103),
        ("Pages: 12-40", None),
        ("2 KB", None),
        (None, None),
    ],
)
def test_the_stated_page_count_is_read_only_from_a_page_count(
    stated: str | None, pages: int | None
) -> None:
    assert stated_pages({"format": stated}) == pages


def _osti(number: int, pages: str, *, pdf: bool = True) -> Record:
    links = [{"rel": "citation", "href": f"https://www.osti.gov/biblio/{number}"}]
    if pdf:
        links.append({"rel": "fulltext", "href": f"https://www.osti.gov/servlets/purl/{number}"})
    return {
        "title": f"Report {number}",
        "research_orgs": [],
        "authors": ["Author"],
        "publication_date": "2016-01-01T00:00:00Z",
        "format": pages,
        "links": links,
    }


def test_the_osti_reserve_keeps_long_stated_records_from_2005_and_freezes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    asked: list[dict[str, list[str]]] = []

    def reply(url: str, *, expect_json: bool = False) -> Page:
        query = parse_qs(urlsplit(url).query)
        asked.append(query)
        number = int(query["page"][0])
        body = [
            _osti(10 * number, "262 p."),
            _osti(10 * number + 1, "40 p."),
            _osti(10 * number + 2, "Pages: 140", pdf=False),
            _osti(10 * number + 3, "Pages: 100"),
        ]
        return Page(url, 200, {"x-total-count": "250"}, json.dumps(body).encode())

    monkeypatch.setattr(live.index, "source", reply)
    order = [c.url for c in live.stream(OSTI_LONG, random.Random(5))]
    assert asked[0]["publication_date_start"] == ["01/01/2005"]
    assert asked[0]["entry_date_end"] == ["12/31/2029"]
    assert sorted(int(q["page"][0]) for q in asked[1:]) == [1, 2, 3]
    assert all(q["rows"] == ["100"] for q in asked[1:])
    expected = sorted(
        f"https://www.osti.gov/servlets/purl/{10 * n + k}" for n in (1, 2, 3) for k in (0, 3)
    )
    shuffled = random.Random(5)
    shuffled.sample(range(1, 4), 3)
    shuffled.shuffle(expected)
    assert order == expected
    name = f"{OSTI_LONG}.json"
    path = live.freeze.folder / name
    assert live.freeze.record()[name] == hashlib.sha256(path.read_bytes()).hexdigest()
    resumed = source(tmp_path)
    monkeypatch.setattr(resumed.index, "source", lambda *a, **k: pytest.fail("refetched"))
    assert [c.url for c in resumed.stream(OSTI_LONG, random.Random(5))] == order
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(PoolError, match="digest"):
        list(resumed.stream(OSTI_LONG, random.Random(5)))


def test_the_court_reserve_keeps_long_opinions_of_the_earlier_terms_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    terms: list[str] = []

    def table(url: str, **kwargs: Any) -> Page:
        term = url.rsplit("/", 1)[1]
        terms.append(term)
        rows = "".join(
            f'<tr><td>6/{day}/20{term}</td><td><a href="/opinions/{term}pdf/{term}-{day}.pdf">'
            f"Case {term} {day}</a></td></tr>"
            for day in (1, 2)
        )
        return Page(url, 200, {}, f"<table>{rows}</table>".encode())

    def pdf(url: str, fresh: bool) -> Path:
        # Opinion 1 of each term has 100 pages, opinion 2 has 99; a term-20 file is no PDF.
        path = tmp_path / "pdf" / urlsplit(url).path.rsplit("/", 1)[1]
        path.parent.mkdir(exist_ok=True)
        pages = 100 if path.stem.endswith("-1") else 99
        path.write_bytes(b"%PDF-" if "/20pdf/" not in url else b"<html>")
        sizes[path] = pages
        return path

    sizes: dict[Path, int] = {}
    monkeypatch.setattr(live.index, "source", table)
    monkeypatch.setattr(live.index.net, "pdf", pdf)
    monkeypatch.setattr(long_pdf_b3.capture_hard, "pdf_pages", lambda path: sizes[path])
    order = [c.url for c in live.stream(SCOTUS_RESERVE, random.Random(1))]
    # The draw instant is 2030-01-01: the current term is 2029 and the original list 29 and 28.
    assert terms == ["29", "28", "27", "26", "25", "24", "23", "22", "21", "20", "19", "18", "17"]
    assert sorted(urlsplit(u).path for u in order) == sorted(
        f"/opinions/{y}pdf/{y}-1.pdf" for y in range(17, 28) if y != 20
    )
    frozen = json.loads((live.freeze.folder / f"{SCOTUS_RESERVE}.json").read_bytes())
    assert frozen["frame"]["opinions"] == 22
    assert sorted(set(frozen["frame"]["pages"].values())) == [0, 99, 100]


class Fake:
    """Original lists of rejected PDFs, then reserves whose PDFs are kept."""

    def __init__(self, scotus: int, reserve: int) -> None:
        self.lists = {
            "nist-sp": [f"https://nist.example/{i}" for i in range(40)],
            "osti": [f"https://osti.example/original/{i}" for i in range(300)],
            "scotus": [f"https://court.example/original/{i}" for i in range(scotus)],
            SCOTUS_RESERVE: [f"https://court.example/reserve/{i}" for i in range(reserve)],
            OSTI_LONG: [f"https://osti.example/long/{i}" for i in range(60)],
        }
        self.opened: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        self.opened.append(family)
        return iter([Candidate(u, "pdf") for u in self.lists[family]])

    def check(self, url: str) -> None:
        return None

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random, **_: Any) -> Any:
        if "/original/" in c.url:
            raise Reject("too few PDF pages")
        return c.url, {}

    def kept(self, task: Record) -> None:
        return None


def test_full_r2_closes_the_original_osti_order_and_replays_its_prefix() -> None:
    fake = Fake(scotus=0, reserve=40)
    log: list[Record] = []
    tasks = sample.draw(SEED, {"R2": B3["R2"]}, fake, write, log.append)
    assert len(tasks) == 30
    osti = [e for e in log if e["ordinal"] == 2]
    assert [e["pool"] for e in osti] == ["osti"] * OSTI_ORIGINAL + [OSTI_LONG]
    assert osti[-1]["attempt"] == OSTI_ORIGINAL + 1 and osti[-1]["decision"] == "kept"
    assert not any("shortfall_from" in e for e in osti)
    # Later OSTI slots open the reserve at once, still without an empty attempt.
    assert [(e["attempt"], e["pool"]) for e in log if e["ordinal"] == 5] == [(1, OSTI_LONG)]
    replayed: list[Record] = []
    restored = sample.draw(SEED, {"R2": B3["R2"]}, fake, write, replayed.append, restored=log)
    assert restored == tasks and not replayed
    # A journal that stopped at the end of the original OSTI order resumes into the reserve.
    cut = log.index(osti[-1])
    resumed: list[Record] = []
    again = sample.draw(SEED, {"R2": B3["R2"]}, fake, write, resumed.append, restored=log[:cut])
    assert again == tasks and resumed == log[cut:]


def test_a_court_slot_continues_into_its_reserve_then_osti_with_a_shortfall() -> None:
    fake = Fake(scotus=1, reserve=2)
    log: list[Record] = []
    sample.draw(SEED, {"R2": B3["R2"]}, fake, write, log.append)
    court = [
        (e["ordinal"], e["attempt"], e["pool"], e.get("shortfall_from"))
        for e in log
        if e["ordinal"] % 3 == 0
    ]
    assert court[:4] == [
        (3, 1, "scotus", None),
        (3, 2, SCOTUS_RESERVE, None),
        (6, 1, SCOTUS_RESERVE, None),
        (9, 1, OSTI_LONG, "scotus"),
    ]
    assert fake.opened.count(OSTI_LONG) == 1


def test_a_partial_r2_plan_keeps_the_whole_original_osti_order() -> None:
    fake = Fake(scotus=0, reserve=0)
    with pytest.raises(PoolError, match="R2 attempt limit exceeded"):
        sample.draw(SEED, {"R2": ("osti",)}, fake, write, lambda _e: None)
    assert OSTI_LONG not in fake.opened
