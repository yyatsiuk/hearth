"""Agent-facing rendering, lossless paging and confined file output."""

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal, TextIO
from urllib.parse import urlsplit

from hearth.config import Settings, paths
from hearth.models import CrawlReport, CrawlResult, Document, MapReport
from hearth.output.batch import render_batch
from hearth.output.document import (
    _delimiters,
    _line,
    render_document,
    render_header,
    render_outline_document,
)
from hearth.output.paging import _slice
from hearth.output.saved_body import html_at_pdf_address, writes_body
from hearth.output.sections import section_document
from hearth.output.warning_text import compact_warning
from hearth.search.output import render_batch_search, render_search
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


class OutputPathError(ValueError):
    """An output destination violates confinement or cannot safely receive a file."""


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


def allowed_roots(cwd: str | Path, settings: Settings) -> tuple[Path, ...]:
    return (
        Path(cwd),
        Path(tempfile.gettempdir()),
        Path("/tmp"),  # noqa: S108 - explicitly allowed system temporary root
        paths().out_dir,
        paths().library,
        *(Path(root).expanduser() for root in settings.output.extra_roots),
    )


def resolve_output(path: str | Path, roots: Iterable[Path], *, follow_file: bool = True) -> Path:
    expanded = Path(path).expanduser()
    target = expanded.resolve() if follow_file else expanded.parent.resolve() / expanded.name
    if not any(target.is_relative_to(root.expanduser().resolve()) for root in roots):
        raise OutputPathError("Output path is outside every allowed root")
    return target


def preflight_output(
    path: str | Path,
    roots: Sequence[Path],
    *,
    directory: bool = False,
    overwrite: bool = False,
) -> Path:
    """Reject known path conflicts before fetching; writes still enforce atomic ownership."""
    target = resolve_output(path, roots, follow_file=directory)
    for parent in target.parents:
        if parent.exists() and not parent.is_dir():
            raise OutputPathError("Output parent is a file; choose a new output directory")
    if directory:
        if target.exists() and not target.is_dir():
            raise OutputPathError("Output directory is a file; choose a new output directory")
    elif target.exists() or target.is_symlink():
        if target.is_dir():
            raise OutputPathError("Output file path is a directory; choose a new output file")
        if not overwrite:
            raise OutputPathError("Output file already exists; choose a new path")
    return target


def preflight_mcp_output(
    cwd: str, value: str, roots: Sequence[Path], *, directory: bool = False, rows: bool = False
) -> Path:
    """Check both the caller's spelling and the resolved destination before fetching."""
    path = Path(cwd) / Path(value).expanduser()
    for candidate in (path, path.resolve()):
        matches = tuple(
            variant
            for root in roots
            for variant in (root.expanduser().absolute(), root.expanduser().resolve())
            if candidate.is_relative_to(variant)
        )
        if not matches:
            raise OutputPathError("Output path is outside every allowed root")
        # A project may itself live below .worktrees; only its output is inspected.
        root = max(matches, key=lambda matched: len(matched.parts))
        if any(
            part.startswith(".") and part not in (".", "..")
            for part in candidate.relative_to(root).parts
        ):
            raise OutputPathError("MCP output paths cannot contain hidden components")
        # A scrape's save may take a data file's rows as .csv (table_export.py).
        documents = {".md", ".markdown", ".txt", ".json", ".xml", ".atom", ".rss"}
        if not directory and candidate.suffix.lower() not in documents | (
            {".csv"} if rows else set()
        ):
            raise OutputPathError(
                "MCP output requires a document extension: "
                ".md, .markdown, .txt, .json, .xml, .atom, .rss" + (", .csv" if rows else "")
            )
    return preflight_output(path, roots, directory=directory)


def write_confined(
    path: str | Path,
    content: str,
    roots: Sequence[Path],
    *,
    overwrite: bool = False,
    follow_file: bool = True,
) -> str:
    """Pin directory descriptors and refuse symlinks during creation, including races."""
    return _confined(path, lambda stream: stream.write(content), roots, overwrite, follow_file)


def copy_confined(
    path: str | Path, source: Path, roots: Sequence[Path], *, overwrite: bool = False
) -> str:
    """Copy a text file into an allowed root, as `write_confined` writes text.

    A save of a data file's rows can be far larger than a reply; it is streamed.
    """

    def copy(stream: TextIO) -> None:
        with source.open(encoding="utf-8", newline="") as rows:
            shutil.copyfileobj(rows, stream)

    return _confined(path, copy, roots, overwrite, follow_file=False)


def _confined(
    path: str | Path,
    write: Callable[[TextIO], object],
    roots: Sequence[Path],
    overwrite: bool,
    follow_file: bool,
) -> str:
    target = resolve_output(path, roots, follow_file=follow_file)
    root = next(
        root.expanduser().resolve()
        for root in roots
        if target.is_relative_to(root.expanduser().resolve())
    )
    root.mkdir(parents=True, exist_ok=True)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary: str | None = None
    try:
        for part in target.relative_to(root).parts[:-1]:
            # Opening with NOFOLLOW below validates existing directories.
            with suppress(FileExistsError):
                os.mkdir(part, dir_fd=directory)
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        name = ".hearth-" + secrets.token_hex(12) if overwrite else target.name
        descriptor = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        if overwrite:
            temporary = name
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            write(stream)
        if temporary:
            os.replace(temporary, target.name, src_dir_fd=directory, dst_dir_fd=directory)
            temporary = None
    finally:
        if temporary:
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)
    return str(target)


def save_section(
    doc: Document,
    section: str | None,
    path: str | Path,
    roots: Sequence[Path],
    *,
    overwrite: bool = False,
) -> str | None:
    """Write the document, or only the named section. An unknown section writes nothing."""
    if section is None:
        return save_document(doc, path, roots, overwrite=overwrite)
    try:
        part, where = section_document(doc, section)
    except ValueError:
        return None
    return save_document(part, path, roots, overwrite=overwrite, section=where)


def save_document(
    doc: Document,
    path: str | Path,
    roots: Sequence[Path],
    *,
    overwrite: bool = False,
    section: str | None = None,
) -> str:
    if writes_body(doc, path, section):
        return write_confined(path, doc.markdown, roots, overwrite=overwrite, follow_file=False)
    note = doc.meta.get("remote_shop_note")
    # JSON values are valid YAML and cannot inject front-matter delimiters.
    front = "\n".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in (
            ("url", doc.url),
            *(
                (("final_url", doc.final_url), ("content_type", doc.content_type))
                if html_at_pdf_address(doc)
                else ()
            ),
            ("title", doc.title),
            ("fetched_at", doc.fetched_at.isoformat()),
            ("warnings", list(doc.diagnostics.warnings)),
            *((("section", section),) if section else ()),
            *((("shopping_source", note),) if note else ()),
        )
    )
    return write_confined(
        path, f"---\n{front}\n---\n\n{doc.markdown}", roots, overwrite=overwrite, follow_file=False
    )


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
