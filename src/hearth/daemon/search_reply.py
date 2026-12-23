"""The replies of `search` and `batch_search`.

A search without page options answers with the passages of the first pages, then every other
result (docs/DESIGN.md section 10, Passages in a search reply). Its search and reads are those
of `evidence`: one deadline, host pacing, and never the paid fallback.
"""

import asyncio
from dataclasses import replace

from hearth.daemon.tool_support import ToolCall
from hearth.models import SearchResponse
from hearth.output.render import render_batch_search, render_search
from hearth.search.health import status as search_status
from hearth.search.output import render_search_json
from hearth.tools.caller import words
from hearth.tools.reply import Reply
from hearth.tools.requests import SearchRequest

# The room the passages of all pages are chosen in, before what repeats is left out.
PASSAGE_CHARS = 10_000
PAGES = 5
# A page's size when the caller sets none; it applies to `scrape_top` pages only.
DEFAULT_PAGE_CHARS = 6000


async def listing(
    call: ToolCall, response: SearchResponse | tuple[SearchResponse, ...], max_chars_each: int
) -> Reply:
    """The numbered results, each with its own page part when one was asked for."""
    if call.body.json_output:
        text = await asyncio.to_thread(render_search_json, response)
    elif isinstance(response, SearchResponse):
        text = await asyncio.to_thread(render_search, response, max_chars_each)
    else:
        text = await asyncio.to_thread(render_batch_search, response, max_chars_each)
    failed = (
        response.failed if isinstance(response, SearchResponse) else all(r.failed for r in response)
    )
    return Reply(text=text, failed=failed, tool_error=failed and call.body.source == "mcp")


async def answer(
    call: ToolCall, request: SearchRequest, *, wait_s: float, max_chars_each: int
) -> Reply:
    """Page options ask for their own listing, and JSON for the results alone."""
    options = request.options
    if options.deep or options.scrape_top or call.body.json_output:
        return await listing(call, await call.search(request), max_chars_each)
    from hearth.answers.evidence.client import listed_answer  # noqa: PLC0415 - execution only

    response, text = await listed_answer(
        replace(call, each_item=True),
        request,
        pages=PAGES,
        wait_s=wait_s,
        max_chars=PASSAGE_CHARS,
    )
    _log(call, response)
    if not text:  # it failed or found nothing
        return await listing(call, response, max_chars_each)
    if max_chars_each != DEFAULT_PAGE_CHARS:
        need = words("max_chars_each needs scrape_top", "--max-chars-each needs --scrape")
        text += f"\n{need}; it was not used."
    return Reply(text=text)


def _log(call: ToolCall, response: SearchResponse) -> None:
    # A search that worked is not a failed one because its pages could not be read.
    state = call.request.state
    status = search_status(response)
    state.log_fields = {
        **getattr(state, "log_fields", {}),
        "tier": "search",
        "status": status,
        "empty_search": status == "empty",
        "cached": response.cached,
    }
