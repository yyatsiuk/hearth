"""Agent-facing rendering, lossless paging and confined file output."""

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from hearth.config import paths
from hearth.models import CrawlReport, CrawlResult, MapReport
from hearth.output.batch import render_batch
from hearth.output.document import render_document, render_header, render_outline_document
from hearth.output.files import copy_confined, save_document, save_section, write_confined
from hearth.output.paging import _slice
from hearth.output.paths import (
    OutputPathError,
    allowed_roots,
    preflight_mcp_output,
    preflight_output,
    resolve_output,
)
from hearth.output.reply_text import _delimiters, _line
from hearth.output.warning_text import compact_warning
from hearth.search.batch_output import render_batch_search
from hearth.search.output import render_search
from hearth.tools.caller import arg, command, words

__all__ = [
    "CRAWL_INLINE",
    "MAP_GROUPS",
    "MAP_INLINE",
    "MAP_SAMPLE",
    "OutputPathError",
    "_slice",
    "allowed_roots",
    "claim_directory",
    "copy_confined",
    "preflight_mcp_output",
    "preflight_output",
    "render_batch",
    "render_batch_search",
    "render_crawl",
    "render_crawl_report",
    "render_document",
    "render_header",
    "render_map",
    "render_outline_document",
    "render_search",
    "resolve_output",
    "save_document",
    "save_map",
    "save_section",
    "write_confined",
    "write_index",
]


# A large site's full list costs thousands of tokens (855 URLs in real use); agents get its
# shape and a sample, and the full list goes to a file on request.
MAP_INLINE = 100
MAP_SAMPLE = 50
MAP_GROUPS = 25


def _map_groups(urls: Sequence[str]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for url in urls:
        # A page's folder, at most two levels deep: /guide/page-1 -> /guide/.
        folder = [part for part in urlsplit(url).path.split("/") if part][:-1][:2]
        key = "/" + "".join(f"{part}/" for part in folder)
        counts[key] = counts.get(key, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _map_heading(urls: Sequence[str], report: MapReport | None) -> list[str]:
    if report is None:
        return [f"{len(urls)} URLs"]
    head = f"{report.total:,} URLs"
    if report.scope != "/":
        head += f", {report.in_scope:,} under {_line(report.scope)} (listed first)"
    if report.total > len(urls):
        head += f"; the first {len(urls):,} are listed (raise {arg('limit')} for more)"
    lines = [head]
    if report.notes:
        lines += ["", "Discovery notes:", *(f"- {_line(note)}" for note in report.notes)]
    return lines


def save_map(urls: Sequence[str], root: str) -> str:
    """Write a map's URL list under hearth's output folder; the name is the list's hash."""
    host = re.sub(r"[^a-z0-9.-]+", "-", (urlsplit(root).hostname or "site").lower())[:60]
    content = "\n".join(urls) + "\n"
    digest = hashlib.sha256(content.encode()).hexdigest()[:12]
    target = paths().out_dir / f"map-{host}-{digest}.txt"
    return write_confined(target, content, (paths().out_dir,), overwrite=True)


def render_map(
    urls: Sequence[str], saved: str | None = None, *, report: MapReport | None = None
) -> str:
    opening, closing = _delimiters("URLs")
    heading = _map_heading(urls, report)
    if saved is None and len(urls) <= MAP_INLINE:
        return "\n".join(heading) + f"\n{opening}\n" + "\n".join(urls) + f"\n{closing}"
    groups = _map_groups(urls)
    if saved and report is not None and report.total > len(urls):
        heading[0] += f", saved to {_line(saved)}"
    elif saved:
        heading[0] += f", all saved to {_line(saved)}"
    lines = [*heading, "", f"By section ({len(groups)} sections, largest first):"]
    lines += [f"- {_line(path)}  {count}" for path, count in groups[:MAP_GROUPS]]
    if len(groups) > MAP_GROUPS:
        lines.append(f"- … {len(groups) - MAP_GROUPS} more sections")
    sample = urls[:MAP_SAMPLE]
    lines += ["", f"First {len(sample)} URLs:", opening, *sample, closing]
    if not saved:
        lines += [
            "",
            words(
                "Pass save_to to write every URL to a file, or search to keep only matching URLs.",
                "Use --search WORDS to keep only matching URLs.",
            ),
        ]
    return "\n".join(lines)


# A long index costs thousands of tokens inline (84 lines in real use); the file has it all.
CRAWL_INLINE = 30


def render_crawl_report(report: CrawlReport, *, inline: int | None = None) -> str:
    """The crawl's index, saying when links outside the folder it kept to were not followed."""
    note = None
    if report.outside and report.scope:
        links = "1 same-site link" if report.outside == 1 else f"{report.outside:,} same-site links"
        option = arg("include")
        scope = "the start URL's folder"
        if command() == "crawl_status":
            option = words("crawl with include", "hearth crawl with --include")
            scope = "folder"
        note = (
            f"Scope: {_line(report.scope)}, {scope}. {links} outside it "
            f'were not followed; {option} widens it ("/*" is the whole site).'
        )
    return render_crawl(report.result, inline=inline, note=note)


def render_crawl(
    result: CrawlResult,
    *,
    kind: Literal["crawl", "batch"] = "crawl",
    inline: int | None = None,
    note: str | None = None,
) -> str:
    """The run's index. `inline` caps the page lines; pages that failed are kept first."""
    opening, closing = _delimiters(f"{kind} index")
    status = "failed" if result.failure else "done" if result.done else "running"
    pages = result.pages
    head = (
        f"Batch: {status} · {len(pages)} pages"
        if kind == "batch"
        else f"Job: {result.job_id} · {status} · {len(pages)} visited · {result.queued} queued"
    )
    lines = [head, f"Output: {result.out_dir}", *((note,) if note else ())]
    shown = pages
    if inline is not None and len(pages) > inline:
        counts = Counter(p.status for p in pages)
        lines.append("Pages: " + ", ".join(f"{n} {name}" for name, n in counts.most_common()))
        failed = [i for i, p in enumerate(pages) if p.status != "ok"][:inline]
        fine = [i for i, p in enumerate(pages) if p.status == "ok"][: inline - len(failed)]
        shown = tuple(pages[i] for i in sorted((*failed, *fine)))
    lines.append(opening)
    lines.extend(
        f"{p.status} · {p.words} words · {_line(p.url)} · "
        f"{_line(p.title or '')} · {p.file or 'not written'}"
        + (
            " · Warnings: " + ", ".join(_line(compact_warning(w)) for w in p.warnings)
            if p.warnings
            else ""
        )
        for p in shown
    )
    lines.append(closing)
    if len(shown) < len(pages):
        index = Path(result.out_dir) / "index.md"
        lines.append(f"{len(pages) - len(shown)} more pages are listed in {_line(str(index))}.")
    if result.failure:
        lines.extend(["", render_document(result.failure)])
    return "\n".join(lines)


def claim_directory(result: CrawlResult, roots: Sequence[Path], *, overwrite: bool = False) -> None:
    """Reserve both indexes before fetching or writing any pages, including concurrent runs."""
    preflight_output(result.out_dir, roots, directory=True)
    for name, content in (
        ("index.json", result.model_dump_json(indent=2)),
        ("index.md", "Run in progress.\n"),
    ):
        try:
            write_confined(
                Path(result.out_dir) / name, content, roots, overwrite=overwrite, follow_file=False
            )
        except FileExistsError as exc:
            raise OutputPathError(
                f"Output directory already holds {name} from another run; "
                + words(
                    "cannot overwrite it; choose a new directory.",
                    "use --overwrite or a new directory.",
                )
            ) from exc


def write_index(
    result: CrawlResult, roots: Sequence[Path], *, kind: Literal["crawl", "batch"] = "crawl"
) -> None:
    write_confined(
        Path(result.out_dir) / "index.json",
        result.model_dump_json(indent=2),
        roots,
        overwrite=True,
        follow_file=False,
    )
    write_confined(
        Path(result.out_dir) / "index.md",
        render_crawl(result, kind=kind) + "\n",
        roots,
        overwrite=True,
        follow_file=False,
    )
