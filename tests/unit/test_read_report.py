"""The report must only claim reads, sites and client sessions present in its files."""

import errno
import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.config import paths
from tests.support.platform import needs_symlinks


def _write(path: Path, *rows: dict[str, Any]) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _read(day: int, host: str, client: list[dict[str, object]]) -> dict[str, Any]:
    return {
        "start": f"2026-11-{day:02d}T09:30:00+00:00",
        "ms": 24,
        "host": host,
        "tier": "direct",
        "status": "ok",
        "block": None,
        "cached": False,
        "words": 13,
        "egress": "direct",
        "surface": "cli",
        "tool": "scrape",
        "client": client,
    }


def _run(*args: str) -> list[str]:
    result = CliRunner().invoke(app, ["reads", *args])
    assert result.exit_code == 0, result.output
    return result.output.splitlines()


def _json(*args: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    header, *rows = _run("--json", *args)
    return json.loads(header)["coverage"], [json.loads(row) for row in rows]


def test_report_filters_grouping_and_exact_time_coverage() -> None:
    folder = paths().log_file.parent / "reads"
    process = {"pid": 17, "start": 80.5, "name": "codex"}
    one = _read(20, "a.example", [{"pid": 22, "start": 81.2, "name": "python"}, process])
    two = _read(21, "b.example", [{"pid": 26, "start": 82.9, "name": "uv"}, process])
    two["final_host"] = "docs.example"
    three = _read(21, "a.example", [])
    search = {
        "start": "2026-11-21T10:04:16Z",
        "ms": 20,
        "status": "ok",
        "results": 3,
        "client": [],
        "tool": "search",
        "surface": "mcp",
    }
    _write(folder / "reads-2026-11-20.jsonl", one)
    _write(folder / "reads-2026-11-21.jsonl", two, search, three)
    coverage, days = _json("--by", "day")
    assert "discovery" in coverage["scope"] and "in-process" in _run()[0]
    assert coverage["first"] == "2026-11-20T09:30:00Z"
    assert coverage["last"] == "2026-11-21T10:04:16Z"
    assert (coverage["reads"], coverage["without_client"], coverage["searches"]) == (3, 1, 1)
    assert [(r["day"], r["reads"], r["searches"]) for r in days] == [
        ("2026-11-20", 1, 0),
        ("2026-11-21", 2, 1),
    ]
    _, clients = _json("--by", "client")
    assert any(row["reads"] == 2 and "Codex" in row["client"] for row in clients)
    new_coverage, raw = _json(
        "--raw", "--since", "2026-11-21", "--until", "2026-11-21", "--site", "A.EXAMPLE"
    )
    assert raw == [three] and new_coverage["reads"] == new_coverage["without_client"] == 1
    assert _run("--by", "site")[0].startswith("Coverage")
    assert any("a.example" in line for line in _run("--by", "site"))
    _, hours = _json("--by", "hour")
    assert len(hours) == 3
    _, tools = _json("--by", "tool")
    assert {r["tool"]: r["reads"] for r in tools} == {"scrape": 3, "search": 0}


def test_client_pid_reuse_and_unrecognised_raw_names() -> None:
    folder = paths().log_file.parent / "reads"
    one = _read(20, "a.example", [{"pid": 7, "start": 20.2, "name": "claude"}])
    two = _read(20, "b.example", [{"pid": 7, "start": 20.23, "name": "claude"}])
    unknown = _read(
        20,
        "c.example",
        [
            {"pid": 14, "start": 30.4, "name": "python"},
            {"pid": 12, "start": 25.2, "name": "custom-agent"},
        ],
    )
    _write(folder / "reads-2026-11-20.jsonl", one, two, unknown)
    _, rows = _json("--by", "client")
    assert len(rows) == 3
    assert sum("Claude" in row["client"] for row in rows) == 2
    assert any("python" in row["client"] and "custom-agent" in row["client"] for row in rows)


def test_prejournal_history_only_and_no_fabricated_aggregate_reads() -> None:
    file = paths().log_file
    legacy = {"time": "2026-11-18T08:00:00+00:00", "status": "ok", "milliseconds": 31}
    one = _read(20, "a.example", [])
    _write(file.parent / "reads/reads-2026-11-20.jsonl", one)
    _write(
        file.with_suffix(".jsonl.1"),
        {**legacy, "operation": "diagnostic", "private": "NEVER-PRINT"},
        {
            "time": "2026-11-18T07:00:00Z",
            "operation": "search",
            "event": "deep_read_failed",
            "reason": "RuntimeError",
        },
        {**legacy, "operation": "scrape", "host": "b.example", "traceback": "NEVER-PRINT"},
        {**legacy, "operation": "batch", "pages": 5, "pages_read": 3, "host": "c.example"},
        {**legacy, "operation": "evidence-read", "pages": 4, "pages_read": 2},
        {**legacy, "operation": "map", "host": "c.example"},
    )
    _write(
        file,
        {**legacy, "time": one["start"], "operation": "scrape", "host": "a.example"},
        {**legacy, "time": "2026-11-22T08:00:00Z", "operation": "batch", "pages": 42},
    )
    coverage, raw = _json("--raw")
    assert coverage["reads"] == coverage["without_client"] == 7
    assert coverage["without_site"] == coverage["unitemised_reads"] == 5
    assert coverage["legacy_requests"] == 1
    assert coverage["searches"] == 0 and coverage["unconfirmed_pages"] == 4
    assert "successful" in coverage["legacy"]
    assert "site only; batch and evidence reads not itemised" in coverage["legacy"]
    assert len(raw) == 2 and "NEVER-PRINT" not in str(raw)
    assert coverage["legacy_before"] == "2026-11-20"
    _, sites = _json("--by", "site")
    assert {r["site"]: r["reads"] for r in sites} == {
        "(unknown site)": 5,
        "a.example": 1,
        "b.example": 1,
        "c.example": 0,
    }


@needs_symlinks
def test_empty_history_and_symlinks_are_not_read(tmp_path: Path) -> None:
    file = paths().log_file
    _write(tmp_path / "private", _read(20, "private.example", []))
    (file.parent / "reads").mkdir(parents=True)
    (file.parent / "reads/reads-2026-11-20.jsonl").symlink_to(tmp_path / "private")
    file.symlink_to(tmp_path / "private")
    coverage, raw = _json("--raw")
    assert raw == [] and coverage["first"] is None and coverage["last"] is None
    assert coverage["reads"] == 0


def test_bad_date_range_is_rejected() -> None:
    result = CliRunner().invoke(app, ["reads", "--since", "2026-11-21", "--until", "2026-11-20"])
    assert result.exit_code != 0 and "--since" in result.output


def test_timestamp_outside_utc_range_is_counted_as_invalid() -> None:
    folder = paths().log_file.parent / "reads"
    row = _read(20, "ok.example", [])
    _write(folder / "reads-2026-11-20.jsonl", {**row, "start": "0001-01-01T00:00:00+01:00"}, row)
    coverage, _ = _json()
    assert coverage["reads"] == coverage["invalid_rows"] == 1


@pytest.mark.parametrize("opening_a_folder_is_refused", [False, True])
def test_regular_file_replaced_by_directory_after_listing(
    monkeypatch: pytest.MonkeyPatch, opening_a_folder_is_refused: bool
) -> None:
    path = paths().log_file.parent / "reads/reads-2026-11-20.jsonl"
    _write(path, _read(20, "b.example", []))
    real_open = os.open

    def replace_at_open(name: Any, *args: Any, **kwargs: Any) -> int:
        # POSIX opens the name inside a folder descriptor; Windows opens the whole path.
        if Path(name).name == path.name and path.is_file():
            path.unlink()
            path.mkdir()
            if opening_a_folder_is_refused:  # what Windows does
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real_open(name, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_at_open)
    coverage, rows = _json()
    assert rows == [] and coverage["skipped_files"] == 1
