"""Check `changes` replies against the registries and GitHub, read directly.

    uv run python evals/tools/changes_check.py [--since YYYY-MM-DD] [--max-chars N]
        [--only pypi:fastapi,github:nodejs/node] [--gold-cache DIR] [--save DIR]
        [--reports DIR]

For each of 12 popular, active targets (4 PyPI, 4 npm, 4 GitHub) it reads the gold answer
straight from the APIs with its own simple code, calls the `changes` MCP tool (through the
local daemon, as an agent does) and checks the reply an agent reads:

- current: the header names the registry's current version (PyPI `info.version` from the
  JSON API, which hearth itself does not read; npm `dist-tags.latest`; for a GitHub
  repository the highest stable release tag without a package prefix);
- count: the header's number of releases since the date equals the gold count;
- listed: every gold version since the date appears with its version and date;
- dates: each listed date equals the gold date (PyPI's first upload, npm `time`, GitHub
  `published_at`, as UTC days);
- notes: the newest release has notes in the reply;
- size: the reply is within max_chars; and the wall time of the tool call.

Pre-releases are left out of the gold unless the current version is one; yanked PyPI
versions are left out. GitHub is asked for at most three pages of 100 releases per target.
`--gold-cache` keeps the gold answers on disk and reuses them, so development runs spend
no GitHub quota (60 requests an hour without a token). `--reports DIR` checks saved
`hearth changes <target> --since D --json` reports (one `<target>.json` per target, with
`:`, `/` and `@` written as `_`) rendered by this checkout instead of calling the tool.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import quote

import httpx
from packaging.version import InvalidVersion, Version

from hearth.changes.models import ChangesReport
from hearth.changes.render import render_changes
from hearth.mcp import server as mcp_server

TARGETS = (
    "pypi:fastapi",
    "pypi:pydantic",
    "pypi:numpy",
    "pypi:django",
    "npm:react",
    "npm:@playwright/test",
    "npm:vite",
    "npm:typescript",
    "github:rust-lang/rust",
    "github:kubernetes/kubernetes",
    "github:nodejs/node",
    "github:denoland/deno",
)
_PRE = re.compile(r"\d-|\d(?:a|b|rc|alpha|beta|dev|pre|preview)\.?\d*$|canary|nightly", re.I)


@dataclass
class Gold:
    current: str
    versions: dict[str, date]  # version -> UTC day, since the date, pre-releases dropped
    github_pages: int = 0
    notes_newest: bool | None = None  # GitHub targets only: the newest release has a body


@dataclass
class Row:
    target: str
    checks: dict[str, str] = field(default_factory=dict)
    seconds: float = 0.0
    chars: int = 0
    detail: list[str] = field(default_factory=list)


class Source:
    def __init__(self, cache: Path | None) -> None:
        self.cache = cache
        self.client = httpx.Client(timeout=60, headers={"User-Agent": "hearth-changes-check"})
        self.github_calls = 0

    def get(self, url: str, headers: dict[str, str] | None = None) -> tuple[bytes, dict[str, str]]:
        key = hashlib.sha256(url.encode()).hexdigest()[:24]
        if self.cache and (self.cache / f"{key}.json").exists():
            meta = json.loads((self.cache / f"{key}.meta").read_text())
            return (self.cache / f"{key}.json").read_bytes(), meta
        if "api.github.com" in url:
            self.github_calls += 1
        response = self.client.get(url, headers=headers or {}, follow_redirects=True)
        response.raise_for_status()
        meta = {k.lower(): v for k, v in response.headers.items() if k.lower() == "link"}
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)
            (self.cache / f"{key}.json").write_bytes(response.content)
            (self.cache / f"{key}.meta").write_text(json.dumps(meta))
        time.sleep(1)  # one request at a time, spaced, per AGENTS.md
        return response.content, meta


def _day(stamp: str) -> date:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC).date()


def _pep440_pre(version: str) -> bool:
    try:
        return Version(version).is_prerelease
    except InvalidVersion:
        return True


def gold_pypi(source: Source, name: str, since: date) -> Gold:
    data = json.loads(source.get(f"https://pypi.org/pypi/{name}/json")[0])
    current = data["info"]["version"]
    keep_pre = _pep440_pre(current)
    versions = {}
    for version, files in data["releases"].items():
        if not files or all(f.get("yanked") for f in files):
            continue
        day = min(_day(f["upload_time_iso_8601"]) for f in files)
        if day >= since and (keep_pre or not _pep440_pre(version)):
            versions[version] = day
    return Gold(current, versions)


def gold_npm(source: Source, name: str, since: date) -> Gold:
    data = json.loads(source.get("https://registry.npmjs.org/" + quote(name, safe="@"))[0])
    current = data["dist-tags"]["latest"]
    keep_pre = "-" in current
    versions = {}
    for version in data["versions"]:
        stamp = data["time"].get(version)
        if stamp and _day(stamp) >= since and (keep_pre or "-" not in version.split("+")[0]):
            versions[version] = _day(stamp)
    return Gold(current, versions)


def _numbers(tag: str) -> tuple[int, ...]:
    match = re.search(r"(\d+(?:\.\d+)*)", tag)
    return tuple(int(n) for n in match[1].split(".")) if match else ()


def gold_github(source: Source, repo: str, since: date) -> Gold:
    url: str | None = f"https://api.github.com/repos/{repo}/releases?per_page=100"
    releases: list[dict[str, object]] = []
    pages = 0
    while url and pages < 3:
        body, meta = source.get(url, {"Accept": "application/vnd.github+json"})
        page = json.loads(body)
        releases += page
        pages += 1
        link = re.search(r'<([^>]+)>;\s*rel="next"', meta.get("link", ""))
        url = link[1] if link else None
        if not page or min(_day(str(r["published_at"])) for r in page) < since:
            break
    published = [r for r in releases if not r["draft"] and r["published_at"]]

    def pre(release: dict[str, object]) -> bool:
        return bool(release["prerelease"]) or bool(_PRE.search(str(release["tag_name"])))

    stable = [
        r for r in published if not pre(r) and re.fullmatch(r"v?\d[\w.]*", str(r["tag_name"]))
    ]
    best = max(
        stable,
        key=lambda r: (_numbers(str(r["tag_name"])), str(r["published_at"])),
        default={"tag_name": "(no stable release read)"},
    )
    recent = [r for r in published if _day(str(r["published_at"])) >= since and not pre(r)]
    newest = max(recent, key=lambda r: str(r["published_at"])) if recent else None
    return Gold(
        str(best["tag_name"]),
        {str(r["tag_name"]): _day(str(r["published_at"])) for r in recent},
        pages,
        bool(newest and str(newest.get("body") or "").strip()),
    )


async def call_tool(target: str, since: date, max_chars: int) -> tuple[str, float]:
    started = time.monotonic()
    result = await mcp_server.server.call_tool(
        "changes", {"target": target, "since": since.isoformat(), "max_chars": max_chars}
    )
    took = time.monotonic() - started
    text = "\n".join(item.text for item in result.content if item.type == "text")
    return text, took


def listed(reply: str) -> dict[str, str]:
    """Version -> date for every release the reply lists one by one."""
    found = {m[1]: m[2] for m in re.finditer(r"^## (\S+) · (\d{4}-\d\d-\d\d)", reply, re.M)}
    for line in reply.splitlines():
        if line.startswith(("Notes left out to fit: ", "Without release notes: ")):
            for m in re.finditer(r"(\S+) \((\d{4}-\d\d-\d\d)\)", line.split(": ", 1)[1]):
                found.setdefault(m[1], m[2])
    return found


_TITLE = re.compile(r"## \S+ · \d{4}-\d\d-\d\d")


def newest_has_notes(reply: str, newest: str) -> bool:
    """The release's section has a line of notes before the next release or the lists.

    Notes may open with their own heading (pydantic's start with "## v2.14.3 (...)"),
    so only a line in the release title's shape ("## 1.2.3 · 2026-01-02") ends a section.
    """
    match = re.search(rf"^## {re.escape(newest)} · [^\n]*\n([^\n]*)", reply, re.M)
    first = match[1] if match else ""
    return bool(first.strip()) and not _TITLE.match(first) and not first.startswith("[notes cut")


def check(target: str, gold: Gold, reply: str, max_chars: int) -> Row:
    row = Row(target)
    head = reply.split("\n", 3)[:3]
    current = re.search(r"· current (\S+), released", head[0]) if head else None
    row.checks["current"] = "yes" if current and current[1] == gold.current else "NO"
    if row.checks["current"] == "NO":
        row.detail.append(f"current: reply {current[1] if current else None}, gold {gold.current}")
    count = re.search(r"Releases since \S+: (at least )?(\d+)", reply)
    row.checks["count"] = "yes" if count and int(count[2]) == len(gold.versions) else "NO"
    if row.checks["count"] == "NO":
        row.detail.append(f"count: reply {count[0] if count else None}, gold {len(gold.versions)}")
    shown = listed(reply)
    missing = [v for v in gold.versions if v not in shown]
    summarised = re.search(r"Older releases not listed one by one: (\d+)", reply)
    row.checks["listed"] = (
        "yes" if not missing else f"{len(gold.versions) - len(missing)}/{len(gold.versions)}"
    )
    if missing:
        row.detail.append(
            f"not listed one by one: {', '.join(missing[:8])}{'…' if len(missing) > 8 else ''}"
            + (f" ({summarised[1]} in the summarised range)" if summarised else "")
        )
    extra = [v for v in shown if v not in gold.versions]
    if extra:
        row.detail.append(f"listed but not gold: {', '.join(extra[:8])}")
    wrong = [v for v, d in gold.versions.items() if v in shown and shown[v] != d.isoformat()]
    row.checks["dates"] = "yes" if not wrong else f"{len(wrong)} wrong"
    if wrong:
        row.detail.append(
            "dates: " + ", ".join(f"{v} {shown[v]}≠{gold.versions[v]}" for v in wrong[:5])
        )
    newest = max(gold.versions, key=lambda v: gold.versions[v], default=None)
    if newest is None:
        row.checks["notes"] = "n/a"
    else:
        # Several releases can share the newest day; any of them with notes counts as newest.
        same_day = [v for v, d in gold.versions.items() if d == gold.versions[newest]]
        row.checks["notes"] = "yes" if any(newest_has_notes(reply, v) for v in same_day) else "NO"
        if row.checks["notes"] == "NO":
            row.detail.append("no notes for " + ", ".join(same_day) + ": " + reply.splitlines()[-1])
    row.checks["size"] = "yes" if len(reply) <= max_chars else "NO"
    row.chars = len(reply)
    return row


def gold_for(source: Source, target: str, since: date) -> Gold:
    ecosystem, name = target.split(":", 1)
    return {"pypi": gold_pypi, "npm": gold_npm, "github": gold_github}[ecosystem](
        source, name, since
    )


async def run(args: argparse.Namespace) -> int:
    since = (
        date.fromisoformat(args.since)
        if args.since
        else date.today().replace(year=date.today().year - 1)
    )
    targets = args.only.split(",") if args.only else list(TARGETS)
    source = Source(Path(args.gold_cache) if args.gold_cache else None)
    rows = []
    for target in targets:
        gold = gold_for(source, target, since)
        if args.reports:
            name = re.sub(r"[:/@]", "_", target) + ".json"
            report = ChangesReport.model_validate_json((Path(args.reports) / name).read_text())
            reply, took = render_changes(report, args.max_chars), 0.0
        else:
            reply, took = await call_tool(target, since, args.max_chars)
        row = check(target, gold, reply, args.max_chars)
        row.seconds = took
        rows.append(row)
        if args.save:
            out = Path(args.save)
            out.mkdir(parents=True, exist_ok=True)
            (out / (re.sub(r"[^\w.-]+", "_", target) + ".txt")).write_text(reply)
    columns = ("current", "count", "listed", "dates", "notes", "size")
    print(
        f"since {since} · max_chars {args.max_chars} · gold GitHub requests {source.github_calls}"
    )
    print("| target | " + " | ".join(columns) + " | chars | seconds |")
    print("|---|" + "---|" * (len(columns) + 2))
    for row in rows:
        cells = " | ".join(row.checks.get(c, "") for c in columns)
        print(f"| {row.target} | {cells} | {row.chars:,} | {row.seconds:.1f} |")
    for row in rows:
        for line in row.detail:
            print(f"- {row.target}: {line}")
    return 0 if all(v in {"yes", "n/a"} for row in rows for v in row.checks.values()) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--since")
    parser.add_argument("--max-chars", type=int, default=6000)
    parser.add_argument("--only")
    parser.add_argument("--gold-cache")
    parser.add_argument("--save")
    parser.add_argument("--reports")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
