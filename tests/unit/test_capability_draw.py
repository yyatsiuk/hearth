"""Invented pool and capture data. All tests run without a model, network, or user state."""

import json
import random
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from evals.capability import capture_manual, qualify, sample
from evals.capability.capture import pdf_text, plain_text, table
from evals.capability.network import Network, Page, PoolError, QuotaError, Reject, Rules
from evals.capability.overlap import exclusions, key
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate, Index
from evals.capability.shops_b3 import BILLIONS_CSV, PageView, SpecRow

type Data = dict[str, Any]


class Local:
    def __init__(self) -> None:
        self.rules = Rules(("example-forum.com",), frozenset({key("https://draw.example/secret")}))
        self.keeps = 0

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        if family == "w3c":
            return
        yield Candidate("https://example-forum.com/private")
        yield Candidate("https://draw.example/secret")
        yield Candidate("https://draw.example/rejected")
        for number in rng.sample(range(500), 10):
            yield Candidate(f"https://draw.example/{number}")

    def check(self, url: str) -> None:
        self.rules.check(url)

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random) -> tuple[str, Data]:
        return c.url, {"blocks": [str(rng.randrange(1000))]}

    def kept(self, task: Data) -> None:
        self.keeps += 1


def write(row: str, n: int, url: str, evidence: Data, rng: random.Random) -> Data:
    if url.endswith("rejected"):
        raise Reject("memory screen")
    return {"id": f"{row}-{n:02}", "row": row, "url": url, "gold": evidence["blocks"][0]}


def test_replacement_and_replay_preserve_strata_and_redact_restricted_urls() -> None:
    log: list[Data] = []
    plan = {"B4": ("w3c", "rfc")}
    result = sample.draw("seed", plan, Local(), write, log.append)
    assert [e["reason"] for e in log[:3]] == ["machine policy", "overlap", "memory screen"]
    assert log[2]["qualified"] and log[3]["ordinal"] == 1 and log[3]["pool"] == "rfc"
    assert not any(word in json.dumps(log) for word in ("example-forum", "secret"))
    replay: list[Data] = []
    source = Local()
    assert sample.draw("seed", plan, source, write, replay.append, restored=log[:4]) == result
    assert replay == log[4:] and source.keeps == 1
    assert sample.draw("different", plan, Local(), write, lambda _: None) != result


def test_quota_sizes_and_privacy(tmp_path: Path) -> None:
    assert sum(map(len, sample.FULL.values())) == 190
    assert sum(map(len, sample.PILOT.values())) == 12
    assert sample.FULL["B2"].count("arxiv") == 2 and sample.FULL["B4"].count("rfc") == 4
    fixture = tmp_path / "questions.jsonl"
    fixture.write_text(
        '{"question":"Read https://invented.example/paper and report the figure"}\n',
        encoding="utf-8",
    )
    block = exclusions([fixture])
    rules = Rules(("example-forum.com",), block)
    for url in ("https://invented.example/paper#x", "https://auth.example-forum.com/path"):
        with pytest.raises(Reject):
            rules.check(url)
    assert rules.check("https://invented.example/paper2") == "invented.example"


def test_structured_overlap_preserves_legal_url_punctuation(tmp_path: Path) -> None:
    url = "https://draw.example/wiki/Node_(language)"
    source = tmp_path / "sources.json"
    source.write_text(
        json.dumps({"node": {"url": url}, "tail": {"url": url + "."}}), encoding="utf-8"
    )
    assert exclusions([source]) == frozenset({key(url), key(url + ".")})
    questions = tmp_path / "questions.jsonl"
    questions.write_text(
        json.dumps({"question": f"See [the page]({url}). What year?"}), encoding="utf-8"
    )
    assert key(url) in exclusions([questions])


def test_raw_html_and_javascript_boundary() -> None:
    raw = b"<html><style>not prose</style><body>one<script>secret code</script> two</body></html>"
    assert " ".join(plain_text(raw).split()) == "one two"
    render = " ".join(f"token{i}" for i in range(300))
    assert qualify.javascript(render, "")
    assert not qualify.javascript(render, render)
    assert not qualify.javascript("x" * 999, "")
    evidence = qualify.visible(
        "B1", {"status": 200, "text": render, "plain": "intro"}, random.Random(3), {}
    )
    assert evidence["exclude"] == "intro" and evidence["locators"]


def test_position_is_uniform_in_chars_and_replays_for_long_pages() -> None:
    text = "small\n" + "x" * 240_000
    recipe: Data = {}
    result = qualify.visible("B4", {"text": text, "status": 200}, random.Random(2), recipe)
    expected = random.Random(2).randrange(len(text))
    assert result["position"] == expected
    offset = int(result["locator"].split()[1])
    assert offset <= expected < offset + len(result["blocks"][0])
    assert qualify.visible("B4", {"text": text, "status": 200}, random.Random(54), recipe) == result


def test_pdf_code_and_video_locators() -> None:
    pages = [f"Page content {n}" for n in range(20)]
    pdf = qualify.pdf(pages, 1, random.Random(3), {})
    assert pdf["name_page"] and pdf["blocks"] == [pages[pdf["page"] - 1]]
    code = "function invented() {\n    return 'local';\n}"
    snap = {
        "status": 200,
        "text": "example",
        "url": "https://draw.example/docs",
        "code": [("Intro", "short"), ("Workbench", code)],
    }
    got = qualify.visible("B5", snap, random.Random(3), {})
    assert got["answer"] == code and got["locator"] == "pre 2" and code not in got["question"]
    info = {
        "duration": 400,
        "title": "title",
        "description": "description",
        "chapters": ["chapter"],
        "events": [(float(i), f"line {i}") for i in range(400)],
    }
    video = qualify.video(info, random.Random(2), {"second": 310})
    assert video["blocks"][0].startswith("line 310 ") and video["blocks"][0].endswith("line 369")
    assert "chapter" in video["exclude"]
    with pytest.raises(Reject):
        qualify.video(info | {"duration": 299}, random.Random(2), {})


def test_cell_and_release_recheck_uses_original_keys_and_window() -> None:
    rows = [[str(i), "magenta" if i % 2 else "green"] for i in range(57)]
    recipe: Data = {}
    one = qualify.data_file(
        ["ID", "Colour"], rows, "https://draw.example/data", random.Random(1), recipe
    )
    for r in rows:
        if r[0] == recipe["value"]:
            r[1] = "amber"
    changed = qualify.data_file(
        ["ID", "Colour"], rows[::-1], "https://draw.example/data", random.Random(4), recipe
    )
    assert changed["locator"] == one["locator"] and changed["answer"] == "amber"
    first = date(2023, 1, 1)
    records = [
        (f"v{i}", first + timedelta(days=i * 6), f"Changed `option{i}` and `common`")
        for i in range(150)
    ]
    r: Data = {"start": "2023-02-01", "end": "2023-05-19"}
    gh = qualify.releases(records, "github", "draw/lib", date(2024, 8, 4), random.Random(3), r)
    assert r["token"] != "common" and r["token"] == f"option{gh['answer'][1:]}"
    py = qualify.releases(records, "pypi", "lib", date(2024, 8, 4), random.Random(1), r)
    assert int(py["answer"]) == sum(r["start"] <= d.isoformat() <= r["end"] for _, d, _ in records)


def test_missing_page_requires_both_views() -> None:
    snap = {
        "heading": "home",
        "title": "home",
        "text": "Some other page",
        "status": 200,
        "url": "https://draw.example/",
    }
    assert qualify.missing(snap, 200, snap["url"])["cause"] == "generic redirect"
    with pytest.raises(Reject):
        qualify.missing(
            snap | {"url": "https://draw.example/product"}, 200, "https://draw.example/product"
        )


def test_checked_redirect_does_not_make_second_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Network(tmp_path, Rules(("example-forum.com",), frozenset()))
    calls = []

    def redirect(
        url: str, host: str, limit: int, *, browser_ua: bool, headers: dict[str, str]
    ) -> Page:
        calls.append(url)
        return Page(url, 302, {"location": "https://example-forum.com/private"}, b"")

    monkeypatch.setattr(net, "_curl", redirect)
    with pytest.raises(Reject, match="machine policy"):
        net.get("https://draw.example/redirect")
    assert len(calls) == 1


def test_hn_splits_capped_queries_and_enforces_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = Index(Network(tmp_path, Rules((), frozenset())), date(2023, 1, 10))
    filters = []

    def query(url: str, **params: Any) -> Data:
        assert params["tags"] == "story" and params["hitsPerPage"] == 1000
        filters.append(params["numericFilters"])
        if len(filters) == 1:
            return {"nbHits": 3, "hits": [{"url": "https://ignored.example/"}]}
        return {"nbHits": 1, "hits": [{"url": f"https://draw.example/{len(filters)}"}]}

    monkeypatch.setattr(index, "api", query)
    pool = index.hn(90)
    assert len(filters) == 3 and all(f.startswith("points>=200,created_at_i>=") for f in filters)
    assert {c.url for c in pool} == {"https://draw.example/2", "https://draw.example/3"}


def test_code_and_release_ambiguity_do_not_silently_change_gold() -> None:
    code = "def invented():\n    return 'invented value'"
    first = {
        "status": 200,
        "text": "The index",
        "url": "https://draw.example/guide",
        "code": [("Workbench", code)],
    }
    recipe: Data = {}
    initial = qualify.visible("B5", first, random.Random(1), recipe)
    shifted = first | {"code": [("Intro", "x" * 40 + "\ny"), ("Workbench", code + " and more")]}
    assert qualify.visible("B5", shifted, random.Random(2), recipe)["answer"].startswith(
        initial["answer"]
    )
    with pytest.raises(Reject, match="ambiguous"):
        qualify.visible("B5", first | {"code": first["code"] * 2}, random.Random(2), recipe)
    day = date(2023, 2, 1)
    records = [
        ("one", day, "Added `seedval`"),
        ("two", day, "Deprecated seedval"),
        ("three", day, "Fixed spelling"),
    ]
    with pytest.raises(Reject, match="unique release token"):
        qualify.releases(
            records,
            "github",
            "lib",
            date(2024, 3, 1),
            random.Random(3),
            {"start": "2023-01-01", "end": "2023-06-01"},
        )


def test_manual_refresh_consumes_a_new_observation(tmp_path: Path) -> None:
    url = "https://manual.example/article"
    with pytest.raises(PoolError, match="observation"):
        capture_manual.observe(tmp_path, url, True)
    pending = next((tmp_path / "manual").glob("*.pending.json"))
    target = pending.parent / json.loads(pending.read_bytes())["response"]
    target.write_text(
        json.dumps(
            {
                "url": url,
                "outcome": "walled",
                "cause": "paywall",
                "text": "Subscribe",
                "captured_at": datetime.now(UTC).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    assert capture_manual.observe(tmp_path, url, True)["manual_outcome"] == "walled"
    with pytest.raises(PoolError, match="observation"):
        capture_manual.observe(tmp_path, url, True)


def test_replayed_cell_can_stay_valid_after_file_shrinks() -> None:
    recipe = {"column": "value", "key_column": "key", "value": "k"}
    assert (
        qualify.data_file(
            ["key", "value"], [["k", "new"]], "https://draw.example", random.Random(1), recipe
        )["answer"]
        == "new"
    )
    py = qualify.releases(
        [("v1", date(2023, 2, 1), "")],
        "pypi",
        "lib",
        date(2025, 1, 1),
        random.Random(9),
        {"start": "2022-12-01", "end": "2023-06-01"},
    )
    assert py["answer"] == "1"


def test_government_index_follows_randomized_pagination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = Index(Network(tmp_path, Rules((), frozenset())), date(2023, 1, 1))

    def page(url: str) -> Page:
        name = urlsplit(url).query[-1:] or "0"
        body = f'<a href="?page=2">Last</a><a href="/publications/paper-{name}">Paper</a>'
        return Page(url, 200, {}, body.encode())

    monkeypatch.setattr(index, "source", page)
    urls = [item.url.split("/")[-1] for item in index.government("nist", random.Random(1))]
    assert sorted(urls) == ["paper-0", "paper-1", "paper-2"] and urls[0] != "paper-0"


def test_machine_and_per_host_concurrency_and_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "machine.toml"
    file.write_text(
        "[policy_defaults]\ndefault_max_concurrency=2\ndefault_min_interval_s=3.0\n"
        '[[policy]]\nhost="draw.example"\nmax_concurrency=1\n'
        'deny_subdomains=["account"]\nmin_interval_s=4.0\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(file))
    rules = Rules.read(frozenset())
    assert rules.concurrency("data.draw.example") == 1 and rules.concurrency("other.example") == 2
    assert rules.interval("draw.example") == 4 and rules.interval("other.example") == 3
    with pytest.raises(Reject, match="machine policy"):
        rules.check("https://nested.account.draw.example/")


def test_block_a_transport_failure_keeps_candidate_for_manual_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Network(tmp_path, Rules((), frozenset()))
    url = "https://draw.example/thing"

    def unavailable(*args: Any, **kwargs: Any) -> Page:
        raise PoolError("HTTP 503")

    monkeypatch.setattr(net, "get", unavailable)
    source = LiveSource(net, date(2023, 1, 1))
    with pytest.raises(PoolError, match="ordinary logged-out observation"):
        source.capture("A2", 1, Candidate(url), random.Random(1))
    observed = json.loads(next((tmp_path / "manual").glob("*.pending.json")).read_bytes())
    assert observed["url"] == url

    def quota(*args: Any, **kwargs: Any) -> Page:
        raise QuotaError("quota")

    monkeypatch.setattr(net, "get", quota)
    with pytest.raises(QuotaError):
        source.capture("A2", 1, Candidate(url), random.Random(1))


def test_invalid_typed_downloads_have_fixed_rejection_reasons() -> None:
    pytest.importorskip("pdfplumber")
    pytest.importorskip("pandas")
    with pytest.raises(Reject, match=r"^unreadable PDF$"):
        pdf_text(b"%PDF-1.4\nmalformed fixture")
    with pytest.raises(Reject, match=r"^unreadable data file$"):
        table(b"PK\x03\x04malformed fixture", "xlsx")


def test_w1_resume_after_two_keeps_matches_uninterrupted_draw_and_preserves_recipes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fetch(url: str, **_kwargs: object) -> Page:
        if url == BILLIONS_CSV:
            body = "Retailer,Domain\n" + "\n".join(f"Shop {i},s{i}.example" for i in range(20))
        elif url.endswith("/sitemap.xml"):
            host = urlsplit(url).hostname
            links = "".join(f"<url><loc>https://{host}/p/{i}</loc></url>" for i in range(6))
            body = f"<urlset>{links}</urlset>"
        else:
            raise Reject("no other sitemaps")
        return Page(url, 200, {}, body.encode())

    def source(root: Path) -> LiveSource:
        net = Network(root, Rules((), frozenset()))
        monkeypatch.setattr(net, "get", fetch)
        live = LiveSource(net, date(2030, 1, 1))
        live.page_view = lambda url: PageView(url, "Coat", (SpecRow("Lining", "wool"),), None, None)
        return live

    journal: list[Data] = []

    def interrupt(event: Data) -> None:
        journal.append(event)
        if len(journal) == 2:
            raise InterruptedError

    plan = {"W1": ("shop",) * 6}
    full: list[Data] = []
    expected = sample.draw("seed", plan, source(tmp_path / "full"), write, full.append)
    root = tmp_path / "resume"
    with pytest.raises(InterruptedError):
        sample.draw("seed", plan, source(root), write, interrupt)
    recipe = root / "recipes/W1-02.json"
    original = recipe.read_bytes()
    actual = sample.draw("seed", plan, source(root), write, journal.append, restored=journal.copy())
    assert actual == expected and journal == full
    assert recipe.read_bytes() == original
