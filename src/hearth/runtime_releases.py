"""The latest releases of a language, runtime or platform, from the project's own release data.

docs/DESIGN.md section 10, Publisher records named by the question. "latest Go release" led
with the Microsoft build of Go, "current Node.js LTS version" with a download page holding no
number, and Rust's release page with 1.97.0 while its first entry was 1.100.0 (developer run,
2026-11-26). Each project publishes its releases as data; this module reads only those files
and states what they hold: the latest stable version, its date, the newest release of each
line (at most five), a line the question names, the file's address and the time of the read.
A field a file does not hold is left out. Pure functions; `runtime_reading.py` fetches.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import yaml

from hearth.models import Frozen

PYTHON = "https://www.python.org/api/v2/downloads/release/?is_published=true&pre_release=false"
NODE = "https://nodejs.org/dist/index.json"
GO = "https://go.dev/dl/?mode=json"
GO_HISTORY = "https://go.dev/doc/devel/release"
RUST = "https://static.rust-lang.org/dist/channel-rust-stable.toml"
POSTGRES = "https://www.postgresql.org/versions.json"
KUBERNETES = "https://dl.k8s.io/release/stable.txt"
K8S_SCHEDULE = (
    "https://raw.githubusercontent.com/kubernetes/website/main/data/releases/schedule.yaml"
)
PHP = "https://www.php.net/releases/active.php"
RUBY = "https://raw.githubusercontent.com/ruby/www.ruby-lang.org/master/_data/releases.yml"
MOST_LINES = 5


class Release(Frozen):
    version: str
    date: str = ""  # YYYY-MM-DD, or empty when the file holds none
    line: str = ""
    lts: str = ""  # Node's LTS codename, when the release is one


class Spec(Frozen):
    key: str
    label: str
    data: str
    companion: str = ""  # a second official file read with the first
    line_parts: int = 2  # how many numbers name a line: 3.13, or 22 for Node


class RuntimeRecord(Frozen):
    spec: Spec
    latest: Release
    lines: tuple[Release, ...] = ()
    lines_label: str = "Newest release of each line"
    lts: Release | None = None
    asked: str = ""  # the line the question named
    asked_release: Release | None = None
    notes: tuple[str, ...] = ()


SPECS = {
    s.key: s
    for s in (
        Spec(key="python", label="Python", data=PYTHON),
        Spec(key="node", label="Node.js", data=NODE, line_parts=1),
        Spec(key="go", label="Go", data=GO, companion=GO_HISTORY),
        Spec(key="rust", label="Rust", data=RUST),
        Spec(key="postgresql", label="PostgreSQL", data=POSTGRES, line_parts=1),
        Spec(key="kubernetes", label="Kubernetes", data=KUBERNETES, companion=K8S_SCHEDULE),
        Spec(key="php", label="PHP", data=PHP),
        Spec(key="ruby", label="Ruby", data=RUBY),
    )
}


def line_of(key: str, version: str) -> str:
    """The line a version belongs to: "3.13" of 3.13.9, "22" of Node 22.11.0."""
    return ".".join(re.findall(r"\d+", version)[: SPECS[key].line_parts])


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _newest(releases: list[Release]) -> tuple[Release, ...]:
    """The newest release of each line, newest line first."""
    newest: dict[str, Release] = {}
    for release in releases:
        if release.line not in newest or _key(release.version) > _key(newest[release.line].version):
            newest[release.line] = release
    return tuple(sorted(newest.values(), key=lambda r: _key(r.version), reverse=True))


def exact(spec: Spec, asked: str) -> bool:
    """Whether the question named a release (3.13.1) rather than a line (3.13)."""
    return len(re.findall(r"\d+", asked)) > spec.line_parts


def _named(spec: Spec, releases: list[Release], asked: str) -> Release | None:
    if exact(spec, asked):
        return next((r for r in releases if _key(r.version) == _key(asked)), None)
    return next((r for r in _newest(releases) if r.line == asked), None)


def _record(
    spec: Spec, releases: list[Release], asked: str, every: list[Release] | None = None, **more: Any
) -> RuntimeRecord:
    """`every`, when given, holds the releases of lines left out of `releases` (a line no
    longer supported) for a question that names one."""
    if not releases:
        raise ValueError(f"No stable {spec.label} release in its data")
    lines = _newest(releases)
    found = _named(spec, [*releases, *(every or [])], asked) if asked else None
    return RuntimeRecord(
        spec=spec,
        latest=more.pop("latest", None) or lines[0],
        lines=lines[:MOST_LINES],
        asked=asked,
        asked_release=found,
        **more,
    )


def _python(text: str, asked: str) -> RuntimeRecord:
    rows = json.loads(text)
    releases = []
    flagged = None
    for row in rows:
        # Python 2.7.18 and the install manager are also marked latest; only 3.x counts.
        if match := re.fullmatch(r"Python (3\.\d+\.\d+)", str(row.get("name", ""))):
            day = str(row.get("release_date") or "")[:10]
            release = Release(version=match[1], date=day, line=line_of("python", match[1]))
            releases.append(release)
            flagged = release if row.get("is_latest") else flagged
    return _record(SPECS["python"], releases, asked, latest=flagged)


def _node(text: str, asked: str) -> RuntimeRecord:
    releases = [
        Release(
            version=row["version"][1:],
            date=str(row.get("date") or ""),
            line=line_of("node", row["version"]),
            lts=row.get("lts") or "",
        )
        for row in json.loads(text)
        # The first entries are pre-releases (v27.0.0-alpha...), never the stable one.
        if re.fullmatch(r"v\d+\.\d+\.\d+", str(row.get("version", "")))
    ]
    lts = max((r for r in releases if r.lts), key=lambda r: _key(r.version), default=None)
    return _record(SPECS["node"], releases, asked, lts=lts)


def _go(text: str, history: str, asked: str) -> RuntimeRecord:
    # The download data holds no dates; the release history page states each one.
    dates = dict(re.findall(r"\b(go\d+\.\d+(?:\.\d+)?) \(released (\d{4}-\d{2}-\d{2})\)", history))
    releases = [
        Release(
            version=row["version"][2:],
            date=dates.get(row["version"], ""),
            line=line_of("go", row["version"]),
        )
        for row in json.loads(text)
        if row.get("stable") and re.fullmatch(r"go\d+\.\d+(?:\.\d+)?", str(row.get("version", "")))
    ]
    # The download data lists the supported lines only; the history has every release.
    every = [Release(version=v[2:], date=d, line=line_of("go", v)) for v, d in dates.items()]
    record = _record(SPECS["go"], releases, asked, every)
    newest = max(dates, key=_key, default="")
    if newest and _key(newest) > _key(record.latest.version):
        note = (
            f"The release history lists {newest} ({dates[newest]}), newer than the download data."
        )
        return record.model_copy(update={"notes": (note,)})
    return record


def _rust(text: str, _asked: str) -> RuntimeRecord:
    # About 900 KB of TOML: only the manifest's date and the rust package's version are read.
    day = re.search(r'^date = "(\d{4}-\d{2}-\d{2})"', text, re.M)
    version = re.search(r'^\[pkg\.rust\]\nversion = "(1\.\d+\.\d+) \(', text, re.M)
    if version is None:
        raise ValueError("No Rust version in the channel file")
    # The channel's date is the day of the release; the version's own date is its build's.
    latest = Release(version=version[1], date=day[1] if day else "", line="stable")
    return RuntimeRecord(spec=SPECS["rust"], latest=latest)


def _postgres(text: str, asked: str) -> RuntimeRecord:
    rows = json.loads(text)
    every = [
        Release(
            version=f"{row['major']}.{row['latestMinor']}",
            date=str(row.get("relDate") or ""),
            line=str(row["major"]),
        )
        for row in rows
    ]
    supported = [r for r, row in zip(every, rows, strict=True) if row.get("supported")]
    current = next((r for r, row in zip(every, rows, strict=True) if row.get("current")), None)
    return _record(SPECS["postgresql"], supported, asked, every, latest=current)


def _php(text: str, asked: str) -> RuntimeRecord:
    releases = [
        Release(version=str(branch["version"]), date=_day(str(branch.get("date", ""))), line=line)
        for branches in json.loads(text).values()
        for line, branch in branches.items()
        if re.fullmatch(r"\d+\.\d+\.\d+", str(branch.get("version", "")))
    ]
    return _record(SPECS["php"], releases, asked)


def _ruby(text: str, asked: str) -> RuntimeRecord:
    releases = [
        Release(
            version=str(row["version"]),
            date=str(row.get("date") or ""),
            line=line_of("ruby", str(row["version"])),
        )
        for row in yaml.safe_load(text) or []
        # Previews and release candidates carry a suffix (3.4.0-preview1).
        if re.fullmatch(r"\d+\.\d+\.\d+", str(row.get("version", "")))
    ]
    return _record(SPECS["ruby"], releases, asked)


def _kubernetes(text: str, schedule: str, asked: str) -> RuntimeRecord:
    stable = text.strip()
    if not re.fullmatch(r"v1\.\d+\.\d+", stable):
        raise ValueError("No Kubernetes version in stable.txt")
    version = stable[1:]
    released, planned = _schedule(schedule)
    record = _record(
        SPECS["kubernetes"],
        [Release(version=version, line=line_of("kubernetes", version))],
        asked,
    )
    # stable.txt holds no date; the schedule's dates are targets (1.37.2: target 2026-10-13,
    # GitHub release 2026-10-28; developer run D12, 2026-11-26).
    # The project maintains the three newest minor lines; three keep the block under 700.
    lines = _newest(released)[:3]
    found = next((r for r in _newest(released) if r.line == asked), None) if asked else None
    update: dict[str, Any] = {
        "lines": lines,
        "lines_label": "Schedule data, newest patch released per line (target dates)",
        "asked_release": record.asked_release or found,
        "notes": _disagreement(version, lines, planned),
    }
    return record.model_copy(update=update)


def _schedule(text: str) -> tuple[list[Release], dict[str, str]]:
    """The newest patch released of each line, and the next patches with their targets."""
    try:
        data = yaml.safe_load(text) if text else {}
    except yaml.YAMLError:
        return [], {}
    released, planned = [], {}
    for plan in data.get("schedules", []) if isinstance(data, dict) else []:
        patches = plan.get("previousPatches") or []
        if patches and patches[0].get("release"):
            first = patches[0]
            released.append(
                Release(
                    version=str(first["release"]),
                    date=str(first.get("targetDate") or ""),
                    line=str(plan["release"]),
                )
            )
        if (upcoming := plan.get("next") or {}).get("release"):
            planned[str(upcoming["release"])] = str(upcoming.get("targetDate") or "")
    return released, planned


def _disagreement(
    version: str, lines: tuple[Release, ...], planned: dict[str, str]
) -> tuple[str, ...]:
    """D of the 2026-11-26 brief: two official places that differ are both stated."""
    target = f", target date {planned[version]}" if planned.get(version) else ""
    newest = lines[0] if lines else None
    if newest is None or newest.version == version:
        return (
            (f"kubernetes.io's release schedule data lists {version}{target}.",) if target else ()
        )
    newer = "stable.txt" if _key(version) > _key(newest.version) else "the schedule data"
    nexts = f", {version} as next (target {planned[version]})" if planned.get(version) else ""
    return (
        f"Two official places differ: dl.k8s.io stable.txt says {version} (no date); "
        f"kubernetes.io's release schedule data lists {newest.version} (target date "
        f"{newest.date}) as the newest patch released{nexts}. Newer: {newer}.",
    )


def _day(value: str) -> str:
    try:
        return datetime.strptime(value, "%d %b %Y").date().isoformat()
    except ValueError:
        return ""


def parse(key: str, text: str, companion: str = "", asked: str = "") -> RuntimeRecord:
    """The record of one project from its data file (and its companion, when it has one).

    Raises ValueError when the file holds no stable release: the record is then not shown.
    """
    if key == "go":
        return _go(text, companion, asked)
    if key == "kubernetes":
        return _kubernetes(text, companion, asked)
    readers = {"python": _python, "node": _node, "rust": _rust, "postgresql": _postgres,
               "php": _php, "ruby": _ruby}  # fmt: skip
    return readers[key](text, asked)


def _dated(release: Release) -> str:
    facts = ", ".join(fact for fact in (release.lts, release.date) if fact)
    return f"{release.version} ({facts})" if facts else release.version


def render(
    record: RuntimeRecord, read_at: str, sources: tuple[str, ...] = (), lts: bool = False
) -> str:
    """The record as an evidence or `changes` block: under 700 characters."""
    label, latest = record.spec.label, record.latest
    first = f"Latest stable {label}: {latest.version}" + (
        f", released {latest.date}" if latest.date else ""
    )
    lines = [f"# {label} releases", first, *record.notes]
    if record.lts:
        newest = record.lts
        lts_line = f"Active LTS line: {newest.line} ({newest.lts}), newest release {newest.version}"
        lts_line += f", released {newest.date}" if newest.date else ""
        lines.insert(1 if lts else 2, lts_line)
    if record.asked:
        found = record.asked_release
        whole = exact(record.spec, record.asked)
        if found is None:
            asked = f"{label} {record.asked}: not in the data"
        elif whole:
            asked = f"{label} {found.version}: " + (
                f"released {found.date}" if found.date else "in the data, without a date"
            )
        else:
            asked = f"{label} {record.asked}: newest release {_dated(found)}"
        lines.insert(1, asked)
    if record.lines:
        lines.append(f"{record.lines_label}: " + " · ".join(_dated(r) for r in record.lines))
    read = " and ".join(sources or (record.spec.data,))
    lines.append(f"Data: {read} · as of {read_at}")
    return "\n\n".join(lines)
