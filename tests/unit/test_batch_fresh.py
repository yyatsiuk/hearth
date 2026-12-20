"""`batch_scrape(fresh=true)` reads every page live, as `scrape(fresh=true)` does one.

Without it a batch could only serve a cached copy of a page a caller asked to read again
(2026-12-19: a rerun of a fixed reader could not tell the new reading from the stored one).
"""

import contextlib
from typing import Any

import pytest

from hearth.daemon import tool_handlers
from hearth.mcp import server as mcp_server
from hearth.tools.requests import BatchRowRequest
from tests.support.reply_service import installed_replies


@pytest.mark.parametrize(("arguments", "fresh"), [({"fresh": True}, True), ({}, False)])
async def test_the_fresh_argument_reaches_every_page_read(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], fresh: bool
) -> None:
    installed_replies(monkeypatch)  # No fixture operation can perform a read.
    seen: list[BatchRowRequest] = []

    def recorded(**fields: Any) -> BatchRowRequest:
        seen.append(BatchRowRequest(**fields))
        return seen[-1]

    monkeypatch.setattr(tool_handlers, "BatchRowRequest", recorded)
    urls = ["https://example-forum.com/a", "https://example-forum.com/b"]
    # The fixture has no reader, so the call fails after the request is built; the request
    # is the subject.
    with contextlib.suppress(Exception):
        await mcp_server.server.call_tool("batch_scrape", {"urls": urls, **arguments})
    assert [request.options.fresh for request in seen] == [fresh]
