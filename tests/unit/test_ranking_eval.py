"""The ranking eval's own logic: merging engine lists, the label-free orders, the metrics."""

import json
from pathlib import Path

import pytest
from evals.ranking.collect import plain, sent, wanted
from evals.ranking.judge import clean_env, excerpt, model_command, unreadable_entry
from evals.ranking.pool import (
    current_score,
    graded,
    held_out,
    is_copy,
    load_pool,
    ordered,
    rrf_score,
    settled,
    text_of,
    transient,
    url_words,
    volume_failure,
)
from evals.ranking.score import metrics, ndcg, reciprocal_rank, split_judgments


def result(url: str, title: str = "t", snippet: str = "s") -> dict[str, object]:
    return {"url": url, "title": title, "snippet": snippet, "published": None}


def write_pool(path: Path, engines: dict[str, list[dict[str, object]] | None]) -> Path:
    record = {
        "id": "pub-001",
        "category": "docs",
        "q": "a query",
        "engines": {
            name: {"results": results or [], "error": None if results is not None else "timeout"}
            for name, results in engines.items()
        },
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_one_page_from_two_engines_is_one_candidate_with_both_ranks(tmp_path: Path) -> None:
    pool = load_pool(
        write_pool(
            tmp_path / "pub-001.json",
            {
                "yahoo": [result("https://a.example/x"), result("https://b.example/")],
                "duckduckgo web": [
                    result("https://b.example/#frag", snippet="a much longer snippet"),
                    result("https://b.example/"),  # listed twice by one engine: counts once
                ],
                "yandex": None,
            },
        )
    )
    by_url = {c.url: c for c in pool.candidates}
    assert set(by_url) == {"https://a.example/x", "https://b.example/"}
    assert by_url["https://b.example/"].positions == (("yahoo", 2), ("duckduckgo web", 1))
    assert by_url["https://b.example/"].snippet == "a much longer snippet"
    assert "yandex" in pool.failed_engines


def test_current_score_is_searxngs_formula_and_rrf_is_reciprocal_rank(tmp_path: Path) -> None:
    pool = load_pool(
        write_pool(
            tmp_path / "pub-001.json",
            {
                "yahoo": [result("https://a.example/"), result("https://b.example/")],
                "yandex": [result("https://b.example/"), result("https://c.example/")],
            },
        )
    )
    by_url = {c.url: c for c in pool.candidates}
    # SearXNG: number of engines times the sum of 1/position.
    assert current_score(by_url["https://b.example/"]) == pytest.approx(2 * (1 / 2 + 1 / 1))
    assert current_score(by_url["https://a.example/"]) == pytest.approx(1.0)
    assert rrf_score(by_url["https://b.example/"]) == pytest.approx(1 / 62 + 1 / 61)
    order = [c.url for c, _ in ordered(pool, [current_score(c) for c in pool.candidates])]
    assert order == ["https://b.example/", "https://a.example/", "https://c.example/"]


def test_ties_go_to_the_better_rank_then_the_engine_list_order(tmp_path: Path) -> None:
    pool = load_pool(
        write_pool(
            tmp_path / "pub-001.json",
            {
                "yandex": [result("https://y1.example/"), result("https://y2.example/")],
                "yahoo": [result("https://h1.example/")],
            },
        )
    )
    order = [c.url for c, _ in ordered(pool, [0.0] * len(pool.candidates))]
    assert order == ["https://h1.example/", "https://y1.example/", "https://y2.example/"]


def test_reranker_text_carries_title_url_words_and_snippet(tmp_path: Path) -> None:
    assert (
        url_words("https://www.sqlite.org/wal-mode_notes.html") == "sqlite.org wal mode notes html"
    )
    pool = load_pool(
        write_pool(
            tmp_path / "pub-001.json",
            {"yahoo": [result("https://docs.example/a/b", "Title", "Snippet")]},
        )
    )
    assert text_of(pool.candidates[0], "ts") == "Title\nSnippet"
    assert text_of(pool.candidates[0], "tus") == "Title\ndocs.example a b\nSnippet"


def test_ndcg_rewards_the_best_page_first_and_is_one_for_the_ideal_order() -> None:
    assert ndcg([3, 2, 0], [3, 2, 0], 10) == pytest.approx(1.0)
    assert ndcg([0, 2, 3], [3, 2, 0], 10) < ndcg([2, 3, 0], [3, 2, 0], 10) < 1.0
    assert ndcg([0, 0], [0, 0], 10) == 0.0
    assert reciprocal_rank([1, 0, 2]) == pytest.approx(1 / 3)
    assert reciprocal_rank([1, 1]) == 0.0


def test_an_unreadable_page_scores_zero_unless_relevance_alone_is_asked_for() -> None:
    grades: dict[str, int | None] = {"dead": None, "good": 3, "ok": 2}
    with_dead = metrics(["dead", "good", "ok"], grades, readable_only=False)
    without = metrics(["dead", "good", "ok"], grades, readable_only=True)
    assert with_dead["ndcg10"] < 1.0
    assert with_dead["dead5"] == pytest.approx(1 / 5)
    assert without["ndcg10"] == pytest.approx(1.0)
    assert with_dead["useful5"] == 1.0
    assert with_dead["exact3"] == 1.0


def test_excerpt_keeps_the_start_and_the_passages_that_share_words_with_the_query() -> None:
    head = "Intro. " * 300  # longer than the head budget
    filler = "nothing here at all. " * 60
    hit = "The checkpoint runs when the WAL file reaches 1000 pages. " * 5
    text = excerpt(head + filler + hit + filler, "sqlite wal checkpoint pages")
    assert text.startswith("Intro.")
    assert "checkpoint runs when the WAL file" in text
    assert text.count("[...]") >= 1
    assert len(text) < 1500 + 3 * 900 + 100


def test_a_timeout_or_rate_limit_is_read_again_before_it_counts_as_unreadable() -> None:
    timeout = {"status": "error", "block": {"kind": "timeout"}, "error": "timeout"}
    limited = {"status": "blocked", "block": {"kind": "http_429"}}
    wall = {"status": "blocked", "block": {"kind": "cloudflare_challenge"}}
    assert transient(timeout) and transient(limited)
    assert not transient(wall) and not transient({"status": "ok"})
    assert not settled({**timeout, "attempts": 1})
    assert settled({**timeout, "attempts": 3})  # tried enough: now it is the page's outcome
    assert settled(wall) and settled({"status": "ok"})


def test_plain_duckduckgo_list_stands_in_only_when_asked(tmp_path: Path) -> None:
    path = write_pool(
        tmp_path / "pool.json",
        {
            "yahoo": [result("https://a.example/1")],
            "duckduckgo web": None,
            "duckduckgo plain": [result("https://b.example/2"), result("https://a.example/1")],
        },
    )
    today = load_pool(path)
    assert [c.url for c in today.candidates] == ["https://a.example/1"]
    assert "duckduckgo web" in today.failed_engines

    widened = load_pool(path, plain_fallback=True)
    by_url = {c.url: dict(c.positions) for c in widened.candidates}
    assert by_url["https://b.example/2"] == {"duckduckgo web": 1}
    assert by_url["https://a.example/1"] == {"yahoo": 1, "duckduckgo web": 2}
    assert "duckduckgo web" not in widened.failed_engines


def test_duckduckgo_gets_the_plain_words_of_a_query_that_uses_search_syntax() -> None:
    assert plain('"RuntimeError: CUDA out of memory" site:github.com fix') == (
        "RuntimeError CUDA out of memory github.com fix"
    )
    assert sent("duckduckgo plain", '"deadlock detected" postgres') == (
        "duckduckgo web",
        "deadlock detected postgres",
    )
    assert sent("yahoo", '"lock" pg') == ("yahoo", '"lock" pg')
    for query in ('"q" x', "TypeError: x is not a function", "site:example.com x"):
        assert wanted("duckduckgo plain", query) and not wanted("duckduckgo web", query)
        assert wanted("yandex", query)
    assert wanted("duckduckgo web", "plain query") and not wanted("duckduckgo plain", "plain query")


def test_a_failure_caused_by_the_eval_volume_is_unknown_not_dead() -> None:
    quota = {"status": "error", "error": "Adapter endpoint returned HTTP 400", "attempts": 3}
    slow_api = {"status": "error", "error": "Adapter timeout", "block": {"kind": "timeout"}}
    limited = {"status": "blocked", "block": {"kind": "http_429"}, "attempts": 3}
    timed_out = {"status": "error", "error": "timeout", "block": {"kind": "timeout"}}
    for page in (quota, slow_api, limited, timed_out):
        assert volume_failure(page)
    gone = {"status": "not_found", "block": {"kind": "http_404"}}
    wall = {"status": "blocked", "block": {"kind": "cloudflare_challenge"}}
    too_big = {"status": "error", "error": "Response exceeds size cap of 52428800 bytes"}
    broken_pdf = {"status": "error", "error": "PDF parsing timed out", "block": {"kind": "timeout"}}
    for page in (gone, wall, too_big, broken_pdf, {"status": "ok", "words": 900}):
        assert not volume_failure(page)


def test_unreadable_entries_say_whether_the_page_is_dead_or_unknown() -> None:
    assert unreadable_entry({"status": "not_found", "block": {"kind": "http_404"}}) == {
        "readable": False,
        "status": "not_found",
        "grade": None,
    }
    quota = unreadable_entry({"status": "error", "error": "Adapter endpoint returned HTTP 400"})
    assert quota == {"readable": False, "status": "error", "grade": None, "unknown": True}
    assert unreadable_entry({"status": "ok", "words": 900}) is None
    assert unreadable_entry({"status": "ok", "words": 3}) is not None


def test_unknown_pages_are_left_out_of_every_order_and_of_the_ideal() -> None:
    record = {
        "https://a.example/": {"readable": True, "grade": 3},
        "https://b.example/": {
            "readable": False,
            "status": "error",
            "grade": None,
            "unknown": True,
        },
        "https://c.example/": {"readable": False, "status": "not_found", "grade": None},
    }
    grades, unknown = split_judgments(record)
    assert grades == {"https://a.example/": 3, "https://c.example/": None}
    assert unknown == {"https://b.example/"}


def test_the_holdout_is_fixed_by_the_query_id_and_holds_only_private_queries() -> None:
    private = [f"prv-{number:03d}" for number in range(1, 601)]
    held = [query for query in private if held_out(query)]
    # About one private query in three, and never a public one.
    assert 170 <= len(held) <= 230
    assert not any(held_out(f"pub-{number:03d}") for number in range(1, 400))
    # The line is drawn by the ID alone: collecting more queries later moves nobody across.
    assert held[:5] == [query for query in private[:40] if held_out(query)][:5]
    assert [held_out(query) for query in ("prv-001", "prv-002", "prv-003", "prv-004")] == [
        False,
        False,
        False,
        True,
    ]


def test_only_new_training_queries_are_graded_on_one_result_in_two() -> None:
    urls = [f"https://example.org/page/{number}" for number in range(400)]
    new = [f"prv-{number}" for number in range(301, 400)]
    training = next(query for query in new if not held_out(query))
    held = next(query for query in new if held_out(query))
    # Public queries, the first private ones and every held-out query keep all their results.
    for query in ("pub-010", "prv-150", held):
        assert all(graded(query, url) for url in urls)
    kept = [url for url in urls if graded(training, url)]
    assert 160 <= len(kept) <= 240
    # Decided result by result: a list that arrives later changes nothing already decided.
    assert kept == [url for url in reversed(urls) if graded(training, url)][::-1]
    assert [graded(training, url) for url in urls[:3]] == [
        graded(training, url) for url in urls[:3]
    ]
    # Another query draws another half.
    other = next(query for query in new if not held_out(query) and query != training)
    assert kept != [url for url in urls if graded(other, url)]


def test_a_copy_read_instead_of_the_page_counts_as_the_page_itself() -> None:
    # hearth can answer a blocked or gone page from an archived copy and says so. The
    # queries read before that route existed had such a page as dead, so it stays dead.
    live = {"status": "ok", "words": 900, "warnings": []}
    copy = {"status": "ok", "words": 900, "warnings": ["archived_copy"]}
    assert unreadable_entry(live) is None
    entry = unreadable_entry(copy)
    assert entry is not None and entry["readable"] is False and entry["grade"] is None
    assert "unknown" not in entry  # dead, not a failure of this eval's volume
    assert is_copy(copy) and is_copy({"warnings": ["open_copy"]}) and not is_copy(live)


def test_the_grader_runs_outside_the_session_that_started_it_with_a_current_claude() -> None:
    inside = {
        "PATH": "/bin",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_EXECPATH": "/app/claude",
        "HOME": "/h",
    }
    # The session's marker would have the call refused as a nested session.
    assert clean_env(inside) == {"PATH": "/bin", "HOME": "/h"}
    # The app's own Claude Code before whatever `claude` is on PATH; an override before both.
    assert model_command(inside) == "/app/claude"
    assert model_command({**inside, "HEARTH_JUDGE_CLAUDE": "/mine"}) == "/mine"
    assert model_command({"PATH": "/bin"}) == "claude"
