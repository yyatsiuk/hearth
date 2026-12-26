"""Contracts between navigation, settling and snapshot capture on an open tab."""

import time
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error, Page, Response

from hearth.config import SettleSettings
from hearth.engine.browser import page_read
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.settle import SettleResult
from hearth.engine.extract.page_completeness import AWAITING_DATA
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.support.script_session import answering

URL = "https://example.org/article"


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> page_read.OpenPage:
    tab = Mock(spec=Page, url=URL)
    tab.context = answering(lambda _: {})
    monkeypatch.setattr(page_read, "navigate", AsyncMock(return_value=None))
    monkeypatch.setattr(page_read, "settle", AsyncMock(return_value=SettleResult(1, frozenset())))
    snapshot = PageSnapshot(URL, URL, Node("main", text="Fixture guide"))
    monkeypatch.setattr(page_read, "capture", AsyncMock(return_value=snapshot))
    return page_read.OpenPage(
        tab, BrowserFetch(tab, SchemeGate(), URL), URL, ScrapeOptions(), time.monotonic() + 20
    )


async def read(opened: page_read.OpenPage) -> None:
    await page_read.read_page(
        opened,
        settle_settings=SettleSettings(),
        before_snapshot=AsyncMock(),
        public=True,
        observed=None,
    )


async def test_other_capture_errors_propagate_once(opened, monkeypatch):
    failure = Error("Target page has been closed")
    capture = AsyncMock(side_effect=failure)
    monkeypatch.setattr(page_read, "capture", capture)
    with pytest.raises(Error) as caught:
        await read(opened)
    assert caught.value is failure
    assert capture.await_count == 1


async def test_capture_receives_navigation_response(opened, monkeypatch):
    response = Mock(spec=Response, status=200)
    monkeypatch.setattr(page_read, "navigate", AsyncMock(return_value=response))
    capture = page_read.capture
    await read(opened)
    assert capture.await_args.args[2] is response


@pytest.mark.parametrize("awaiting", [True, False])
async def test_a_read_that_ended_awaiting_data_is_marked_incomplete(opened, monkeypatch, awaiting):
    settled = SettleResult(1, frozenset(), awaiting_data=awaiting)
    monkeypatch.setattr(page_read, "settle", AsyncMock(return_value=settled))
    result = await page_read.read_page(
        opened,
        settle_settings=SettleSettings(),
        before_snapshot=AsyncMock(),
        public=True,
        observed=None,
    )
    assert (AWAITING_DATA in result.document.diagnostics.warnings) is awaiting


async def test_settle_leaves_the_capture_reserve(opened):
    settle = page_read.settle
    await read(opened)
    assert settle.await_args.kwargs["deadline"] == opened.deadline - 2.5


async def test_items_are_clicked_after_everything_else_the_tab_is_asked_for(opened, monkeypatch):
    # From the first click on, the tab may only read: rows a page posts for would be refused.
    order: list[str] = []

    async def rows(page, snapshot, *_, **__):
        order.append("rows")
        return snapshot

    async def items(page, reader, snapshot, *_, **__):
        order.append("items")
        return snapshot, ""

    monkeypatch.setattr(page_read, "capture_table_rows", rows)
    monkeypatch.setattr(page_read, "read_closed_items", items)
    await read(opened)
    assert order == ["rows", "items"]


@pytest.mark.parametrize("more", [True, False])
async def test_items_stay_closed_where_the_table_gave_more_rows(opened, monkeypatch, more):
    # A second capture would hold only the rows on the screen again.
    items = AsyncMock(side_effect=lambda page, reader, snapshot, *_, **__: (snapshot, ""))
    grown = PageSnapshot(URL, URL, Node("main", text="Fixture guide with rows"))
    monkeypatch.setattr(
        page_read,
        "capture_table_rows",
        AsyncMock(side_effect=lambda page, snapshot, *_, **__: grown if more else snapshot),
    )
    monkeypatch.setattr(page_read, "read_closed_items", items)
    await read(opened)
    assert items.await_args.kwargs["may_click"] is not more
