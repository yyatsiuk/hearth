import asyncio
import time
from pathlib import Path

import httpx
import pytest

from hearth.models import SearchOptions
from hearth.search.client import SearxngClient
from hearth.tools.requests import BatchRequest, CrawlRequest, ScrapeRequest
from tests.support.platform import needs_symlinks


@pytest.mark.parametrize("request_type", [ScrapeRequest, BatchRequest, CrawlRequest])
def test_mcp_outputs_under_hidden_allowed_root(request_type: type, tmp_path: Path) -> None:
    root = tmp_path / ".worktrees" / "project"
    root.mkdir(parents=True)
    args = {"cwd": str(root), "source": "mcp"}
    if request_type is ScrapeRequest:
        args.update(url="https://example.com", save_to=str(root / "article.md"))
    elif request_type is BatchRequest:
        args.update(urls=("https://example.com",), out_dir=str(root / "articles"))
    else:
        args.update(url="https://example.com", out_dir=str(root / "articles"))
    assert request_type.model_validate(args).cwd == str(root)


@needs_symlinks
def test_mcp_hidden_components_are_checked_below_matched_root(tmp_path: Path) -> None:
    root = tmp_path / ".worktrees" / "project"
    root.mkdir(parents=True)
    for output in (root / ".private" / "article.md", root / ".article.md"):
        with pytest.raises(ValueError, match="hidden"):
            ScrapeRequest(
                cwd=str(root), source="mcp", url="https://example.com", save_to=str(output)
            )
    hidden = root / ".private"
    hidden.mkdir()
    (root / "visible").symlink_to(hidden, target_is_directory=True)
    with pytest.raises(ValueError, match="hidden"):
        ScrapeRequest(
            cwd=str(root),
            source="mcp",
            url="https://example.com",
            save_to=str(root / "visible/a.md"),
        )


@pytest.mark.slow
async def test_search_bursts_are_paced_across_shared_client() -> None:
    starts: list[float] = []

    def backend(request: httpx.Request) -> httpx.Response:
        starts.append(time.monotonic())
        return httpx.Response(200, json={"results": []})

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        await asyncio.gather(*(client.search(str(i), SearchOptions(engines="a")) for i in range(3)))
    finally:
        await client.close()
    assert len(starts) == 3
    # Two starts are available after an idle period; the third waits for the refill.
    assert starts[1] - starts[0] < 0.5
    assert starts[2] - starts[1] >= 1.95
