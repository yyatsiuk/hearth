from datetime import UTC, datetime

import pytest
from mcp.types import CallToolResult

from hearth.config import HostPolicy, Settings
from hearth.mcp import server as mcp_server
from hearth.models import Document, MapReport
from hearth.policy.gate import PolicyGate
from hearth.tools.requests import (
    BatchRequest,
    CrawlRequest,
    EvidenceReadRequest,
    MapRequest,
    ScrapeRequest,
)
from tests.support.platform import ABSOLUTE_CWD
from tests.support.reply_service import installed_replies


async def test_scrape_reads_and_displays_the_inferred_https_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def read(request: ScrapeRequest) -> Document:
        assert request.url == "https://example-forum.com/record?a=1"
        return Document(
            url=request.url,
            final_url=request.url,
            status="ok",
            fetched_at=datetime.now(UTC),
            markdown="Fixture record",
        )

    installed_replies(monkeypatch, scrape=read)
    result = await mcp_server.server.call_tool("scrape", {"url": "example-forum.com/record?a=1"})
    assert isinstance(result, CallToolResult) and not result.is_error
    assert any(
        "https://example-forum.com/record?a=1" in item.text
        for item in result.content
        if item.type == "text"
    )


async def test_wire_addresses_still_go_through_host_and_address_policy() -> None:
    bare = "example-forum.com/docs/"
    full = f"https://{bare}"
    supplied = (
        bare,
        "127.0.0.1/private",
        "other.example/path\nnext",
        "file:///tmp/file",
        "./local/path",
        "user:pass@other.example/path",
        "mailto:editor@other.example",
        "scheme.example:443/local",
    )
    mapped = MapRequest(cwd=ABSOLUTE_CWD, url=bare)
    assert mapped.url == CrawlRequest(cwd=ABSOLUTE_CWD, url=bare, out_dir="docs").url == full
    batch = BatchRequest(cwd=ABSOLUTE_CWD, urls=supplied)
    assert batch.urls == EvidenceReadRequest(cwd=ABSOLUTE_CWD, urls=supplied).urls
    assert batch.urls[:2] == (full, "https://127.0.0.1/private")
    gate = PolicyGate(Settings(policy=(HostPolicy(host="example-forum.com", deny=True),)))
    for url in batch.urls:
        assert not (await gate.allows(url)).allowed


async def test_map_reports_the_inferred_url_even_with_zero_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def map_report(request: MapRequest) -> MapReport:
        assert request.url == "https://example-forum.com/docs"
        return MapReport(urls=(), total=0, scope="/docs", in_scope=0)

    installed_replies(monkeypatch, site_map_report=map_report)
    result = await mcp_server.server.call_tool("map", {"url": "example-forum.com/docs"})
    assert isinstance(result, CallToolResult) and not result.is_error
    assert any(
        item.text.startswith("URL: https://example-forum.com/docs")
        for item in result.content
        if item.type == "text"
    )


@pytest.mark.parametrize(
    "value", ["readme.md", "main.py", "archive.zip", "example-forum.com", "v1.2/notes", "socket.io"]
)
def test_a_dotted_name_that_may_be_a_file_is_left_alone(value: str) -> None:
    from hearth.text.urls import with_https  # noqa: PLC0415

    assert with_https(value) == value


def test_an_address_with_a_path_is_read_over_https() -> None:
    from hearth.text.urls import with_https  # noqa: PLC0415

    assert with_https("example-forum.com/a?b=1") == "https://example-forum.com/a?b=1"
    assert with_https("example-forum.com/") == "https://example-forum.com/"


def test_diagnostic_host_accepts_dns_underscores_without_relaxing_url_inference() -> None:
    from hearth.text.urls import log_url_host, with_https  # noqa: PLC0415

    assert (
        log_url_host("https://_svc.my_host.example.com/private?q=lookup")
        == "_svc.my_host.example.com"
    )
    assert log_url_host("https://my_host!.example.com/private") == ""
    assert with_https("my_host.example.com/file") == "my_host.example.com/file"
