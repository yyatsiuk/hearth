"""Carry a prerelease's migration instructions into the exact final that shipped them."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from urllib.parse import quote

from packaging.version import Version

from hearth.changes.models import ChangesReport, Release, Target
from hearth.changes.notes import Block, blocks, render_blocks
from hearth.changes.versions import ordered_version, split_tag, tag_version
from hearth.engine.changes.registry import Published
from hearth.engine.changes.releases import GitHubRelease

# Some changelogs announce a migration in a bullet instead of giving it a section.
# SQLAlchemy files these under component headings and labels them [change] or [deprecated].
_NOTICE = re.compile(
    r"^(?:[-*+]\s*)?(?:\*\*)?(?:breaking\b|migration\b|backward[s]?[- ]incompatible\b|"
    r"(?:removed|dropped|deprecated)\s)|\[(?:breaking|migration|deprecated)\]"
    r"|\bbreaking changes?\b|\bsupport (?:was |is |has been )?(?:removed|dropped)\b"
    r"|\b(?:drops? support|no longer supported)\b",
    re.I,
)


def _migration(block: Block) -> bool:
    text = block.text.strip()
    if re.fullmatch(
        r"(?:[-*+]\s*)?(?:(?:breaking changes?:\s*)?(?:none|n/a)"
        r"|no (?:known )?breaking changes?)[.!]?",
        text,
        re.I,
    ):
        return False
    if block.section_key:
        return True
    if re.search(r"\b(?:no|not a|without) breaking changes?\b", text, re.I):
        return False
    if text.startswith(("```", "~~~")) or block.text.startswith("    "):
        return False
    return bool(_NOTICE.search(text)) or (
        bool(re.search(r"\[change(?:d)?\]", text, re.I))
        and (block.key or bool(re.search(r"\bdropped\b|\bmigration\b", text, re.I)))
    )


def preview_start(
    versions: Sequence[Published], target: Target, since: date, listing: Sequence[GitHubRelease]
) -> date:
    """How far back to look for a registry preview when its final is inside the window."""
    finals = {
        key
        for r in versions
        if r.published.date() >= since
        and not r.prerelease
        and not r.yanked
        and (key := ordered_version(r.version))
    }
    older = []
    for r in versions:
        if r.prerelease and not r.yanked and r.published.date() < since:
            key = ordered_version(r.version)
            if key and (key[0], Version(key[1].base_version)) in finals:
                older.append((key[1], r.published.date()))
    if not older:
        return since
    read = {}
    for item in listing:
        version = tag_version(
            item.tag if split_tag(item.tag) else item.name,
            target.name,
            pypi=target.ecosystem == "pypi",
        )
        if version and (key := ordered_version(version)):
            read[key[1]] = item
    candidates: dict[Version, date] = {}
    for pre, day in older:
        final = Version(pre.base_version)
        if pre not in read and final in read:
            candidates[final] = min(day, candidates.get(final, day))
    return min(
        (
            day
            for final, day in candidates.items()
            if not any(_migration(b) for b in blocks(read[final].notes))
        ),
        default=since,
    )


def _inherit(
    stable: Release, candidates: Sequence[tuple[Version, str, GitHubRelease]], repo: str
) -> Release:
    own = blocks(stable.notes or "")
    if any(_migration(block) for block in own):
        return stable
    seen = {" ".join(block.text.split()) for block in own}
    parts = []
    # Prefer the later preview when successive previews revise the same requirement.
    for _, version, candidate in sorted(candidates, key=lambda item: item[0], reverse=True):
        source = blocks(candidate.notes)
        kept = []
        for i, block in enumerate(source):
            text = " ".join(block.text.split())
            if _migration(block) and text not in seen:
                kept.append(i)
                seen.add(text)
        if kept:
            # Give every excerpt an outer heading so trimming any subset keeps its source.
            url = f"{repo}/releases/tag/{quote(candidate.tag, safe='')}"
            parts.append(
                f"# Breaking and migration notes from pre-release {version} ([release]({url}))"
            )
            for line in render_blocks(source, kept):
                heading = re.fullmatch(r" {0,3}(#{1,6})([ \t]+.*)", line)
                parts.append(heading[1][:5] + "#" + heading[2] if heading else line)
    if not parts:
        return stable
    notes = "\n\n".join(filter(None, (stable.notes, *parts)))
    return stable.model_copy(update={"notes": notes})


def inherit(report: ChangesReport, listing: tuple[GitHubRelease, ...]) -> ChangesReport:
    if not report.repository:
        return report
    package = report.target.name if report.target.ecosystem != "github" else None
    by_final: dict[tuple[str, Version], list[tuple[Version, str, GitHubRelease]]] = defaultdict(
        list
    )
    for release in listing:
        if not release.prerelease or not release.notes:
            continue
        tag = release.tag if split_tag(release.tag) else release.name
        version = tag_version(tag, package, pypi=report.target.ecosystem == "pypi")
        key = ordered_version(tag)
        if version and key and key[1].is_prerelease:
            final = ("" if package else key[0], Version(key[1].base_version))
            by_final[final].append((key[1], version, release))

    enriched = []
    for stable in report.releases:
        key = ordered_version(stable.version)
        if not stable.prerelease and not stable.notes_error and key and key in by_final:
            enriched.append(_inherit(stable, by_final[key], report.repository))
        else:
            enriched.append(stable)
    if any(a is not b for a, b in zip(enriched, report.releases, strict=True)):
        return report.model_copy(update={"releases": tuple(enriched), "inherited_notes": True})
    return report
