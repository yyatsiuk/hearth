"""A league's scoreboard, Freddie Mac's weekly mortgage survey, and the Fed's target-range table
and meeting calendar as compact records, each with its own date first.

docs/DESIGN.md section 6, Publisher records for evidence. Read as data or pages these lost the
asked fact: ESPN's scoreboard is 270 KB of JSON whose times are UTC without a zone, Freddie
Mac's file runs oldest first from 1971, the Fed's range sits under 3,500 characters of prose,
and its calendar lists every meeting since 2021 (fresh-facts run, 2026-11-26).
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from lxml import html

from hearth.engine.adapters.official_queries import Record, Summary

_EASTERN = ZoneInfo("America/New_York")
_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip
_MEETING = re.compile(
    r"\b(" + "|".join(_MONTHS) + r"|Jan/Feb|Apr/May|Oct/Nov)\s+(\d{1,2})(?:-(\d{1,2}))?(\*?)"
    r"(?![\d,])"
)


def scoreboard_record(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    match = re.fullmatch(r"/apis/site/v2/sports/([a-z]+)/([a-z0-9.-]+)/scoreboard", path)
    if match is None or not q.keys() <= {"dates", "limit"}:
        return None
    if not re.fullmatch(r"(?:\d{8})?", q.get("dates", "")):
        return None
    return Record("scoreboard", f"{match[1]}/{match[2]}", url)


def freddie_record(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    return Record("pmms", "PMMS", url) if path == "/pmms/docs/PMMS_history.csv" and not q else None


def fed_record(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    kinds = {
        "/monetarypolicy/openmarket.htm": "fed_range",
        "/monetarypolicy/fomccalendars.htm": "fomc",
    }
    return Record(kinds[path], path, url) if path in kinds and not q else None


def obj(body: bytes) -> dict[str, Any]:
    # Not official_data.obj: this module is imported by the address table that module needs.
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _team(side: dict[str, Any]) -> str:
    return str(side["team"].get("abbreviation") or side["team"]["displayName"])


def scoreboard(record: Record, body: bytes) -> Summary:
    data = obj(body)
    events: list[dict[str, Any]] = data["events"]
    read = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    fields = [f"ESPN scoreboard · {record.key} · {len(events)} games · read {read}"]
    for event in events[:16]:
        game = event["competitions"][0]
        away = next(s for s in game["competitors"] if s["homeAway"] == "away")
        home = next(s for s in game["competitors"] if s["homeAway"] == "home")
        status = event["status"]["type"]
        start = datetime.fromisoformat(str(event["date"]).replace("Z", "+00:00"))
        # ESPN's own pages show Pacific times without saying so; this names both zones.
        when = f"{start:%Y-%m-%d %H:%M} UTC ({start.astimezone(_EASTERN):%I:%M %p} ET)"
        score = (
            f"{_team(away)} at {_team(home)}"
            if status.get("state") == "pre"
            else f"{_team(away)} {away.get('score', '?')}, {_team(home)} {home.get('score', '?')}"
        )
        detail = status.get("detail") or status.get("description", "")
        venue = game.get("venue", {}).get("fullName", "")
        fields.append(" · ".join(filter(None, (score, detail, f"starts {when}", venue))))
    if not events:
        fields.append("No games on this day.")
    return Summary(f"ESPN scoreboard · {record.key}", tuple(fields), ("score", "status", "start"))


def _iso(value: str) -> str:
    month, day, year = value.split("/")
    return f"{year}-{int(month):02d}-{int(day):02d}"


def pmms(_record: Record, body: bytes) -> Summary:
    rows = list(csv.reader(io.StringIO(body.decode("utf-8", "replace"))))
    header = [h.strip() for h in rows[0]]
    i30, i15 = header.index("pmms30"), header.index("pmms15")
    weeks = [r for r in rows[1:] if len(r) > i30 and r[i30].strip()]
    if not weeks:
        raise ValueError("No PMMS weeks")
    latest = weeks[-1]
    fields = [
        f"Freddie Mac Primary Mortgage Market Survey · latest week {_iso(latest[0])} · weekly "
        "averages, newest first"
    ]
    for row in reversed(weeks[-5:]):
        rate15 = row[i15].strip() if len(row) > i15 else ""
        fields.append(
            f"Week of {_iso(row[0])}: 30-year fixed {row[i30].strip()}%"
            + (f", 15-year fixed {rate15}%" if rate15 else "")
        )
    if len(weeks) > 52:
        ago = weeks[-53]
        fields.append(f"A year earlier, week of {_iso(ago[0])}: 30-year fixed {ago[i30].strip()}%")
    return Summary(
        "Freddie Mac weekly mortgage rates", tuple(fields), ("week", "30-year", "15-year")
    )


def _text(body: bytes) -> str:
    # Each text node apart: a month and its days sit in neighbouring elements.
    return " ".join(" ".join(html.fromstring(body).itertext()).split())


def fed_range(record: Record, body: bytes, calendar: bytes | None = None) -> Summary:
    """The current range and its last change; with the FOMC calendar, the latest meeting that
    kept it. The page's own stamp lags the fact: "Last Update: September 16, 2026" while the
    October 27-28 meeting held the range (fresh re-run, 2026-11-26)."""
    tree = html.fromstring(body)
    for table in tree.xpath("//table"):
        heads = [" ".join(th.text_content().split()) for th in table.xpath(".//th")]
        rows = [
            [" ".join(td.text_content().split()) for td in tr.xpath("./td|./th")]
            for tr in table.xpath(".//tr")[1:]
        ]
        if "Level (%)" in heads and rows and len(rows[0]) == 4:
            break
    else:
        raise ValueError("No target-range table")
    year = table.xpath("string(preceding::h4[1])").strip()[:4]
    when, up, down, level = rows[0]
    change = f"+{up}" if up not in {"0", ""} else f"-{down}"
    fields = [
        f"Federal funds target range: {level} percent · last changed {when}, {year} "
        f"({change} basis points)"
    ]
    if calendar is not None and (held := _held_since(calendar, f"{when} {year}")):
        fields.append(f"Kept at the latest FOMC meeting, {held} (the Fed's FOMC calendar)")
    fields += [f"Before that: {w}, {year}: {lv} percent" for w, _, _, lv in rows[1:3]]
    if updated := re.search(r"Last Update:\s*([A-Z][a-z]+ \d{1,2}, \d{4})", _text(body)):
        fields.append(f"The table page's own stamp: Last Update {updated[1]}")
    return Summary("FOMC target federal funds range", tuple(fields), ("date", "level"))


def _held_since(calendar: bytes, changed: str) -> str | None:
    """The latest meeting held after the change, when there is one."""
    try:
        since = datetime.strptime(changed, "%B %d %Y").date()
    except ValueError:
        return None
    today = datetime.now(UTC).date()
    held = [label for day, label in _meetings(_text(calendar)) if since < day < today]
    return held[-1] if held else None


def fed_range_paired(record: Record, first: Any, companion: Any) -> Summary:
    calendar = companion.body if companion is not None and companion.status == 200 else None
    return fed_range(record, first.body, calendar)


def _meetings(text: str) -> list[tuple[date, str]]:
    found: list[tuple[date, str]] = []
    for section in re.finditer(r"(\d{4}) FOMC Meetings(.*?)(?=\d{4} FOMC Meetings|$)", text):
        year = int(section[1])
        for m in _MEETING.finditer(section[2]):
            month = m[1].split("/")[-1]
            index = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(month[:3]))
            end = int(m[3] or m[2])
            label = f"{m[1]} {m[2]}" + (f"-{m[3]}" if m[3] else "") + f", {year}"
            label += " (with a Summary of Economic Projections)" if m[4] else ""
            try:
                found.append((date(year, index, end), label))
            except ValueError:
                continue
    # A lone day beside a two-day meeting of the same month is a note's date, not a meeting
    # ("January 25" beside "January 26-27, 2027" on the live page, 2026-11-26).
    ranged = {(d.year, d.month) for d, label in found if "-" in label.split(",")[0]}
    return sorted(
        {
            (d, label)
            for d, label in found
            if "-" in label.split(",")[0] or (d.year, d.month) not in ranged
        }
    )


def fomc(_record: Record, body: bytes) -> Summary:
    meetings = _meetings(_text(body))
    if not meetings:
        raise ValueError("No FOMC meetings")
    today = datetime.now(UTC).date()
    coming = [label for day, label in meetings if day >= today]
    held = [label for day, label in meetings if day < today]
    fields = [
        f"FOMC meeting calendar · read {today}"
        + (f" · next meeting: {coming[0]}" if coming else " · no later meeting listed")
    ]
    if held:
        fields.append(f"Last meeting held: {held[-1]}")
    if len(coming) > 1:
        fields.append("Later meetings: " + "; ".join(coming[1:9]))
    return Summary("FOMC meeting calendar", tuple(fields), ("meeting dates",))


MATCHERS: dict[str, Callable[[str, str, dict[str, str], str], Record | None]] = {
    "site.api.espn.com": scoreboard_record,
    "www.freddiemac.com": freddie_record,
    "www.federalreserve.gov": fed_record,
}
PARSERS: dict[str, Callable[[Record, bytes], Summary]] = {
    "scoreboard": scoreboard,
    "pmms": pmms,
    "fomc": fomc,
}

# A record read with one companion request (official._PAIRED): the range with the calendar.
PAIRED: dict[str, Callable[[Record, Any, Any], Summary]] = {"fed_range": fed_range_paired}
FOMC_CALENDAR = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
