"""Docs mirrored as local Markdown files that agents can grep, read and search."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from threading import Lock

from hearth.config import LibrarySettings
from hearth.library.index import Hit, LibraryIndex, SearchHits
from hearth.library.layout import Mirror, current, enforce_budget, pinned, prune, write_guide
from hearth.output.reply_text import _delimiters
from hearth.tools.caller import words

# Library commands run side by side in one daemon; unguarded, two delete the same old copy.
_MAINTENANCE = Lock()


def maintain(library: Path, settings: LibrarySettings, keep: Path | None = None) -> list[Mirror]:
    """Prune superseded generations, apply the size budget and rewrite the guide.

    Returns the live mirrors; runs on every library command, so a crawl that finished in the
    background is picked up without a completion hook.
    """
    with _MAINTENANCE:
        prune(library)
        used = LibraryIndex(library).last_used()
        projects = pinned(library)
        # A mirror a synced project depends on counts as used when that project last synced.
        for project in projects:
            roots = {package.get("docs") for package in project.get("packages", [])}
            for mirror in current(library):
                if mirror.root in roots:
                    at = max(used.get(mirror.directory, 0.0), project["synced_at"])
                    used[mirror.directory] = at
        enforce_budget(library, settings.max_bytes, used, keep)
        live = current(library)
        write_guide(library, live, settings.max_bytes, projects)
        return live


def _flat(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def render_hits(query: str, result: SearchHits, library: Path) -> str:
    hits = result.hits
    lines: list[str] = []
    if result.absent:
        plural = len(result.absent) > 1
        missing = ", ".join(map(repr, result.absent))
        # A full sentence for both callers: a bare word list does not say what is missing.
        notice = f"No mirrored section holds {'any of ' if plural else ''}{missing}."
        if not hits:
            pronoun = "them" if plural else "it"
            return words(
                f'{notice} Omit {pronoun} or use search(query="WORDS").',
                f"{notice} Search again without {pronoun}, "
                "or search the web with hearth search WORDS.",
            )
        lines.append(notice)
    if not hits:
        return f"No mirrored section matches {query!r}. " + words(
            "Add docs with library_add, or search the web.",
            "Search the web with hearth search WORDS.",
        )
    lines += [f"{len(hits)} sections for {query!r} in {library} (read only the listed lines):", ""]
    # Headings, addresses and snippets come from mirrored third-party pages. The block's
    # token is what keeps them from forging a delimiter, so they are not rewritten inside it
    # (a changed address opens the wrong page); only their line breaks are collapsed.
    opening, closing = _delimiters("mirrored page text")
    lines.append(opening)
    for number, hit in enumerate(hits, 1):
        lines += [
            f"{number}. {_flat(hit.heading or hit.url, 200)}",
            f"   {hit.path}:{hit.first}-{hit.last}",
            f"   {hit.url}",
            f"   {_flat(hit.snippet, 300)}",
        ]
    lines.append(closing)
    return "\n".join(lines)


def render_mirrors(present: Sequence[Mirror], library: Path, max_bytes: int) -> str:
    total = sum(mirror.size for mirror in present)
    lines = [
        f"Library {library}: {len(present)} mirrors, {total / 1e6:.1f} MB "
        f"of {max_bytes / 1e9:.1f} GB. Guide for agents: {library / 'AGENTS.md'}",
    ]
    lines += [
        f"- {m.host}/{m.directory.name}: {m.pages} pages, {m.size / 1e6:.1f} MB, root {m.root}"
        for m in present
    ]
    return "\n".join(lines)


__all__ = ["Hit", "LibraryIndex", "Mirror", "maintain", "render_hits", "render_mirrors"]
