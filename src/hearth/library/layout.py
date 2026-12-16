"""Where mirrored docs live, what each mirror is, and the size budget that bounds them.

library/
  AGENTS.md                     how to search this library (regenerated on every change)
  index.db                      full-text index of every section, rebuilt incrementally
  docs/<host>/<root-path>/      one mirror: a crawl of one docs subtree
    mirror.json                 root URL, crawl limits, when it was added and refreshed
    index.json, index.md        the crawl's page list
    NNN-<page>.md               one page: front matter (url, title, fetched_at), Markdown
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from hearth.config.private_files import private_directory, write_private_text
from hearth.system.files import remove_tree, replace
from hearth.text.file_names import file_name, fit
from hearth.text.urls import with_https

GUIDE = "AGENTS.md"
META = "mirror.json"
# A page file is `NNN-`, up to 80 characters and `.md`, below its generation folder, which
# gets `.deleted` added while Windows removes it.
_PAGE_ROOM = 98


@dataclass(frozen=True, slots=True)
class Mirror:
    directory: Path
    root: str
    host: str
    name: str
    complete: bool
    pages: int
    size: int
    added_at: float
    refreshed_at: float
    limit: int
    max_depth: int


def mirror_name(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    host = (parts.hostname or "unknown").lower()
    path = (
        str(PurePosixPath(parts.path.strip("/")).with_suffix("")) if parts.path.strip("/") else ""
    )
    slug = re.sub(r"[^A-Za-z0-9._]+", "-", path).strip("-.")[:100]
    return host, slug or "root"


def generation_dir(library: Path, url: str) -> Path:
    host, name = mirror_name(url)
    stamp = f"--{time.strftime('%Y%m%d-%H%M%S')}"
    folder = library / "docs" / file_name(host)
    return folder / file_name(fit(name, folder, len(stamp) + _PAGE_ROOM) + stamp)


_FOLDER_PAGES = frozenset({"", "index", "readme", "overview", "introduction", "intro", "contents"})


def include_for(url: str) -> tuple[str, ...]:
    """The docs subtree a URL names: a folder and below, or a page and its siblings by name.

    `/3/library/asyncio.html` mirrors `/3/library/asyncio*` (asyncio-task, asyncio-stream...)
    rather than the whole standard library; a folder URL or an index page mirrors the folder.
    A site root mirrors the whole site, said explicitly (`/*`) rather than left to the
    crawl's default, which is the start URL's folder.
    """
    path = urlsplit(url).path or "/"
    if path.endswith("/"):
        return (path + "*",)
    page = PurePosixPath(path)
    folder = str(page.parent).rstrip("/") + "/"
    stem = page.stem.lower()
    if stem in _FOLDER_PAGES:
        return (folder + "*",)
    return (f"{folder}{page.stem}*",)


def write_meta(directory: Path, url: str, limit: int, max_depth: int) -> None:
    private_directory(directory)
    meta = directory / META
    previous = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
    now = time.time()
    record = {
        "root": url,
        "limit": limit,
        "max_depth": max_depth,
        "added_at": previous.get("added_at", now),
        "refreshed_at": now,
    }
    temporary = meta.with_suffix(".tmp")
    write_private_text(temporary, json.dumps(record, indent=2))
    replace(temporary, meta)


def mirrors(library: Path) -> list[Mirror]:
    found = []
    for meta in sorted((library / "docs").glob(f"*/*/{META}")):
        try:
            record = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        directory = meta.parent
        files = [path for path in directory.iterdir() if path.is_file()]
        pages = sum(1 for path in files if path.suffix == ".md" and path.name != "index.md")
        try:
            complete = bool(
                json.loads((directory / "index.json").read_text(encoding="utf-8")).get("done")
            )
        except (OSError, ValueError):
            complete = False
        found.append(
            Mirror(
                directory=directory,
                root=str(record.get("root", "")),
                host=directory.parent.name,
                name=directory.name.rsplit("--", 1)[0],
                complete=complete,
                pages=pages,
                size=sum(path.stat().st_size for path in files),
                added_at=float(record.get("added_at", 0)),
                refreshed_at=float(record.get("refreshed_at", 0)),
                limit=int(record.get("limit", 0)),
                max_depth=int(record.get("max_depth", 0)),
            )
        )
    return found


def current(library: Path) -> list[Mirror]:
    """One live generation per mirror: the newest complete one, else the newest at all."""
    chosen: dict[str, Mirror] = {}
    # A mirror is its root URL; generations sort oldest first by their timestamp suffix.
    for mirror in sorted(mirrors(library), key=lambda m: m.directory.name.rsplit("--", 1)[-1]):
        key = mirror.root
        best = chosen.get(key)
        if best is None or mirror.complete or not best.complete:
            chosen[key] = mirror
    return list(chosen.values())


def prune(library: Path) -> list[Mirror]:
    """Delete generations older than each mirror's newest complete generation."""
    live = {m.root: m for m in current(library) if m.complete}
    pruned = []
    for mirror in mirrors(library):
        newest = live.get(mirror.root)
        stamp = mirror.directory.name.rsplit("--", 1)[-1]
        superseded = newest and stamp < newest.directory.name.rsplit("--", 1)[-1]
        if superseded and _expire(library, mirror):
            pruned.append(mirror)
    return pruned


def _delete(library: Path, mirror: Mirror) -> None:
    target = mirror.directory.resolve()
    # Never delete outside library/docs/<host>/<generation>.
    if target.parent.parent == (library / "docs").resolve():
        if sys.platform == "win32":
            # This fails as a whole while any page is open, so no mirror is half deleted.
            replace(target, target := target.with_name(target.name + ".deleted"))
        remove_tree(target)


def _expire(library: Path, mirror: Mirror) -> bool:
    """Delete a mirror; on Windows one with an open page stays until a later command."""
    try:
        _delete(library, mirror)
    except PermissionError:
        if sys.platform != "win32":
            raise
        return False
    return True


def enforce_budget(
    library: Path, max_bytes: int, last_used: Mapping[Path, float], keep: Path | None = None
) -> list[Mirror]:
    """Evict whole mirrors, least recently used first, until the library fits its budget."""
    present = current(library)
    total = sum(mirror.size for mirror in mirrors(library))
    evicted = []
    for mirror in sorted(present, key=lambda m: last_used.get(m.directory, m.refreshed_at)):
        if total <= max_bytes:
            break
        if (
            keep is not None
            and keep.parent == mirror.directory.parent
            and (keep.name.rsplit("--", 1)[0] == mirror.name)
        ):
            continue
        for generation in mirrors(library):
            if (generation.host, generation.name) == (mirror.host, mirror.name) and _expire(
                library, generation
            ):
                total -= generation.size
        evicted.append(mirror)
    return evicted


def select_mirrors(available: list[Mirror], name: str | None) -> list[Mirror]:
    if name is None:
        return available
    key = name.rstrip("/")
    matches = [m for m in available if key in {m.host, f"{m.host}/{m.name}", m.root.rstrip("/")}]
    # An existing host/name selector keeps precedence over an inferred URL.
    url = with_https(key)
    return matches or [m for m in available if url == m.root.rstrip("/")]


def remove(library: Path, name: str) -> list[Mirror]:
    """Delete mirrors by host, by host/mirror name, or by the root URL they were added with."""
    chosen = select_mirrors(mirrors(library), name)
    for mirror in chosen:
        _delete(library, mirror)
    return chosen


def _age(seconds: float) -> str:
    days = int((time.time() - seconds) // 86400)
    return "today" if days < 1 else f"{days} d ago"


def pinned(library: Path) -> list[dict[str, Any]]:
    projects = []
    for path in sorted((library / "pins").glob("*.json")):
        try:
            projects.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return projects


def write_guide(
    library: Path,
    present: Sequence[Mirror],
    max_bytes: int,
    projects: Sequence[Mapping[str, Any]] = (),
) -> Path:
    """The file an agent finds first: what is mirrored here and how to search it."""
    total = sum(mirror.size for mirror in present)
    lines = [
        "# Hearth docs library",
        "",
        "Documentation mirrored as Markdown files for agents. Search it before the web: it is",
        "local, fast and versioned by what was mirrored.",
        "",
        "## How to search",
        "",
        '- Ranked sections: `hearth library search "<words>"` (MCP: `library_search`) returns',
        "  file paths with line ranges; read only those lines.",
        f'- Plain text: grep this folder, e.g. `rg -n "TaskGroup" {library}/docs`.',
        "- Each page starts with front matter (`url`, `title`, `fetched_at`); headings are kept,",
        "  so `hearth outline <url>` and `scrape(url, section=...)` work on the live page too.",
        "- Add a docs subtree: `hearth library add <url>` (MCP: `library_add`).",
        "- Mirror a project's dependency docs at their locked versions: `hearth library sync`",
        "  in the project folder (MCP: `library_sync`).",
        "",
        f"## Mirrors ({len(present)}, {total / 1e6:.1f} MB of {max_bytes / 1e9:.1f} GB)",
        "",
        "| Site | Root URL | Folder | Pages | Refreshed |",
        "|---|---|---|---:|---|",
    ]
    lines += [
        f"| {m.host} | {m.root} | `docs/{m.host}/{m.directory.name}` | {m.pages} | "
        f"{_age(m.refreshed_at) if m.complete else 'crawling'} |"
        for m in sorted(present, key=lambda m: (m.host, m.name))
    ]
    folders = {m.root: f"docs/{m.host}/{m.directory.name}" for m in present}
    for project in projects:
        lines += ["", f"## Project {project.get('project')}", ""]
        lines += [
            f"- {p['name']} {p['version']} ({'pinned' if p.get('pinned') else 'latest docs'}): "
            f"`{folders.get(p['docs'], p['docs'])}`"
            for p in project.get("packages", [])
        ]
    guide = library / GUIDE
    write_private_text(guide, "\n".join(lines) + "\n")
    return guide
