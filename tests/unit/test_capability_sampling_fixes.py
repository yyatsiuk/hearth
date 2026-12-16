"""Qualification boundaries and all-frame trials on synthetic sources."""

import json
import random
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from evals.capability import capture_manual, qualify, sample, trial
from evals.capability.authors import CHECK, MEMORY, WRITER, prepare
from evals.capability.fixture import FixtureSource
from evals.capability.invalid import InvalidRun
from evals.capability.network import Network, Page, Patience, PoolError, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_flags import has_adapter
from evals.capability.pools_index import Candidate, documentation_link
from evals.capability.refresh import check
from evals.capability.tasks import Task

type Data = dict[str, Any]


@pytest.mark.parametrize(("row", "wall"), [("C2", False), ("A1", True)])
def test_unreadable_task_skips_refusal_from_memory(tmp_path: Path, row: str, wall: bool) -> None:
    calls = []

    def fixture(vendor: str, prompt: str, runtime: Path) -> str:
        if prompt.startswith(MEMORY):
            calls.append("memory")
            return "I can't access that URL."
        if prompt.startswith(WRITER):
            calls.append("writer")
            return json.dumps(json.loads(prompt.splitlines()[-1])["fixed"])
        assert prompt.startswith(CHECK)
        calls.append("checker")
        return '{"ok":true}'

    evidence = {
        "blocks": ["404" if not wall else "Sign in to continue"],
        "walled": wall,
        "cause": "login" if wall else "not found",
        "valid_as_of": "2030-01-01",
        "topic": "ceramics",
        "answer": "The page does not exist",
        "locator": "logged-out view",
    }
    task = prepare(
        row,
        1,
        "https://sample.example/item",
        evidence,
        random.Random(12),
        invoke=fixture,
        runtime=tmp_path,
    )
    assert task["row"] == row
    assert calls == ["writer", "checker"]


def test_author_isolation_retry_then_refill_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("evals.capability.invalid.time.sleep", lambda _: None)

    def bad_model(*args: Any) -> str:
        raise InvalidRun("no tools", "no-tool isolation failed")

    with pytest.raises(Reject, match="no-tool isolation failed"):
        prepare(
            "A2",
            1,
            "https://trial.example/guide",
            {"locator": "p1", "blocks": ["clay"]},
            random.Random(3),
            invoke=bad_model,
            runtime=tmp_path,
        )
    records = [
        json.loads(line)
        for line in (tmp_path / "invalid-runs.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [(r["task"], r["arm"], r["step"], r["attempt"]) for r in records] == [
        ("A2-01", "writer", "draft", n) for n in (1, 2)
    ]


@pytest.mark.parametrize(("outcome", "cause"), [("walled", "visitor check"), ("visitor_check", "")])
def test_unreadable_visitor_check_rejected(tmp_path: Path, outcome: str, cause: str) -> None:
    url = "https://sample.example/guide"
    with pytest.raises(PoolError, match="manual"):
        capture_manual.observe(tmp_path, url, False)
    request = next((tmp_path / "manual").glob("*.pending.json"))
    response = request.parent / json.loads(request.read_bytes())["response"]
    response.write_text(
        json.dumps(
            {
                "url": url,
                "outcome": outcome,
                "text": "Verify you are human",
                "cause": cause,
                "captured_at": datetime.now(UTC).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(Reject, match="no gold behind visitor check"):
        capture_manual.observe(tmp_path, url, False)


def test_browser_agent_and_status_reach_b1_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Network(tmp_path, Rules((), frozenset()))
    source = LiveSource(net, date(2030, 1, 1))
    calls = []

    def http(url: str, host: str, limit: int, *, browser_ua: bool, headers: dict[str, str]) -> Page:
        calls.append((urlsplit(url).path, browser_ua))
        path = urlsplit(url).path
        status = 403 if path == "/refused" else 200
        text = b"<p>Verify that you are human</p>" if path == "/check" else b"<main>Ready</main>"
        return Page(url, status, {"content-type": "text/html"}, text)

    def snap(url: str, fresh: bool, *, comparison: Page) -> Data:
        assert comparison.status == 200 and url.endswith("/valid")
        return {
            "status": 200,
            "text": " ".join(f"word{i}" for i in range(300)),
            "plain": "unused",
            "title": "Example",
            "heading": "Guide",
        }

    urls = [f"https://sample.example/{path}" for path in ("refused", "check", "valid")]
    monkeypatch.setattr(net, "_curl", http)
    net.get(urls[-1])  # prime the non-browser cache; it must not satisfy B1
    monkeypatch.setattr(source, "stream", lambda *args: iter(map(Candidate, urls)))
    monkeypatch.setattr(source, "_snap", snap)
    log: list[Data] = []
    sample.draw(
        "fixture",
        {"B1": ("js",)},
        source,
        lambda row, n, url, evidence, rng: {"id": "B1-01", "url": url},
        log.append,
    )
    assert calls == [("/valid", False), ("/refused", True), ("/check", True), ("/valid", True)]
    assert [r["plain_status"] for r in log] == [403, 200, 200]
    assert [r["reason"] for r in log] == [
        "plain HTML did not return 200",
        "visitor check in plain HTML",
        "verified and screened",
    ]


def test_links_stay_within_github_repository_and_boundary() -> None:
    host = "github.com"
    root = f"https://{host}/invented/example-library"
    assert documentation_link(root, root + "/wiki/Usage")
    assert documentation_link(root + "/wiki", root + "/blob/main/doc")
    assert not any(
        documentation_link(root, u)
        for u in (
            root + "-other/wiki",
            root + "#readme",
            root + "/%2e%2e/another",
            f"https://{host}/features",
            f"https://{host}/other/example-library",
        )
    )
    assert documentation_link("https://docs.example/guide", "https://docs.example/other")
    assert has_adapter("youtu.be") and has_adapter("www.youtube.com")


def test_headingless_code_question_names_only_the_prefix() -> None:
    snippet = "def invented_item(value):\n    return value + 99"
    ev = qualify.visible(
        "B5",
        {
            "text": snippet,
            "url": "https://code.example/guide",
            "status": 200,
            "code": [("", snippet)],
        },
        random.Random(1),
        {},
    )
    assert "heading" not in ev["question"]
    assert snippet[:30] in ev["question"].replace("\\n", "\n")


def test_trial_cli_captures_one_candidate_per_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = FixtureSource(frozenset())
    monkeypatch.setattr(trial.LiveSource, "open", lambda *args, **kwargs: source)
    monkeypatch.setattr(
        sys, "argv", ["trial", "--private", str(tmp_path), "--as-of", "2030-01-01T12:00:00Z"]
    )
    trial.main()
    events = [
        json.loads(line)
        for line in (tmp_path / "trial-journal.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert all(e["decision"] == "captured" and e["gold"] and e["locator"] for e in events)
    assert [e["source"] for e in events] == [
        "tranco",
        "arxiv",
        "nist",
        "osti",
        "scotus",
        "rfc-pdf",
        "csv",
        "xlsx",
        "rfc",
        "w3c",
        "man7",
        "pypi",
        "github",
        "video",
    ]
    assert all(e["attempt"] == 1 for e in events)
    assert not source.kept_ids and not list(tmp_path.glob("tasks*"))


def test_trial_detects_missing_provider_without_substituting_rfc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = FixtureSource(frozenset())
    stream = source.stream
    monkeypatch.setattr(
        source, "stream", lambda family, rng: iter(()) if family == "w3c" else stream(family, rng)
    )
    log: list[Data] = []
    assert not trial.run(source, "seed", log.append)
    assert [(e["source"], e["reason"]) for e in log if e["decision"] == "failed"] == [
        ("w3c", "trial source exhausted")
    ]


def test_trial_does_not_redraw_a_rejected_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    source = FixtureSource(frozenset())
    capture = source.capture
    calls = []

    def reject_one(row, n, candidate, rng):
        calls.append(row)
        if row == "B1":
            raise Reject("plain HTML did not return 200")
        return capture(row, n, candidate, rng)

    monkeypatch.setattr(source, "capture", reject_one)
    log: list[Data] = []
    assert not trial.run(source, "seed", log.append)
    assert len(calls) == len(log) == 14
    assert [e["source"] for e in log if e["decision"] == "rejected"] == ["tranco"]


def test_refresh_normalizes_reader_agreement_and_verifies_evidence(tmp_path: Path) -> None:
    task = Task.model_validate(
        {
            "id": "A2-01",
            "row": "A2",
            "url": "https://draw.example/guide",
            "question": "When?",
            "gold": "1997",
            "locator": "p1",
            "valid_as_of": "2030-01-01",
        }
    )

    def recapture(_: Data) -> Data:
        return {
            "blocks": ["The cycle began in 1997."],
            "locator": "p1",
            "valid_as_of": "2030-01-01",
        }

    def verify(other: str) -> str:
        (result,) = check(
            {task.id: task},
            recapture,
            lambda vendor, *_: json.dumps({"gold": "**1997**" if vendor == "claude" else other}),
            tmp_path,
            "later",
            lambda: datetime(2030, 1, 1, tzinfo=UTC),
        )
        return str(result["status"])

    assert verify("1997.") == "valid"
    assert verify("1996.") == "unverified"


def test_trial_source_indexes_parse_provider_shaped_responses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive the actual source registry, pagination and format dispatch, intercepting every GET."""
    net = Network(tmp_path, Rules((), frozenset()))
    source = LiveSource(net, date(2030, 1, 1))

    def page(url: str, *, expect_json: bool = False, patience: Patience | None = None) -> Page:
        parts = urlsplit(url)
        path = parts.path
        if path == "/api/query":
            body = b"<feed><totalResults>1</totalResults><entry><id>/abs/001</id></entry></feed>"
        elif path == "/publications/search":
            body = b'<a href="/publications/invented">Publication</a>'
        elif path == "/api/v1/records":
            href = "https://reports.example/servlets/purl/1"
            record = {"links": [{"rel": "fulltext", "href": href}]}
            return Page(url, 200, {"x-total-count": "1"}, json.dumps([record]).encode())
        elif "/opinions/slipopinion/" in path:
            body = b'<a href="/opinions/29pdf/invented.pdf">Opinion</a>'
        elif path == "/rfc-index.xml":
            body = (
                b"<index><rfc-entry><doc-id>RFC1</doc-id><format><file-format>HTML</file-format>"
                b"<file-format>PDF</file-format></format></rfc-entry></index>"
            )
        elif "dir_all_alphabetic" in path:
            body = b'<a href="/man3/sample.3.html">Reference</a>'
        elif path.startswith("/download/"):
            body = b"1,tranco.example\n"
        else:
            body = json.dumps(api(path, parts.query)).encode()
        return Page(url, 200, {}, body)

    def api(path: str, query: str) -> Any:
        if path.endswith("/commits"):
            return [{"sha": "invented"}]
        if path.endswith("top-pypi-packages.min.json"):
            return {"rows": [{"project": f"tile-{n}"} for n in range(1000)]}
        if path.startswith("/api/lists/date/"):
            # Each day's list is created at 22:00 UTC that day, after the midnight as-of time.
            day = path.rsplit("/", 1)[1]
            return {"list_id": "invented", "available": True, "created_on": f"{day}T22:00:02"}
        if path == "/specifications":
            return {"_links": {"specifications": [{"href": "https://w3c.example/spec"}]}}
        if path == "/api/v1/search_by_date":
            return {"nbHits": 1, "hits": [{"url": "https://youtu.be/invented"}]}
        if path == "/search/repositories":
            return {
                "total_count": 1,
                "items": [
                    {"html_url": "https://code.example/tiles/manual", "full_name": "tiles/manual"}
                ],
            }
        if path.endswith("/package_search"):
            fmt = "xlsx" if "XLSX" in query else "csv"
            return {
                "result": {
                    "count": 1,
                    "results": [
                        {
                            "resources": [
                                {"format": fmt, "url": f"https://tables.example/items.{fmt}"}
                            ]
                        }
                    ],
                }
            }
        pytest.fail(f"unexpected fixture request {path}")

    monkeypatch.setattr(net, "get", page)
    expected = {
        "tranco": "tranco",
        "arxiv": "pdf",
        "nist": "nist-detail",
        "osti": "pdf",
        "scotus": "pdf",
        "rfc-pdf": "pdf",
        "csv": "csv",
        "xlsx": "xlsx",
        "rfc": "page",
        "w3c": "w3c-spec",
        "man7": "page",
        "pypi": "pypi",
        "github": "github",
        "video": "video",
    }
    for family, kind in expected.items():
        c = next(source.stream(family, random.Random(3)))
        assert c.kind == kind, family
    for family in ("docs", "shared", "js-primary", "mixed"):
        assert next(source.stream(family, random.Random(3))).kind in {"page", "docs"}


def test_author_attempt_ceiling_and_fixed_alias_review(tmp_path: Path) -> None:
    def writer(vendor: str, prompt: str, runtime: Path) -> str:
        assert prompt.startswith(WRITER)
        return "{}"

    with pytest.raises(Reject, match="author block attempt limit"):
        prepare(
            "B4",
            1,
            "https://draw.example/full",
            {"blocks": ["None"] * 35, "locator": "char 0"},
            random.Random(0),
            invoke=writer,
            runtime=tmp_path,
        )

    def fixed(vendor: str, prompt: str, runtime: Path) -> str:
        if prompt.startswith(WRITER):
            return '{"question":"Another question","gold":"Another answer","accepted":["42.0"]}'
        if prompt.startswith(CHECK):
            proposed = json.loads(prompt.splitlines()[-1])["proposed"]
            assert proposed["gold"] == "42" and proposed["accepted"] == ["42.0"]
            return '{"ok":true}'
        return "I do not know"

    task = prepare(
        "B3",
        1,
        "https://draw.example/table",
        {
            "blocks": ["red 42"],
            "locator": "red",
            "question": "Count?",
            "answer": "42",
            "valid_as_of": "2030-01-01",
        },
        random.Random(0),
        invoke=fixed,
        runtime=tmp_path,
    )
    assert task["accepted"] == ["42.0"]


def test_documentation_fallback_is_countable_and_rejects_cross_repository_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Network(tmp_path, Rules((), frozenset()))
    source = LiveSource(net, date(2030, 1, 1))
    root = "https://github.com/invented/tiles"
    candidate = Candidate("https://metadata.example/project.json", "docs", "tiles")
    body = json.dumps({"info": {"home_page": root}}).encode()
    monkeypatch.setattr(net, "get", lambda *args, **kwargs: Page(candidate.url, 200, {}, body))
    monkeypatch.setattr(source, "_evidence", lambda *args: {"blocks": ["invented content"]})
    monkeypatch.setattr(source, "_snap", lambda *args: {"url": root, "links": [root + "/wiki"]})
    url, evidence = source.capture("A1", 1, candidate, random.Random(1))
    assert url == root + "/wiki" and evidence["github_homepage_fallback"]
    monkeypatch.setattr(
        source, "_snap", lambda *args: {"url": root + "-archive", "links": [root + "/wiki"]}
    )
    with pytest.raises(Reject, match="landing left package repository"):
        source.capture("A1", 1, candidate, random.Random(1))


def test_documentation_page_cannot_redirect_into_another_repository(tmp_path: Path) -> None:
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    url = "https://github.com/example/pkg/wiki/entry"
    redirected = "https://github.com/example/another/wiki/entry"
    candidate = Candidate(url, "docs")
    # Exercise the independent browser's final location after a same-repo link was drawn.
    with pytest.raises(Reject, match="left package repository"):
        source._visible("A1", candidate, {"url": redirected}, url, random.Random(1), {}, False)
