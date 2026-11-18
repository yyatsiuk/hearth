"""Agent-facing rendering, lossless paging and confined file output."""

import json
import os
import re
import secrets
import tempfile
from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from hearth.config import Settings, paths
from hearth.models import CrawlResult, Document, EngineHealth, PageRead, SearchResponse
from hearth.sections import render_outline, section_document, sections


class OutputPathError(ValueError):
    """An output destination violates confinement or cannot safely receive a file."""


def _line(value: str) -> str:
    return " ".join(value.split())


def _fence_at(text: str, offset: int) -> str | None:
    prefix = text[:offset]
    if offset < len(text) and not prefix.endswith("\n"):
        # A partial fence delimiter is not a new language or a closing fence.
        prefix = prefix[: prefix.rfind("\n") + 1]
    active: str | None = None
    for line in prefix.splitlines():
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if match:
            marker, info = match.groups()
            if active is None:
                active = marker + info
            elif (
                marker[0] == active[0]
                and len(marker) >= len(active) - len(active.lstrip(active[0]))
                and not info.strip()
            ):
                active = None
    return active


def _slice(text: str, max_chars: int, offset: int) -> tuple[str, int]:
    if max_chars < 1 or offset < 0:
        raise ValueError("max_chars must be positive and offset must be non-negative")
    end = min(offset + max_chars, len(text))
    if end < len(text):
        # Short first paragraphs (e.g. raft.pdf) must not waste most of each page's budget.
        minimum = offset + (max_chars + 1) // 2
        paragraph = text.rfind("\n\n", offset, end)
        line_end = text.rfind("\n", offset, end)
        if paragraph >= offset and paragraph + 2 >= minimum:
            end = paragraph + 2
        elif line_end >= offset and line_end + 1 >= minimum:
            end = line_end + 1
        else:
            # Minified files still need a non-empty, lossless continuation (review 8).
            whitespace = next(
                (i for i in range(end - 1, minimum - 2, -1) if text[i].isspace()), None
            )
            if whitespace is not None:
                end = whitespace + 1
    body = text[offset:end]
    before = _fence_at(text, offset)
    if before:
        body = before + "\n" + body
    # Balance the displayed fragment, including an opening delimiter cut mid-line.
    # Continuations still derive their language only from complete original lines.
    after = _fence_at(body, len(body))
    if after:
        marker = after[: len(after) - len(after.lstrip(after[0]))]
        body += ("" if body.endswith("\n") else "\n") + marker
    return body, end


def _delimiters(label: str) -> tuple[str, str]:
    token = secrets.token_hex(16)
    return (
        f"--- {label} (untrusted; token={token}) ---",
        f"--- end of {label} (token={token}) ---",
    )


# A bare token is easy to read past; these two change how the content should be used.
_WARNING_NOTES = {
    "possible_paywall": (
        "Paywall likely: only {words:,} words were readable and the page asks for a "
        "subscription or carries paywall markup. Treat this as a teaser, not the full article."
    ),
    "thin_content": (
        "Thin content: only {words:,} words were found. The page may be empty, an error "
        "page, or need a login or interaction."
    ),
    "site_api_unavailable": (
        "The site's API did not answer (quota or outage); this is the rendered page instead."
    ),
    # A long PDF is read a window of pages at a time; the rest needs another request.
    "pdf_partial": "Partial PDF: only pages {first:,}-{last:,} of {total:,} were read{why}",
    # Recognised text misreads characters a text layer never would; say which pages it is.
    "pdf_ocr": (
        "OCR text: {ocr_pages} read had no usable text layer, so their text was recognised "
        "from the page image on this machine and may misread characters, numbers and names. "
        "Their page comments are marked (OCR)."
    ),
    # A copy read instead of the page must never pass for a live read (docs/DESIGN.md 5).
    "archived_copy": (
        "Archived copy, not the live page: the page {original_state}, so this is the "
        "Internet Archive's capture of {archived_at}. It may be out of date."
    ),
    "open_copy": (
        "Open copy: the page {original_state}, so this is an open-access copy of the same "
        "work ({identifier}{version}). Its text may differ from the publisher's version."
    ),
}
_COPY_VERSIONS = {
    "submittedVersion": ", the submitted manuscript",
    "acceptedVersion": ", the accepted manuscript",
    "publishedVersion": ", the published version",
}


def _copy_fields(meta: dict[str, str]) -> dict[str, object]:
    return {
        "original_state": _line(meta.get("original_state", "could not be read")),
        "archived_at": _line(meta.get("archived_at", "an unknown date")),
        "identifier": _line(meta.get("identifier", "unknown identifier")),
        "version": _COPY_VERSIONS.get(meta.get("copy_version", ""), ""),
    }


def _ocr_pages(meta: dict[str, str]) -> str:
    count = meta.get("pdf_ocr_pages", "")
    if not count.isdecimal():
        return "Some pages"
    return "1 page" if count == "1" else f"{int(count):,} pages"


def _note_fields(doc: Document) -> dict[str, object]:
    meta = doc.meta
    fields: dict[str, object] = {
        "words": doc.stats.words,
        "ocr_pages": _ocr_pages(meta),
        **_copy_fields(meta),
    }
    if "pdf_partial" not in doc.diagnostics.warnings or not all(
        meta.get(key, "").isdecimal() for key in ("pdf_pages", "pdf_first_page", "pdf_last_page")
    ):
        return fields | {"first": 0, "last": 0, "total": 0, "why": "."}
    first, last, total = (
        int(meta[key]) for key in ("pdf_first_page", "pdf_last_page", "pdf_pages")
    )
    if "pdf_time_limit" in doc.diagnostics.warnings:
        why = "; parsing stopped at the time limit."
    elif last < total:
        why = f"; hearth reads at most {last - first + 1:,} pages per request."
    else:
        why = f" (from first_page={first})."
    if last < total:
        why += f" Continue with first_page={last + 1}."
    return fields | {"first": first, "last": last, "total": total, "why": why}


def _head(doc: Document) -> list[str]:
    lines = [f"URL: {_line(doc.url)}"]
    if doc.title:
        lines.append(f"Title: {_line(doc.title)}")
    if doc.ok and (instead := doc.meta.get("read_instead")):
        lines.append(f"Read instead: {_line(instead)}")
    routes = tuple(
        route for route in doc.diagnostics.egress_routes if route != doc.diagnostics.egress
    )
    route = "Route: " + _line(doc.diagnostics.egress)
    if routes:
        route += "; also " + ", ".join(_line(name) for name in routes)
    lines.append(route)
    if not doc.ok:
        return [*lines, *_failure(doc)]
    fetched = doc.fetched_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    # An adapter read is the site's own API; "adapter via adapter" told the reader nothing.
    kind = "site API" if doc.content_type == "adapter" else doc.content_type
    status = (
        f"Status: ok · {kind} via {_source(doc)} · {doc.stats.words:,} words · fetched {fetched}"
    )
    if doc.cached:
        age = max(0, int((datetime.now(UTC) - doc.fetched_at).total_seconds()))
        status += (
            f" (cached, {age // 3600} h old)" if age >= 3600 else f" (cached, {age // 60} min old)"
        )
    lines.append(status + _status_routes(doc))
    if doc.diagnostics.warnings:
        lines.append("Warnings: " + ", ".join(_line(w) for w in doc.diagnostics.warnings))
        fields = _note_fields(doc)
        lines.extend(
            note.format(**fields)
            for warning, note in _WARNING_NOTES.items()
            if warning in doc.diagnostics.warnings
        )
    return lines


def render_header(doc: Document) -> str:
    """The document header alone: URL, title, route, status and warnings or the failure."""
    return "\n".join(_head(doc))


def render_outline_document(doc: Document, section: str | None = None) -> str:
    """Numbered headings with token sizes, so an agent reads only the section it needs."""
    lines = _head(doc)
    if not doc.ok:
        return "\n".join(lines)
    try:
        return "\n".join([*lines, "", render_outline(doc, sections(doc.markdown), section)])
    except ValueError as exc:
        return "\n".join([*lines, f"Section: {_line(str(exc))}"])


def render_document(
    doc: Document, max_chars: int = 30_000, offset: int = 0, section: str | None = None
) -> str:
    lines = _head(doc)
    if not doc.ok:
        return "\n".join(lines)
    saved_path = doc.saved_path
    if section is not None:
        try:
            doc, where = section_document(doc, section)
        except ValueError as exc:
            return "\n".join([*lines, f"Section: {_line(str(exc))}"])
        lines.append(_line(where))
    if saved_path:
        # save_section wrote exactly this text, so its length is the size on disk.
        size = f"{len(doc.markdown):,} characters"
        return "\n".join([*lines, f"Saved: {_line(saved_path)} ({size})"])
    body, end = _slice(doc.markdown, max_chars, offset)
    total = len(doc.markdown)
    if offset or end < total:
        showing = f"Showing characters {offset:,}-{end:,} of {total:,}."
        if end < total:
            showing += f" Continue with offset={end}."
        lines.append(showing)
    opening, closing = _delimiters("page content")
    lines.extend(["", opening, body, closing])
    if end < total:
        lines.extend(
            [
                "",
                f"TRUNCATED at {end:,} of {total:,} characters. Call scrape again "
                f"with offset={end}, or pass save_to to write the whole document to a file.",
            ]
        )
    return "\n".join(lines)


def _source(doc: Document) -> str:
    credits = doc.meta.get("credits_used", "")
    if doc.tier == "fallback" and doc.meta.get("provider") == "firecrawl" and credits.isdecimal():
        return f"firecrawl (fallback, {credits} credits)"
    return doc.tier


def _status_routes(doc: Document) -> str:
    routes = dict.fromkeys((doc.diagnostics.egress, *doc.diagnostics.egress_routes))
    names = ", ".join(_line(route) for route in routes if route != "direct")
    return " · route: " + names if names else ""


def _failure(doc: Document) -> list[str]:
    status = f"Status: {doc.status.upper()}"
    if doc.block:
        status += f" ({_line(doc.block.kind)})"
    if doc.http_status:
        status += f" · HTTP {doc.http_status}"
    steps = {
        "blocked": (
            "This site requires a human-operated browser. Do not retry with this tool; "
            "open the page in the user's own browser."
        ),
        "login_wall": "This content needs an account. Open it in the user's own browser.",
        "consent_wall": "A consent choice is required. Open it in the user's own browser.",
        "not_found": "Check the URL; the page was not found.",
        "unsupported": "Read the saved file directly, when available.",
        "error": "Check the URL and the network connection.",
    }
    evidence = doc.block.evidence if doc.block else doc.error
    result = [status + _status_routes(doc)]
    if evidence:
        result.append(f"Evidence: {_line(evidence)}")
    result.append("Next step: " + _line(doc.block.suggestion if doc.block else steps[doc.status]))
    if doc.saved_path:
        result.append(f"Saved: {_line(doc.saved_path)}")
    return result


def _health(engine: EngineHealth) -> str:
    if not engine.ok:
        return f": unresponsive ({_line(engine.reason or 'unknown')})"
    return f": ok ({_line(engine.reason)})" if engine.reason else ": ok"


def _page_read(page: PageRead) -> str:
    """What a deep search found when it read the page, so an agent can skip a dead link."""
    if page.status == "ok" and page.reason is None:
        return f"Page: read, {page.words:,} words"
    if page.status == "ok":
        return f"Page: nearly empty, {page.words:,} words"
    reason = f" ({_line(page.reason)})" if page.reason else ""
    return f"Page: unreadable, {page.status}{reason}"


def render_search(response: SearchResponse, max_chars_each: int = 6000) -> str:
    lines: list[str] = []
    if response.degraded:
        lines.append("WARNING: search is degraded; at least half the requested engines failed.")
    lines.extend(f"Warning: {_line(w)}" for w in response.warnings)
    lines.append(f"Search: {_line(response.query)}" + (" (cached)" if response.cached else ""))
    if not response.results:
        lines.append("Zero results.")
    opening, closing = _delimiters("search results")
    lines.append(opening)
    for index, result in enumerate(response.results, 1):
        lines.extend(
            [
                f"{index}. {_line(result.title)}",
                f"   {_line(result.url)}",
                f"   {_line(result.snippet)}",
            ]
        )
        details = [f"Engines: {', '.join(result.engines)}"]
        if result.published:
            details.append(f"Date: {_line(result.published)}")
        if result.page:
            details.append(_page_read(result.page))
        lines.append("   " + " · ".join(details))
        if result.document:
            lines.append(_aggregate_document(result.document, max_chars_each))
    lines.append(closing)
    health = "; ".join(_line(e.name) + _health(e) for e in response.engines)
    lines.append("Engine health: " + (health or "unknown; no engine inventory available"))
    return "\n".join(lines)


def render_batch_search(responses: Sequence[SearchResponse], max_chars_each: int = 6000) -> str:
    """Keep every query's health visible while limiting the whole batch to 60,000 chars."""
    if not responses:
        return ""
    sections: list[str] = []
    section_budget = 59_000 // len(responses)
    for response in responses:
        rendered = render_search(response, max_chars_each)
        opening_at = rendered.index("\n--- search results (untrusted;")
        body_at = rendered.index("\n", opening_at + 1)
        closing_at = rendered.rindex("\n--- end of search results (token=")
        health_at = rendered.rindex("\nEngine health: ")
        header = rendered[:opening_at]
        # Always retain an identifying query and health even for oversized backend fields.
        if len(header) > 1000:
            warnings = " ".join(_line(warning) for warning in response.warnings)[:400]
            header = (
                ("WARNING: search is degraded.\n" if response.degraded else "")
                + (f"Warning: {warnings}\n" if warnings else "")
                + f"Search: {_line(response.query)[:500]} (header truncated)"
            )
        opening = rendered[opening_at:body_at]
        closing = rendered[closing_at:health_at]
        health = rendered[health_at:]
        if len(health) > 1000:
            health = health[:980] + "… (health truncated)"
        body = rendered[body_at:closing_at]
        available = section_budget - len(header) - len(opening) - len(closing) - len(health)
        if len(body) > available:
            marker = "\nTRUNCATED: search results exceeded the batch output budget."
            body = body[: max(0, available - len(marker))] + marker
        sections.append(header + opening + body + closing + health)
    return "\n\n".join(sections)


def _aggregate_document(doc: Document, max_chars: int) -> str:
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    try:
        return render_document(doc, max_chars)
    except ValueError as exc:
        return f"URL: {_line(doc.url)}\nStatus: {doc.status}\nContent omitted: {_line(str(exc))}"


def render_batch(documents: Sequence[Document], max_chars_each: int = 8000) -> str:
    return "\n\n".join(
        f"## {index}\n" + _aggregate_document(doc, max_chars_each)
        for index, doc in enumerate(documents, 1)
    )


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


def render_map(urls: Sequence[str], saved: str | None = None) -> str:
    opening, closing = _delimiters("URLs")
    if saved is None and len(urls) <= MAP_INLINE:
        return f"{len(urls)} URLs\n{opening}\n" + "\n".join(urls) + f"\n{closing}"
    groups = _map_groups(urls)
    lines = [f"{len(urls)} URLs" + (f", all saved to {_line(saved)}" if saved else "")]
    lines += ["", f"By section ({len(groups)} sections, largest first):"]
    lines += [f"- {_line(path)}  {count}" for path, count in groups[:MAP_GROUPS]]
    if len(groups) > MAP_GROUPS:
        lines.append(f"- … {len(groups) - MAP_GROUPS} more sections")
    sample = urls[:MAP_SAMPLE]
    lines += ["", f"First {len(sample)} URLs:", opening, *sample, closing]
    if not saved:
        lines += [
            "",
            "Pass save_to to write every URL to a file, or search to keep only matching URLs.",
        ]
    return "\n".join(lines)


# A long index costs thousands of tokens inline (84 lines in real use); the file has it all.
CRAWL_INLINE = 30


def render_crawl(
    result: CrawlResult,
    *,
    kind: Literal["crawl", "batch"] = "crawl",
    inline: int | None = None,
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
    lines = [head, f"Output: {result.out_dir}"]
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
        + (" · Warnings: " + ", ".join(_line(w) for w in p.warnings) if p.warnings else "")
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
            raise OutputPathError(
                "Output file already exists; choose a new path or use CLI --overwrite. "
                "MCP cannot overwrite existing files"
            )
    return target


def write_confined(
    path: str | Path,
    content: str,
    roots: Sequence[Path],
    *,
    overwrite: bool = False,
    follow_file: bool = True,
) -> str:
    """Pin directory descriptors and refuse symlinks during creation, including races."""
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
        name = target.name
        if overwrite:
            temporary = ".hearth-" + secrets.token_hex(12)
            name = temporary
        descriptor = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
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
    # JSON values are valid YAML and cannot inject front-matter delimiters.
    front = "\n".join(
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in (
            ("url", doc.url),
            ("title", doc.title),
            ("fetched_at", doc.fetched_at.isoformat()),
            ("warnings", list(doc.diagnostics.warnings)),
            *((("section", section),) if section else ()),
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
                "use CLI --overwrite or a new directory. MCP cannot overwrite existing files"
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
