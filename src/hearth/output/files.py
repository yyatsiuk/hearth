"""Confined file output for page reads."""

import json
import os
import secrets
import shutil
import tempfile
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TextIO

from hearth.config import Settings, paths
from hearth.models import Document
from hearth.output.saved_body import html_at_pdf_address, writes_body
from hearth.output.sections import section_document


class OutputPathError(ValueError):
    """An output destination violates confinement or cannot safely receive a file."""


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
