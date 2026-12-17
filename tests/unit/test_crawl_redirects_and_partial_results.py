import json
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.crawl.run import CrawlContext, SiteReader, _robots, crawl_site, map_site, same_site
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_crawl import ROOT, reader


@pytest.mark.parametrize(
    "url", ["http://docs.example:80/a", "https://docs.example:443/a", "http://docs.example/a"]
)
def test_same_site_ignores_default_ports_and_http_upgrade(url: str) -> None:
    assert same_site("https://docs.example/", url)
    assert not same_site("https://docs.example/", "https://docs.example:8443/a")


@pytest.mark.slow
async def test_map_and_crawl_rebase_after_initial_redirect(tmp_path: Path) -> None:
    original, final = "http://example.com/", "https://www.example.com/"
    engine = FakeEngine(
        {
            original: page(original, links=(final + "guide",)).model_copy(
                update={"final_url": final}
            ),
            final + "guide": page(final + "guide"),
        }
    )
    io = reader({})
    try:
        assert await map_site(engine, original, reader=io) == (final + "guide",)
        result = await crawl_site(
            engine, original, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
        assert result.root == final
        assert [p.url for p in result.pages] == [final, final + "guide"]
        assert [p.requested for p in result.pages] == [original, None]
    finally:
        await io.close()


async def test_robots_follows_five_cross_host_redirects_and_keeps_policy() -> None:
    seen: list[str] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if len(seen) <= 5:
            return httpx.Response(
                302, headers={"Location": f"https://robots{len(seen)}.example/rules"}
            )
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        )
    )
    io = SiteReader(gate=gate, transport=httpx.MockTransport(transport))
    try:
        policy = await _robots(io, ROOT)
        assert policy.error is None and len(seen) == 6
        assert not policy.can_fetch("hearth", ROOT + "private")
    finally:
        await io.close()


@pytest.mark.parametrize("status", [401, 403, 404, 410])
async def test_unavailable_robots_allows_crawl(status: int, tmp_path: Path) -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    io = SiteReader(gate=gate, transport=httpx.MockTransport(lambda _: httpx.Response(status)))
    engine = FakeEngine({ROOT: page(ROOT)})
    try:
        result = await crawl_site(
            engine, ROOT, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
        assert engine.visited == [ROOT] and result.pages[0].status == "ok"
    finally:
        await io.close()


@pytest.mark.slow
async def test_crawl_refuses_used_directory_before_fetch_and_can_overwrite(tmp_path: Path) -> None:
    engine = FakeEngine({ROOT: page(ROOT)})
    io = reader({})
    context = CrawlContext(reader=io, roots=(tmp_path,))
    try:
        await crawl_site(engine, ROOT, tmp_path, context=context)
        previous = (tmp_path / "index.json").read_bytes()
        engine.visited.clear()
        with pytest.raises(ValueError, match=r"index.json.*overwrite"):
            await crawl_site(engine, ROOT, tmp_path, context=context)
        assert not engine.visited and (tmp_path / "index.json").read_bytes() == previous
        result = await crawl_site(engine, ROOT, tmp_path, context=context, overwrite=True)
        assert result.done and result.pages[0].status == "ok"
    finally:
        await io.close()


async def test_crawl_keeps_progress_after_page_exception(tmp_path: Path) -> None:
    class BrokenPage(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url.endswith("bad"):
                raise RuntimeError("synthetic page failure")
            return await super().scrape(url, options)

    engine = BrokenPage(
        {ROOT: page(ROOT, links=(ROOT + "bad", ROOT + "good")), ROOT + "good": page(ROOT + "good")}
    )
    io = reader({})
    try:
        result = await crawl_site(
            engine, ROOT, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
        assert [p.status for p in result.pages] == ["ok", "error", "ok"]
        assert result.pages[1].file is None
        assert (
            json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))["pages"][1]["status"]
            == "error"
        )
    finally:
        await io.close()


async def test_crawl_continues_links_after_page_write_failure(tmp_path: Path) -> None:
    (tmp_path / "001-index.md").write_text("preserve existing page", encoding="utf-8")
    engine = FakeEngine(
        {ROOT: page(ROOT, links=(ROOT + "child",)), ROOT + "child": page(ROOT + "child")}
    )
    io = reader({})
    try:
        result = await crawl_site(
            engine, ROOT, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
        assert [p.status for p in result.pages] == ["error", "ok"]
        assert engine.visited == [ROOT, ROOT + "child"]
        assert (tmp_path / "001-index.md").read_text(encoding="utf-8") == "preserve existing page"
    finally:
        await io.close()
