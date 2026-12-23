"""`hearth stats` tells hearth's own failures from the site's answers (synthetic logs only)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import httpx
import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.daemon import loopback
from hearth.daemon.stats import STATUS_OUTCOMES, UsageStats, outcome, read_stats
from hearth.daemon.stats_report import render_stats
from hearth.models import SearchStatus, Status
from tests.support.cli_help import help_text

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def row(operation: str = "scrape", **fields: object) -> dict[str, object]:
    base: dict[str, object] = {
        "time": (NOW - timedelta(hours=1)).isoformat(),
        "operation": operation,
        "host": "",
        "tier": None,
        "status": "ok",
        "block_kind": None,
        "milliseconds": 100,
        "words": 0,
        "cached": False,
    }
    return {**base, **fields}


def page(host: str, status: str, kind: str | None = None, **fields: object) -> dict[str, object]:
    return row(host=host, tier="browser", status=status, block_kind=kind, **fields)


def write_log(tmp_path: Path, rows: list[dict[str, object] | str]) -> Path:
    path = tmp_path / "hearth.log"
    path.write_text(
        "".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows),
        encoding="utf-8",
    )
    return path


def fixture_rows() -> list[dict[str, object] | str]:
    return [
        page("a.test", "ok", milliseconds=100),
        page("a.test", "blocked", "cloudflare_challenge", milliseconds=300),
        page("b.test", "error", "timeout", milliseconds=500),
        page("b.test", "error", "timeout", cached=True, milliseconds=1),
        row(host="c.test", tier="direct", status="ok"),
        row(host="c.test", tier="direct", status="not_found", block_kind="http_404"),
        row(status="error"),
        row("batch", tier="batch", status="error", pages=5, pages_read=3, milliseconds=900),
        row("batch", tier="batch", pages=2, pages_read=2, milliseconds=100),
        row("search", tier="search"),
        row("search", tier="search", status="empty", empty_search=True),
        row("batch-search", tier="search", status="degraded"),
        row("evidence", tier="evidence"),
        row("evidence", tier="evidence", status="error"),
        row("scrape", time=(NOW - timedelta(days=9)).isoformat(), tier="browser", status="error"),
        "not json",
        row("changes", tier="changes"),
    ]


EXPECTED = """\
Requests: 14 in 7 days
Page reads: 6 · read 33.3% · refused by the site 33.3% · failed 33.3% · other 0.0%
Failed: timeout 2 (1 answered from a remembered failure)
Refused: cloudflare_challenge 1, http_404 1
Ended before a read: 1 · unknown 1
Batch reads: 2 calls · 5 of 7 pages read (71.4%) · every page read in 1 calls
Search calls: 3 (1 batch) · degraded 1 · empty 1
Evidence: 2 calls · 1 failed
Tier | requests | read | refused | failed | median ms
batch | 2 | 50.0% | - | 50.0% | 500
browser | 4 | 25.0% | 25.0% | 50.0% | 200
direct | 2 | 50.0% | 50.0% | 0.0% | 100
evidence | 2 | 50.0% | - | 50.0% | 100
search | 3 | 33.3% | - | - | 100
service | 1 | 0.0% | - | 100.0% | 100
Hosts with a failed or refused read: 3 of 3 (--hosts 0 lists every host)
Host | requests | read | refused | failed | median ms
b.test | 2 | 0.0% | 0.0% | 100.0% | 250.5
a.test | 2 | 50.0% | 50.0% | 0.0% | 200
c.test | 2 | 50.0% | 50.0% | 0.0% | 100
Warnings: 1 malformed log lines skipped"""


def usage(tmp_path: Path, rows: list[dict[str, object] | str]) -> UsageStats:
    return read_stats(write_log(tmp_path, rows), days=7, now=NOW)


def test_every_status_the_code_can_produce_is_classified() -> None:
    produced = {*get_args(Status), *get_args(SearchStatus), "cancelled"}
    assert produced <= set(STATUS_OUTCOMES), sorted(produced - set(STATUS_OUTCOMES))


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("ok", "read"),
        ("blocked", "refused"),
        ("login_wall", "refused"),
        ("not_found", "refused"),
        ("error", "failed"),
        ("unsupported", "other"),
        ("cancelled", "other"),
        ("never-seen-before", "other"),
    ],
)
def test_outcome_by_status(status: str, expected: str) -> None:
    assert outcome(status) == expected


def test_page_reads_split_into_read_refused_failed(tmp_path: Path) -> None:
    stats = usage(tmp_path, fixture_rows())
    assert (stats.page_reads, stats.page_read, stats.page_refused, stats.page_failed) == (
        6,
        2,
        2,
        2,
    )
    assert stats.failed_kinds == {"timeout": 2}
    assert stats.refused_kinds == {"cloudflare_challenge": 1, "http_404": 1}
    assert stats.remembered_failures == 1
    assert stats.requests == 14
    assert stats.invalid_lines == 1


def test_a_row_without_a_tier_is_not_a_page_read(tmp_path: Path) -> None:
    stats = usage(tmp_path, [row(status="error"), row(status="blocked")])
    assert stats.page_reads == 0
    assert stats.by_tier["service"].requests == 2


def test_ended_before_a_read_counts_only_unread_scrapes(tmp_path: Path) -> None:
    calls = [
        row(status="error", ended="cancelled", http_status=500),
        row(status="cancelled", ended="cancelled"),
        row(status="error", ended="RuntimeError"),
        row(status="error", http_status=422),
        row(status="error"),
    ]
    excluded = [row(), page("a.test", "error"), row("batch", status="error", http_status=409)]
    text = render_stats(usage(tmp_path, [*calls, *excluded]))
    assert (
        "Ended before a read: 5 · cancelled 2, HTTP 422 1, RuntimeError 1, unknown 1"
        in text.splitlines()
    )
    assert "Ended before a read" not in render_stats(usage(tmp_path, excluded))


def test_batch_pages_are_counted_not_calls(tmp_path: Path) -> None:
    stats = usage(tmp_path, fixture_rows())
    assert (stats.batch_calls, stats.batch_pages, stats.batch_pages_read) == (2, 7, 5)
    assert stats.batch_complete == 1


def test_batch_search_and_evidence_rows_are_kept(tmp_path: Path) -> None:
    stats = usage(tmp_path, fixture_rows())
    assert (stats.searches, stats.batch_searches, stats.degraded_searches) == (3, 1, 1)
    assert stats.empty_searches == 1
    assert (stats.evidence_calls, stats.evidence_failed) == (2, 1)


def test_old_rows_and_other_operations_are_dropped(tmp_path: Path) -> None:
    stats = usage(tmp_path, fixture_rows())
    assert "changes" not in set(stats.by_tier)
    assert stats.by_tier["browser"].requests == 4


def test_hosts_order_failed_then_refused_then_name(tmp_path: Path) -> None:
    rows = [
        page("z.test", "error", "timeout"),
        page("m.test", "blocked", "http_403"),
        page("m.test", "blocked", "http_403"),
        page("b.test", "error", "dns"),
        page("a.test", "error", "dns"),
        page("ok.test", "ok"),
    ]
    text = render_stats(usage(tmp_path, rows))
    names = [line.split(" | ")[0] for line in text.splitlines() if line.endswith("ms") is False]
    hosts = [n for n in names if n.endswith(".test")]
    assert hosts == ["a.test", "b.test", "z.test", "m.test"]


def many_hosts(count: int) -> list[dict[str, object] | str]:
    return [page(f"h{i:02d}.test", "error", "timeout") for i in range(count)] + [
        page("fine.test", "ok")
    ]


def host_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if ".test | " in line]


def test_host_table_default_is_fifteen(tmp_path: Path) -> None:
    text = render_stats(usage(tmp_path, many_hosts(20)))
    assert len(host_lines(text)) == 15
    assert "Hosts with a failed or refused read: 20 of 21" in text


def test_hosts_zero_lists_every_host_including_all_ok(tmp_path: Path) -> None:
    text = render_stats(usage(tmp_path, many_hosts(20)), hosts=0)
    assert len(host_lines(text)) == 21
    assert any(line.startswith("fine.test | 1 | 100.0%") for line in host_lines(text))


def test_empty_host_keeps_its_label(tmp_path: Path) -> None:
    text = render_stats(usage(tmp_path, [page("", "error", "timeout")]))
    assert "(multiple/none) | 1 | 0.0% | 0.0% | 100.0% | 100" in text


def test_exact_report_for_the_fixture(tmp_path: Path) -> None:
    assert render_stats(usage(tmp_path, fixture_rows())) == EXPECTED


def test_empty_log_says_so_and_does_not_divide_by_zero(tmp_path: Path) -> None:
    text = render_stats(usage(tmp_path, []))
    assert text == "No requests in the last 7 days."


def test_missing_log_is_an_empty_log(tmp_path: Path) -> None:
    stats = read_stats(tmp_path / "absent.log", days=7, now=NOW)
    assert stats.requests == 0


def test_old_summary_fields_keep_their_meaning(tmp_path: Path) -> None:
    stats = usage(tmp_path, fixture_rows())
    browser = stats.by_tier["browser"]
    assert browser.success_rate == 0.25
    assert (browser.read, browser.refused, browser.failed) == (1, 1, 2)
    assert stats.block_kinds["timeout"] == 2


def test_command_rejects_negative_hosts_and_lists_the_option() -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["stats", "--hosts", "-1"]).exit_code != 0
    assert "--hosts" in help_text(app, "stats")


def test_the_rust_page_read_is_reported_only_while_it_is_on(tmp_path: Path) -> None:
    quiet = usage(tmp_path, [])
    assert "Rust" not in render_stats(quiet)

    busy = quiet.model_copy(update={"page_core": {"read": 1204, "left: a control character": 3}})

    line = "Rust page read since the daemon started: read 1,204, left: a control character 3"
    assert line in render_stats(busy)


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        (200, True),
        (500, False),
        (None, False),
    ],
)
def test_the_command_asks_the_running_daemon_what_rust_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: int | None, shown: bool
) -> None:
    known = usage(tmp_path, []).model_copy(update={"page_core": {"read": 7}})

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/stats"
        if answer is None:
            raise httpx.ConnectError("no daemon")
        return httpx.Response(answer, json=known.model_dump(mode="json"))

    monkeypatch.setattr(loopback, "transport", lambda _address: httpx.MockTransport(reply))

    result = CliRunner().invoke(app, ["stats"])

    assert result.exit_code == 0, result.output
    assert ("Rust page read since the daemon started: read 7" in result.output) is shown
