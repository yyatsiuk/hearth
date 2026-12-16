"""Validate requested output paths against the configured roots."""

import os
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path

from hearth.config import Settings, paths
from hearth.system.files import USER_TEMP


class OutputPathError(ValueError):
    """An output destination violates confinement or cannot safely receive a file."""


def allowed_roots(cwd: str | Path, settings: Settings) -> tuple[Path, ...]:
    return (
        Path(cwd),
        Path(tempfile.gettempdir()),
        *_system_temporary(),
        paths().out_dir,
        paths().library,
        *(Path(root).expanduser() for root in settings.output.extra_roots),
    )


def _system_temporary() -> tuple[Path, ...]:
    if sys.platform != "win32":
        return (Path("/tmp"),)  # noqa: S108 - system temporary root
    before = os.environ.get(USER_TEMP)  # in the daemon, TEMP names the daemon's own folder
    return (Path(before),) if before else ()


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
