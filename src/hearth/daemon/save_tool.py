"""The `save` tool: a read written to a file, so that `scrape` and `batch_scrape` only read.

It runs their handlers with the arguments only the command line still passes them, so every
path rule and write is the one `-o` uses (docs/DESIGN.md section 8, Read-only marks).
"""

import json
from typing import Any

from starlette.responses import StreamingResponse

from hearth.daemon.tool_handlers import batch_scrape, scrape
from hearth.daemon.tool_support import current
from hearth.models import BrowserChoice, Mode
from hearth.tools import tool
from hearth.tools.caller import replying
from hearth.tools.registration import ADDS
from hearth.tools.reply import Reply

# A tool that stopped writing: its old path argument and the arguments `save` takes over.
_MOVED = {
    "scrape": (
        "save_to",
        (
            "url",
            "query",
            "section",
            "mode",
            "fresh",
            "fallback",
            "browser",
            "browser_http",
            "timeout_s",
            "first_page",
        ),
    ),
    "batch_scrape": ("out_dir", ("urls", "fresh", "fallback")),
}
_UNSET = (None, False)


def refused_write(name: str, arguments: dict[str, Any]) -> Reply | None:
    """A client with an older listing asked a read tool to write: name the `save` call."""
    if name not in _MOVED:
        return None
    path_argument, kept = _MOVED[name]
    if (path := arguments.get(path_argument)) is None:
        return None
    carried = {key: arguments[key] for key in kept if arguments.get(key) is not None}
    if carried.get("fresh") is False:
        del carried["fresh"]
    first = "urls" if name == "batch_scrape" else "url"
    parts = [f"{first}={json.dumps(carried.pop(first, None))}", f"path={json.dumps(path)}"]
    parts += [f"{key}={json.dumps(value)}" for key, value in carried.items()]
    lost = sorted(
        key
        for key, value in arguments.items()
        if key not in kept and key != path_argument and value not in _UNSET
    )
    note = f" save does not take {', '.join(lost)}." if lost else ""
    return Reply(
        text=f"{name} no longer writes files, so nothing was read or written. "
        f"Call save({', '.join(parts)}) instead.{note}",
        tool_error=True,
    )


@tool(
    description=(
        "Write url to new file path, or urls, whole with an index, into folder path. "
        "url only: query keeps matching CSV/XLSX rows (CSV for .csv), section one section."
    ),
    annotations=ADDS,
)
async def save(  # noqa: PLR0913, PLR0917 - tool parameters are the public interface
    path: str,
    url: str | None = None,
    urls: list[str] | None = None,
    query: str | None = None,
    section: str | None = None,
    mode: Mode | None = None,
    fresh: bool = False,
    fallback: bool | None = None,
    browser: BrowserChoice | None = None,
    browser_http: bool | None = None,
    timeout_s: float | None = None,
    first_page: int | None = None,
) -> Reply | StreamingResponse:
    if not path.strip():
        return _refused("save needs a path to write to.")
    source, tool_set = current.get().body.source, current.get().body.tool_set
    if urls is not None and url is None:
        single = {
            "query": query,
            "section": section,
            "mode": mode,
            "browser": browser,
            "browser_http": browser_http,
            "timeout_s": timeout_s,
            "first_page": first_page,
        }
        if given := [key for key, value in single.items() if value is not None]:
            return _refused(
                f"save(urls) writes whole pages and takes only fresh and fallback, not "
                f"{', '.join(given)}. Call save(url, path) for each page that needs them."
            )
        with replying(source, "batch_scrape", tool_set):
            return await batch_scrape(urls, out_dir=path, fallback=fallback, fresh=fresh)
    if url is not None and urls is None:
        # The reply, with its paging and retry hints, is the one a read of the page gives.
        with replying(source, "scrape", tool_set):
            return await scrape(
                url,
                save_to=path,
                query=query,
                section=section,
                mode=mode or "main",
                fresh=fresh,
                fallback=fallback,
                browser=browser or "auto",
                browser_http=browser_http,
                timeout_s=timeout_s,
                first_page=first_page or 1,
            )
    return _refused("save needs url (one new file) or urls (a folder), not both or neither.")


def _refused(text: str) -> Reply:
    return Reply(text=text, tool_error=True)
