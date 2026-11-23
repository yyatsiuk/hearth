"""Installed library tool handlers."""

import asyncio
from pathlib import Path
from typing import Annotated

from pydantic import Field

from hearth.config import paths
from hearth.daemon.reply_protocol import Reply
from hearth.daemon.tool_registry import cli_tool, tool
from hearth.daemon.tool_support import current
from hearth.library import LibraryIndex, maintain, render_hits, render_mirrors
from hearth.library.layout import remove as remove_mirror
from hearth.library.requests import add_request
from hearth.library.sync import plan as plan_sync
from hearth.library.sync import record as record_sync
from hearth.library.sync import render_plan
from hearth.models import CrawlResult
from hearth.output import CRAWL_INLINE, render_crawl


def _project_folder(project: str | None, cwd: Path) -> Path:
    folder = Path(project).expanduser() if project else cwd
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"project is not a folder: {folder}. Pass an absolute path.")
    return folder


async def _crawl(url: str, limit: int, depth: int, cwd: str) -> CrawlResult:
    call = current.get()
    request = await asyncio.to_thread(
        add_request, url, limit, depth, cwd=cwd, source=call.body.source
    )
    return await call.reads.crawl(request, call.request)


def _mirrors() -> str:
    settings = current.get().reads.service.gate.settings.library
    library = paths().library
    return render_mirrors(maintain(library, settings), library, settings.max_bytes)


async def mirror(url: str, limit: int | None, depth: int | None) -> Reply:
    call = current.get()
    settings = call.reads.service.gate.settings.library
    result = await _crawl(
        url,
        limit or settings.default_limit,
        settings.default_depth if depth is None else depth,
        call.body.cwd,
    )
    text = await asyncio.to_thread(
        lambda: render_crawl(result, inline=CRAWL_INLINE) + "\n\n" + _mirrors()
    )
    return Reply(text=text, failed=bool(result.failure))


async def sync_library(folder: Path, limit: int, depth: int, *, dry_run: bool) -> Reply:
    call = current.get()
    settings = call.reads.service.gate.settings
    plans = await plan_sync(folder, settings)
    lines = [await asyncio.to_thread(render_plan, plans, folder)]
    if dry_run:
        return Reply(text=lines[0])
    chosen = []
    cli = call.body.source == "cli"
    library = paths().library
    for item in plans:
        for url, pinned in item.roots:
            result = await _crawl(url, limit, depth, str(folder))
            first_read = bool(result.pages and result.pages[0].status == "ok")
            if first_read or (not cli and not result.done):
                chosen.append((item.dependency, url, pinned))
                lines.append(
                    f"Mirrored {item.dependency.name}: {len(result.pages)} pages, {url}"
                    if cli
                    else f"Mirrored {item.dependency.name} from {url}"
                )
                break
            await asyncio.to_thread(remove_mirror, library, url)
    await asyncio.to_thread(record_sync, library, folder, chosen)
    lines.append(await asyncio.to_thread(_mirrors))
    return Reply(text="\n".join(lines))


@tool(
    description=(
        "Mirror a documentation subtree as local Markdown files (the URL's folder and below), "
        "so later questions are answered from library_search instead of the web. Refreshing "
        "writes a new generation; the old one stays until the new crawl completes."
    ),
)
async def library_add(
    url: str,
    limit: Annotated[int, Field(ge=1, le=500)] = 200,
    max_depth: Annotated[int, Field(ge=0, le=10)] = 3,
) -> Reply:
    return await mirror(url, limit, max_depth)


@tool(
    description=(
        "Search mirrored documentation. Returns ranked sections as file paths with line "
        "ranges and the source URL; read only those lines (or scrape the URL with section)."
    ),
)
async def library_search(
    query: str, site: str | None = None, limit: Annotated[int, Field(ge=1, le=50)] = 10
) -> Reply:
    def run() -> str:
        settings = current.get().reads.service.gate.settings
        library = paths().library
        live = maintain(library, settings.library)
        hits = LibraryIndex(library).search(query, [m.directory for m in live], site, limit)
        return render_hits(query, hits, library)

    return await current.get().finish(run)


@tool(
    description=(
        "Mirror documentation for a project's direct dependencies at their locked versions "
        "(uv.lock, requirements*.txt, package-lock.json, Cargo.lock, go.mod). Pass project, "
        "the absolute path of the folder holding the lockfile: the default is this server's "
        "working directory, which is often not the repository you are in. dry_run lists the "
        "docs it would mirror. Long syncs continue in the background."
    ),
)
async def library_sync(
    dry_run: bool = False,
    pages_each: Annotated[int, Field(ge=1, le=200)] = 60,
    project: str | None = None,
) -> Reply:
    caller = current.get()
    folder = await asyncio.to_thread(_project_folder, project, Path(caller.body.cwd))
    return await sync_library(folder, pages_each, 2, dry_run=dry_run)


@tool(
    description="List mirrored documentation: sites, root URLs, pages and size.",
)
async def library_list() -> Reply:
    return await current.get().finish(_mirrors)


@cli_tool
async def cli_library_add(url: str, limit: int | None = None, depth: int | None = None) -> Reply:
    return await mirror(url, limit, depth)


@cli_tool
async def cli_library_sync(project: str, limit: int, depth: int, dry_run: bool) -> Reply:
    folder = Path(current.get().body.cwd) / project
    return await sync_library(folder, limit, depth, dry_run=dry_run)


@cli_tool
async def cli_library_refresh(name: str | None = None) -> Reply:
    call = current.get()
    settings = call.reads.service.gate.settings.library
    live = await asyncio.to_thread(maintain, paths().library, settings)
    chosen = [
        m
        for m in live
        if name is None or name.rstrip("/") in {m.host, f"{m.host}/{m.name}", m.root.rstrip("/")}
    ]
    if not chosen:
        raise ValueError(f"No mirror matches {name!r}; see `hearth library list`.")
    lines = []
    for mirror in chosen:
        result = await _crawl(
            mirror.root, mirror.limit or settings.default_limit, mirror.max_depth, call.body.cwd
        )
        lines.append(f"{mirror.host}/{mirror.name}: {len(result.pages)} pages")
    lines.append(await asyncio.to_thread(_mirrors))
    return Reply(text="\n".join(lines))
