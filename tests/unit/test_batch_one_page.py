"""One page of a batch never costs the others their place in the reply."""

import asyncio
from pathlib import Path

import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon import batch
from hearth.daemon.batch import batch_scrape
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA
from hearth.daemon.batch_recovery import read_rendered_batch
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions
from hearth.output import batch as batch_output
from hearth.output.batch import BATCH_CHARS, render_batch
from hearth.output.document import aggregate_document
from hearth.reading.pages import save_page
from hearth.tools.reply import Reply
from hearth.tools.requests import BatchRequest
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client

URLS = ("https://a.test/one", "https://b.test/two", "https://c.test/three")
BAD = URLS[1]
SECRET = "token=SECRET-in-exception"
SETTINGS = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))


def engine(**changes: str) -> FakeEngine:
    pages = {url: page(url, text=f"Text of page {i}.") for i, url in enumerate(URLS)}
    if changes:
        pages[BAD] = pages[BAD].model_copy(update=changes)
    return FakeEngine(pages)


class Raising(FakeEngine):
    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        if url == BAD:
            raise TypeError(SECRET)
        return await super().scrape(url, options)


def request(tmp_path: Path, urls: tuple[str, ...] = URLS, out: bool = False) -> BatchRequest:
    return BatchRequest(urls=urls, cwd=str(tmp_path), out_dir="out" if out else None)


def others_kept(docs: tuple[Document, ...]) -> None:
    assert [d.url for d in docs] == list(URLS)
    assert docs[0].ok and docs[2].ok
    assert not docs[1].ok and docs[1].error
    assert SECRET not in render_batch(docs, 8000)


def logged(caplog: pytest.LogCaptureFixture, event: str) -> None:
    (row,) = [r.msg for r in caplog.records if isinstance(r.msg, dict) and r.msg["event"] == event]
    assert row["reason"] == "TypeError" and row["at"].startswith("tests.unit.test_batch_one_page:")
    assert SECRET not in caplog.text


async def test_the_read_raises(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    fake = Raising(engine().pages)
    others_kept(await batch_scrape(fake, request(tmp_path), SETTINGS))
    logged(caplog, "page_failed")


async def test_a_step_after_the_read_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    read = batch._read_public

    async def broken(*args: object) -> Document:
        doc = await read(*args)  # type: ignore[arg-type]
        if doc.url == BAD:
            raise TypeError(SECRET)
        return doc

    monkeypatch.setattr(batch, "_read_public", broken)
    others_kept(await batch_scrape(engine(), request(tmp_path), SETTINGS))
    logged(caplog, "page_failed")


async def test_writing_its_file_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    write = save_page

    def broken(doc: Document, *args: object, **kwargs: object) -> Document:
        if doc.url == BAD:
            raise TypeError(SECRET)
        return write(doc, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(batch, "save_page", broken)
    docs = await batch_scrape(engine(), request(tmp_path, out=True), SETTINGS)
    others_kept(docs)
    assert docs[0].saved_path and docs[2].saved_path
    assert (tmp_path / "out" / "index.md").read_text(encoding="utf-8") != "Run in progress.\n"
    logged(caplog, "page_write_failed")


async def test_rendering_its_part_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    render = aggregate_document

    def broken(doc: Document, *args: object, **kwargs: object) -> str:
        if doc.url == BAD and doc.ok:
            raise TypeError(SECRET)
        return render(doc, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(batch_output, "aggregate_document", broken)
    reply = render_batch(tuple(engine().pages.values()), 8000)
    assert "Text of page 0." in reply and "Text of page 2." in reply
    assert f"URL: {BAD}" in reply and "Status: ERROR" in reply and SECRET not in reply
    logged(caplog, "page_render_failed")


@pytest.mark.parametrize("field", ["markdown", "title"])
@pytest.mark.parametrize("out", [False, True])
async def test_text_that_cannot_be_encoded(
    field: str, out: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = engine(**{field: "half a pair \ud800 here"})
    async with service_client(monkeypatch, tmp_path, fake, SETTINGS) as client:
        body = {"cwd": str(tmp_path), "urls": list(URLS), "max_chars_each": 8000}
        if out:
            body["out_dir"] = "out"
        response = await client.post(
            "/v1/reply/tools/batch_scrape",
            json={"cwd": str(tmp_path), "source": "cli", "arguments": body},
            headers={"Accept": BATCH_REPLY_MEDIA},
        )
        reply: Reply = await read_rendered_batch(response)
    assert "Text of page 0." in reply.text or out
    assert "Page not received" not in reply.text and "transfer ended" not in reply.text


async def test_a_page_that_never_ends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Stuck(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url == BAD:
                await asyncio.Event().wait()
            return await super().scrape(url, options)

    monkeypatch.setattr(batch, "BATCH_LIMIT_S", 0.3)
    others_kept(await batch_scrape(Stuck(engine().pages), request(tmp_path), SETTINGS))


@pytest.mark.parametrize("address", ["http://[bad", "not an address", "ftp://a.test/x", "http://"])
async def test_a_refused_address(address: str, tmp_path: Path) -> None:
    refuser = Engine(Settings())

    class Mixed(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url == address:
                return await refuser.scrape(url, options)
            return await super().scrape(url, options)

    urls = (URLS[0], address, URLS[2])
    try:
        docs = await batch_scrape(Mixed(engine().pages), request(tmp_path, urls, True), SETTINGS)
    finally:
        await refuser.close()
    assert docs[0].saved_path and docs[2].saved_path and not docs[1].ok


async def test_the_same_address_twice(tmp_path: Path) -> None:
    urls = (URLS[0], URLS[0])
    docs = await batch_scrape(engine(), request(tmp_path, urls, True), SETTINGS)
    assert all(d.ok for d in docs) and docs[0].saved_path != docs[1].saved_path


def test_one_huge_page() -> None:
    docs = (page(URLS[0], text="word " * 1_000_000), *tuple(engine().pages.values())[1:])
    reply = render_batch(docs, 30_000)
    assert len(reply) <= BATCH_CHARS
    assert "Text of page 1." in reply and "Text of page 2." in reply


async def test_cancelling_the_batch_cancels_every_read(tmp_path: Path) -> None:
    started: list[str] = []
    everyone = asyncio.Event()
    cancelled: list[str] = []

    class Held(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            started.append(url)
            if len(started) == len(URLS):
                everyone.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(url)
                raise
            raise AssertionError

    call = asyncio.create_task(batch_scrape(Held(), request(tmp_path), SETTINGS))
    await everyone.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.sleep(0)
    assert sorted(cancelled) == sorted(URLS)
