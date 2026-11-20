"""A crawl with no include keeps to the start URL's folder, as it lands after redirects."""

import asyncio
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.config import Settings
from hearth.crawl import CrawlContext, CrawlScope, crawl_site
from hearth.daemon.jobs import Jobs
from hearth.daemon.schemas import CrawlRequest
from hearth.library.requests import add_request
from hearth.models import CrawlOptions, CrawlReport, CrawlResult, Document
from hearth.sitemaps import start_scope
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_crawl import reader

SITE = "https://docs.example/"
# Long enough to count as a page's own text (crawl_walk.SAME_TEXT_MIN_WORDS).
TEXT = " ".join(f"word{index}" for index in range(80))


async def crawl(
    engine: FakeEngine, url: str, tmp_path: Path, options: CrawlOptions | None = None
) -> tuple[CrawlResult, CrawlScope]:
    scopes: list[CrawlScope] = []
    io = reader({})
    try:
        result = await crawl_site(
            engine,
            url,
            tmp_path / "out",
            options,
            context=CrawlContext(reader=io, roots=(tmp_path,), scope_seen=scopes.append),
        )
    finally:
        await io.close()
    return result, scopes[-1]


def moved(asked: str, final: str, links: tuple[str, ...]) -> Document:
    return page(asked, links=links).model_copy(update={"final_url": final})


@pytest.mark.parametrize(
    ("asked", "final", "scope"),
    [
        (SITE + "docs/intro.html", SITE + "docs/intro.html", "/docs/"),
        (SITE, SITE + "en/start/", "/"),
        ("http://docs.example/", "https://www.docs.example/en/", "/"),
        (SITE + "docs/", SITE + "docs/introduction/overview/", "/docs/"),
        (SITE + "docs", SITE + "docs/", "/docs"),
        (
            "https://docs.pydantic.example/latest/",
            "https://pydantic.example/docs/validation/latest/get-started/",
            "/docs/validation/latest/",
        ),
        (SITE + "docs/", SITE + "manual/start/", "/manual/start/"),
    ],
)
def test_start_scope_is_the_asked_folder_where_the_start_landed(
    asked: str, final: str, scope: str
) -> None:
    assert start_scope(asked, final) == scope


async def test_file_like_start_keeps_to_its_folder_and_counts_what_it_skipped(
    tmp_path: Path,
) -> None:
    start, inside, deeper = SITE + "docs/intro.html", SITE + "docs/a", SITE + "docs/x/y"
    engine = FakeEngine(
        {
            start: page(start, links=(inside, deeper, SITE, SITE + "blog/", SITE + "docsy")),
            inside: page(inside, links=(SITE + "download/", SITE + "blog/")),
            deeper: page(deeper),
        }
    )
    result, scope = await crawl(engine, start, tmp_path)
    assert engine.visited == [start, inside, deeper]
    assert scope == CrawlScope("/docs/", 4)  # /, /blog/, /docsy, /download/: each once
    assert [p.url for p in result.pages] == [start, inside, deeper]


async def test_root_start_is_the_whole_site(tmp_path: Path) -> None:
    links = (SITE + "a", SITE + "b/c")
    engine = FakeEngine({SITE: page(SITE, links=links), **{u: page(u) for u in links}})
    _, scope = await crawl(engine, SITE, tmp_path)
    assert engine.visited == [SITE, *links]
    assert scope == CrawlScope("/", 0)


async def test_directory_without_slash_keeps_to_it(tmp_path: Path) -> None:
    start = SITE + "docs"
    links = (SITE + "docs/a", SITE + "docs-old/x", SITE + "docsy")
    engine = FakeEngine({start: page(start, links=links), links[0]: page(links[0])})
    _, scope = await crawl(engine, start, tmp_path)
    assert engine.visited == [start, SITE + "docs/a"]
    assert scope == CrawlScope("/docs", 2)


async def test_redirect_to_another_host_keeps_the_matching_folder_there(tmp_path: Path) -> None:
    asked = "https://docs.pydantic.example/latest/"
    final = "https://pydantic.example/docs/validation/latest/get-started/"
    base = "https://pydantic.example/"
    wanted = (base + "docs/validation/latest/concepts/models/", final + "install/")
    others = (base, base + "docs/", base + "docs/ai/")
    engine = FakeEngine(
        {asked: moved(asked, final, (*others, *wanted)), **{u: page(u) for u in wanted}}
    )
    result, scope = await crawl(engine, asked, tmp_path)
    assert engine.visited == [asked, *wanted]
    assert scope == CrawlScope("/docs/validation/latest/", 3)
    assert result.root == final


async def test_redirect_inside_the_asked_folder_keeps_the_asked_folder(tmp_path: Path) -> None:
    asked, final = SITE + "docs/", SITE + "docs/introduction/overview/"
    sibling = SITE + "docs/concepts/model/"
    engine = FakeEngine(
        {asked: moved(asked, final, (sibling, SITE + "download/")), sibling: page(sibling)}
    )
    _, scope = await crawl(engine, asked, tmp_path)
    assert engine.visited == [asked, sibling]
    assert scope == CrawlScope("/docs/", 1)


async def test_include_glob_for_everything_crawls_the_whole_site(tmp_path: Path) -> None:
    start = SITE + "docs/"
    links = (SITE + "docs/a", SITE + "blog/")
    engine = FakeEngine({start: page(start, links=links), **{u: page(u) for u in links}})
    _, scope = await crawl(engine, start, tmp_path, CrawlOptions(include=("/*",)))
    assert engine.visited == [start, *links]
    assert scope == CrawlScope("", 0)


async def test_one_text_at_two_version_paths_is_written_once(tmp_path: Path) -> None:
    start = SITE + "docs/"
    latest, pinned = SITE + "docs/latest/a/", SITE + "docs/3.16/a/"
    only_pinned = SITE + "docs/3.16/b/"

    def version(url: str, links: tuple[str, ...] = ()) -> Document:
        # The same words; the links point into each copy's own version.
        return page(url, links=links, text=f"{TEXT} [next]({url}next/) see {url}")

    engine = FakeEngine(
        {
            start: page(start, links=(latest, pinned)),
            latest: version(latest),
            pinned: version(pinned, links=(only_pinned,)),
            only_pinned: page(only_pinned),
        }
    )
    result, _ = await crawl(engine, start, tmp_path)
    files = [p.file for p in result.pages]
    assert [p.url for p in result.pages] == [start, latest, pinned]
    assert files[2] is None and files[1] == "002-docs-latest-a.md"
    assert result.pages[2].warnings == ("same text as 002-docs-latest-a.md; not written again",)
    assert only_pinned not in engine.visited  # a repeat's links lead into the same copy
    written = sorted(p.name for p in (tmp_path / "out").glob("0*.md"))
    assert written == ["001-docs.md", "002-docs-latest-a.md"]


async def test_which_repeat_is_written_does_not_depend_on_timing(tmp_path: Path) -> None:
    start = SITE + "docs/"
    first, second = SITE + "docs/latest/a/", SITE + "docs/3.16/a/"

    class SlowFirst(FakeEngine):
        async def scrape(self, url: str, options: object = None) -> Document:
            if url == first:
                await asyncio.sleep(0.05)
            return await super().scrape(url)

    engine = SlowFirst(
        {
            start: page(start, links=(first, second)),
            first: page(first, text=TEXT),
            second: page(second, text=TEXT),
        }
    )
    result, _ = await crawl(engine, start, tmp_path)
    assert [p.file for p in result.pages] == ["001-docs.md", "002-docs-latest-a.md", None]


def test_library_mirrors_name_their_scope_so_the_default_never_shrinks_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    for url, include in (
        ("https://docs.example/", ("/*",)),
        ("https://docs.example/guide/", ("/guide/*",)),
        ("https://docs.example/3/library/asyncio.html", ("/3/library/asyncio*",)),
    ):
        request = add_request(url, 10, 1, cwd=str(tmp_path), source="cli")
        assert request.options.include == include


async def test_jobs_report_the_scope_and_what_was_skipped(tmp_path: Path) -> None:
    start = SITE + "docs/"
    engine = FakeEngine({start: page(start, links=(SITE + "blog/", SITE + "about/"))})
    io = reader({})
    settings = Settings.model_validate({"output": {"extra_roots": [str(tmp_path)]}})
    jobs = Jobs(engine, io, settings)
    try:
        job = jobs.start(CrawlRequest(cwd=str(tmp_path), url=start, out_dir="out"))
        await jobs.wait(job)
        report = jobs.report(job)
    finally:
        await jobs.close()
        await io.close()
    assert (report.scope, report.outside) == ("/docs/", 2) and report.result.done


async def test_mcp_crawl_says_what_it_skipped_and_how_to_widen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = CrawlResult(job_id="a" * 32, done=True, root=SITE + "docs/", out_dir=str(tmp_path))
    report = CrawlReport(result=result, scope="/docs/", outside=5)

    class Client:
        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def crawl_report(self, request: CrawlRequest) -> CrawlReport:
            assert request.options.include == ()
            return report

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_server, "ServiceClient", Client)
    reply = await mcp_server.server.call_tool("crawl", {"url": SITE + "docs/", "out_dir": "out"})
    assert isinstance(reply, CallToolResult) and not reply.is_error
    text = "\n".join(item.text for item in reply.content if item.type == "text")
    assert "Scope: /docs/, the start URL's folder. 5 same-site links outside it" in text
    assert '"/*" is the whole site' in text
