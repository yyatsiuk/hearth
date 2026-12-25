"""A used-up API limit: a page whole in its plain HTML needs neither the API nor the browser."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from hearth.config import Settings
from hearth.egress.transport import RoutedTransport
from hearth.engine import Engine
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from tests.support.engine_defaults import NullCache, SchemeGate

ISSUES = ("https://github.com/owner/project/issues/7", "https://github.com/owner/project/issues/8")
PULL = "https://github.com/owner/project/pull/9"
RESET_IN = 1800
COMMENTS = 3


def _comment(number: int, hidden: int | None) -> dict[str, Any]:
    return {"databaseId": number, "isHidden": number == hidden}


def _old_shape(
    *,
    more: bool = False,
    total: int = COMMENTS,
    hidden: int | None = None,
    again: bool = False,
) -> dict[str, Any]:
    """Comments among other events; `more`: events are left to load, `again`: one twice."""
    nodes = [{"__typename": "IssueComment", **_comment(i, hidden)} for i in range(COMMENTS)]
    edges = [{"node": node} for node in [{"__typename": "LabeledEvent"}, *nodes]]
    page = {"hasNextPage": more}
    timeline = {"totalCount": len(edges) + 8 * more, "pageInfo": page, "edges": edges}
    back = {"edges": edges[-1:] if again else []}
    return {"totalCommentsCount": total, "timelineItems": timeline, "backTimelineItems": back}


def _new_shape(
    *,
    complete: bool = True,
    next_part: str | None = None,
    total: int = COMMENTS,
    hidden: int | None = None,
) -> dict[str, Any]:
    entries = [{"comment": _comment(i, hidden)} for i in range(COMMENTS)]
    conversation = {"complete": complete, "commentContinuation": next_part, "entries": entries}
    return {"totalCommentsCount": total, "conversation": conversation}


BODY = "The service drains its queue twice when two restarts arrive close together."


def _reply(number: int) -> str:
    return (
        f'<div id="issuecomment-{number}"><h3>Reader {number}</h3><p>Reply number {number}: the '
        "worker drains its queue before the restart, so the last writes reach the disk and "
        "nothing is lost on the way.</p></div>"
    )


def _html(issue: Mapping[str, Any] | None, *, lacks: int | None = None, text: str = BODY) -> str:
    """The data beside the markup; `lacks`: a comment the markup leaves out, `text`: the
    issue's own text as the markup draws it."""
    held = {"bodyHTML": f"<p>{BODY}</p>", **issue} if issue is not None else None
    data = {"payload": {"issueViewerRoute": {"data": {"repository": {"issue": held}}}}}
    script = (
        '<script type="application/json" data-target="react-app.embeddedData">'
        f"{json.dumps(data)}</script>"
        if issue is not None
        else ""
    )
    comments = "".join(_reply(i) for i in range(COMMENTS) if i != lacks)
    body = (
        f'<div data-testid="issue-body-viewer"><div class="markdown-body"><p>{text}</p></div></div>'
    )
    return (
        "<!doctype html><html><head><title>Queue drains twice</title></head><body>"
        f"<main><h1>Queue drains twice</h1>{body}{comments}</main>{script}</body></html>"
    )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.wall = 1_800_000_000.0

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += seconds


class Site:
    """A fake API that is out of quota, the site's plain pages and a fake browser."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, page: str, api_status: int = 403) -> None:
        self.page, self.api_status = page, api_status
        self.clock = Clock()
        self.api: list[str] = []
        self.plain: list[str] = []
        self.renders: list[str] = []

        async def receive(_: RoutedTransport, request: httpx.Request) -> httpx.Response:
            assert request.url.host == "github.com", request.url
            self.plain.append(str(request.url))
            return httpx.Response(200, html=self.page)

        async def render(
            _: BrowserReader, url: str, options: ScrapeOptions, deadline: float, **__: object
        ) -> ScrapeResult:
            self.renders.append(url)
            document = Document(
                url=url,
                final_url=url,
                status="ok",
                tier="browser",
                markdown="The whole discussion as rendered. " * 20,
                fetched_at=datetime.now(UTC),
            )
            return ScrapeResult(document)

        monkeypatch.setattr(RoutedTransport, "handle_async_request", receive)
        monkeypatch.setattr(BrowserReader, "read", render)

    def answer(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.github.com", request.url
        self.api.append(str(request.url))
        headers = {
            "x-ratelimit-limit": "60",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": str(int(self.clock.wall) + RESET_IN),
        }
        if self.api_status != 403:
            headers = {}
        return httpx.Response(self.api_status, headers=headers, json={"message": "limit"})

    def engine(self) -> Engine:
        gate = SchemeGate()
        return Engine(
            Settings(http_first={"enabled": True}),
            cache=NullCache(),
            gate=gate,
            direct=DirectClient(gate, transport=httpx.MockTransport(self.answer)),
            endpoints=EndpointCooldown(clock=lambda: self.clock.now, wall=lambda: self.clock.wall),
        )


@pytest.mark.parametrize(
    "issue",
    [_old_shape(), _new_shape(), _old_shape(more=True)],
    ids=["timeline", "conversation", "events_left"],
)
async def test_used_up_limit_reads_a_whole_thread_over_plain_http(
    monkeypatch: pytest.MonkeyPatch, issue: dict[str, Any]
) -> None:
    site = Site(monkeypatch, _html(issue))
    async with site.engine() as engine:
        documents = [await engine.scrape(url) for url in ISSUES]
    assert site.renders == []
    assert len(site.api) == 1
    assert site.plain == list(ISSUES)
    for document in documents:
        assert document.status == "ok" and document.tier == "direct"
        assert all(f"Reply number {i}" in document.markdown for i in range(COMMENTS))
        assert document.meta["adapter_endpoint_failed"] == "true"
        assert "plain HTTP" in render_document(document)


@pytest.mark.parametrize(
    "issue",
    [
        _old_shape(total=COMMENTS + 8),
        _old_shape(more=True, total=COMMENTS + 1, again=True),
        _old_shape(hidden=1),
        _new_shape(complete=False, next_part="cursor"),
        _new_shape(next_part="cursor"),
        _new_shape(total=COMMENTS + 3),
        _new_shape(hidden=1),
        {"title": "an unknown layout"},
        None,
    ],
    ids=[
        "gap",
        "counted_twice",
        "hidden_in_timeline",
        "incomplete",
        "continuation",
        "count",
        "hidden_in_conversation",
        "unknown",
        "no_data",
    ],
)
async def test_thread_not_proven_whole_is_read_in_the_browser(
    monkeypatch: pytest.MonkeyPatch, issue: dict[str, Any] | None
) -> None:
    site = Site(monkeypatch, _html(issue))
    async with site.engine() as engine:
        document = await engine.scrape(ISSUES[0])
    assert site.renders == [ISSUES[0]]
    assert document.tier == "browser"


@pytest.mark.parametrize(
    "page",
    [
        _html(_old_shape(), lacks=1),
        _html(_old_shape(more=True), lacks=1),
        _html(_new_shape(), lacks=1),
        _html(_old_shape(), text="Loading"),
        _html(_new_shape(), text="Loading"),
    ],
    ids=["timeline", "events_left", "conversation", "text_timeline", "text_conversation"],
)
async def test_thread_whose_markup_lacks_a_part_is_read_in_the_browser(
    monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    site = Site(monkeypatch, page)
    async with site.engine() as engine:
        await engine.scrape(ISSUES[0])
    assert site.renders == [ISSUES[0]]


async def test_a_cut_thread_is_not_extracted_before_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extracted: list[str] = []

    def counting(raw: RawResource, *args: Any) -> Document:
        extracted.append(raw.url)
        return read_plain(raw, *args)

    monkeypatch.setattr("hearth.engine.http_first.controller.read_plain", counting)
    site = Site(monkeypatch, _html(_old_shape(total=COMMENTS + 1)))
    async with site.engine() as engine:
        await engine.scrape(ISSUES[0])
    assert site.plain == [ISSUES[0]] and site.renders == [ISSUES[0]]
    assert extracted == []


async def test_api_is_used_again_once_the_limit_resets(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch, _html(_old_shape()))
    async with site.engine() as engine:
        await engine.scrape(ISSUES[0])
        site.clock.advance(RESET_IN - 1)
        await engine.scrape(ISSUES[1])
        assert len(site.api) == 1
        site.clock.advance(1)
        await engine.scrape(ISSUES[1])
    assert len(site.api) == 2


@pytest.mark.parametrize(("url", "api_status"), [(PULL, 403), (ISSUES[0], 503)])
async def test_other_pages_and_other_failures_still_use_the_browser(
    monkeypatch: pytest.MonkeyPatch, url: str, api_status: int
) -> None:
    site = Site(monkeypatch, _html(_old_shape()), api_status)
    async with site.engine() as engine:
        await engine.scrape(url)
    assert site.renders == [url]
    assert site.plain == []
