"""A file the person's Chrome was answered with is read like any other, and kept nowhere."""

import asyncio
import base64
import json
import logging
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import playwright
import pytest

from hearth import worker_process
from hearth.config import HostPolicy, Settings, hearth_home
from hearth.connected_browser import files, service
from hearth.connected_browser.protocol import (
    EVENT,
    Capture,
    CaptureCandidate,
    Failure,
    Hello,
    SiteAccess,
)
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine import Engine
from hearth.engine.direct.resources import from_raw
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.raw_resource import RawResource
from hearth.reading.focus import Export, Focus, current_focus, table_export
from tests.support.slow_file import padded_pdf

ORIGIN = "https://example-forum.com"
SITE = ORIGIN + "/annual"
MARK = "PRIVATEmarker"
_ARTICLE = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text(encoding="utf-8"))
PDF = {"content-type": "application/pdf"}


def test_which_answers_leave_chrome_as_files() -> None:
    node = shutil.which("node") or Path(playwright.__file__).parent / "driver/node"
    script = Path(__file__).parents[1] / "support/connected_files.mjs"
    subprocess.run([node, script], check=True, capture_output=True, text=True, encoding="utf-8")


class Extension:
    """The extension's side of one read that is answered with a file."""

    def __init__(self, browser: ConnectedBrowser, session: str) -> None:
        self.browser, self.session = browser, session
        self.id = ""

    async def opened(self) -> dict[str, Any]:
        command = await self.browser.next_command(self.session)
        assert command["type"] == "read", command
        self.id = str(command["id"])
        return command

    async def sends(self, kind: str, **values: object) -> None:
        event = EVENT.validate_python({"type": kind, "id": self.id, **values})
        await self.browser.event(self.session, event)

    async def starts(
        self, headers: dict[str, str], status: int = 200, final_url: str = SITE, taken: bool = True
    ) -> None:
        await self.sends(
            "file_start",
            url=SITE,
            final_url=final_url,
            http_status=status,
            headers=headers,
            body_taken=taken,
        )

    async def part(self, body: bytes) -> None:
        await self.sends("file_part", data=base64.b64encode(body))

    async def answers(
        self, headers: dict[str, str], body: bytes, status: int = 200, *, sized: bool = True
    ) -> None:
        await self.starts(headers, status)
        for start in range(0, len(body), 100_000):
            await self.part(body[start : start + 100_000])
        await self.sends("file_ready", size=len(body), sized=sized)


def reading(
    options: ScrapeOptions | None = None, **read: Any
) -> tuple[Extension, "asyncio.Task[Document]"]:
    settings = Settings(policy=(HostPolicy(host="example-forum.com"),))
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    task = asyncio.create_task(browser.scrape(SITE, options or ScrapeOptions(timeout_s=20), **read))
    return Extension(browser, session), task


@pytest.fixture
def no_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail as soon as anything asks for a scratch folder or saves a file's bytes."""

    def refused(*_: object, **__: object) -> None:
        raise AssertionError("A connected file must not be written to disk")

    monkeypatch.setattr(worker_process.tempfile, "mkdtemp", refused)
    monkeypatch.setattr("hearth.engine.pdf.reader.save_bytes", refused)


@pytest.mark.parametrize(
    ("headers", "body", "kind", "words"),
    [
        (PDF, padded_pdf(3, MARK), "pdf", f"Sheet 3 lists the {MARK} lamps"),
        (
            {"content-type": "text/csv", "content-disposition": 'attachment; filename="a.csv"'},
            b"lamp,PRIVATEmarker\nharbour,42\n",
            "text",
            "harbour,42",
        ),
        ({"content-type": "application/json"}, b'{"lamp": "PRIVATEmarker"}', "json", MARK),
        ({"content-type": "text/xml"}, b"<lamp>PRIVATEmarker</lamp>", "xml", MARK),
    ],
)
async def test_a_file_is_read_and_leaves_nothing_behind(
    no_files: None,
    caplog: pytest.LogCaptureFixture,
    headers: dict[str, str],
    body: bytes,
    kind: str,
    words: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    extension, read = reading()
    assert (await extension.opened())["files"] == {"max_bytes": files.MAX_FILE_BYTES}
    await extension.answers(headers, body)
    document = await read
    assert document.ok, document
    assert document.content_type == kind and words in document.markdown
    assert document.tier == document.diagnostics.egress == "connected_browser"
    assert "connected_browser_uncached" in document.diagnostics.warnings
    assert document.saved_path is None and not document.cached
    held = [p for p in hearth_home().rglob("*") if p.is_file() and MARK.encode() in p.read_bytes()]
    assert held == []
    assert MARK not in caplog.text and "/annual" not in caplog.text
    # The next read of the same address asks Chrome again; nobody gets the old answer.
    assert extension.browser._read is None
    again = asyncio.create_task(extension.browser.scrape(SITE, ScrapeOptions(timeout_s=20)))
    while (command := await extension.browser.next_command(extension.session))["type"] != "read":
        pass
    assert command["id"] != extension.id
    # What is still on its way for the first read cannot reach the second.
    await extension.part(b"late")
    assert extension.browser._read is not None and extension.browser._read.file is None
    await extension.browser.event(
        extension.session, Failure(id=str(command["id"]), reason="cancelled")
    )
    assert not (await again).markdown


async def test_pages_and_questions_of_a_pdf(no_files: None) -> None:
    extension, read = reading(ScrapeOptions(timeout_s=20, first_page=2))
    await extension.opened()
    await extension.answers(PDF, padded_pdf(3))
    document = await read
    assert "Sheet 2 lists" in document.markdown and "Sheet 1 lists" not in document.markdown
    token = current_focus.set(Focus("what does page 3 list", 4000))
    try:
        extension, read = reading()
        await extension.opened()
        await extension.answers(PDF, padded_pdf(3))
        document = await read
    finally:
        current_focus.reset(token)
    assert "Sheet 3 lists" in document.markdown
    extension, read = reading(ScrapeOptions(screenshots=True))
    assert (await read).status == "unsupported"


async def test_an_unreadable_file_is_refused_without_a_copy(no_files: None) -> None:
    for headers, body, error in (
        (PDF, b"%PDF-1.4 broken", None),
        ({"content-type": "application/octet-stream"}, b"\x00\x01\x02", "unsupported_document"),
        ({"content-type": "application/pdf"}, b"\x89PNG\r\n\x1a\n", None),
        ({"content-type": ""}, b"<!doctype html><p>Page", "unsupported_document"),
    ):
        extension, read = reading()
        await extension.opened()
        await extension.answers(headers, body)
        document = await read
        assert not document.ok and not document.markdown and document.saved_path is None
        if error:
            assert document.error == f"Connected browser: {error}"
        assert document.block is None or "saved" not in (document.block.suggestion or "")


async def test_an_error_answer_is_that_error() -> None:
    extension, read = reading()
    await extension.opened()
    await extension.answers({"content-type": "application/json"}, b'{"detail": "No access"}', 403)
    denied = await read
    assert denied.status == "blocked" and denied.http_status == 403 and denied.error is None
    extension, read = reading()
    await extension.opened()
    await extension.starts({"content-type": "image/png"}, 500, taken=False)
    await extension.sends("file_ready", size=0, sized=True)
    broken = await read
    assert broken.http_status == 500 and broken.block
    assert "empty body" not in broken.block.evidence


async def test_a_file_over_its_limit_is_refused_with_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(files, "MAX_FILE_BYTES", 1024**2)
    extension, read = reading()
    await extension.opened()
    await extension.starts(PDF)
    await extension.part(b"x" * 1024**2)
    assert not read.done()
    await extension.part(b"x")
    document = await read
    assert document.status == "unsupported" and "larger than the 1 MB" in (document.error or "")


async def test_the_limit_follows_the_bytes_when_the_type_says_nothing() -> None:
    unnamed = {"content-type": "application/octet-stream"}
    for headers, first, status in (
        (unnamed, b"%PDF-1.4\n", "arriving"),
        ({"content-type": "text/csv"}, b"lamp,harbour\n", "unsupported"),
    ):
        extension, read = reading()
        await extension.opened()
        await extension.starts(headers)
        for part in (first, *[b"x" * 1024**2] * 5):
            await extension.part(part)
        if status == "arriving":
            assert not read.done() and extension.browser._read is not None
            await extension.sends("error", reason="cancelled")
            await read
        else:
            document = await read
            assert document.status == status and "5 MB" in (document.error or "")


async def test_a_file_that_ends_early_or_starts_twice_is_not_read() -> None:
    extension, read = reading()
    await extension.opened()
    await extension.starts(PDF)
    await extension.part(b"half")
    await extension.sends("file_ready", size=9, sized=True)
    assert (await read).error == "Connected browser: capture_failed"
    extension, read = reading()
    await extension.opened()
    await extension.part(b"no start")
    assert (await read).error == "Connected browser: capture_failed"


@pytest.mark.parametrize(
    ("kind", "body", "sized", "noted"),
    [
        ("text/csv", b"lamp,1\nharbour,42\n", False, True),
        ("text/csv", b"lamp,1\nharbour,42\n", True, False),
        ("application/json", b'{"lamp": 1}', False, False),
        ("application/json", b'{"lamp": 1}\n{"lam', False, True),
        ("application/pdf", padded_pdf(1), False, False),
    ],
)
async def test_a_file_whose_end_nobody_can_confirm_says_so(
    kind: str, body: bytes, sized: bool, noted: bool
) -> None:
    extension, read = reading()
    await extension.opened()
    await extension.answers({"content-type": kind}, body, sized=sized)
    document = await read
    assert document.ok
    assert (files.UNCONFIRMED in document.diagnostics.warnings) is noted
    assert ("may be missing" in render_document(document)) is noted


@pytest.mark.parametrize("saving", [False, True])
async def test_rows_of_a_private_table_are_not_looked_up_through_a_file(
    no_files: None, saving: bool
) -> None:
    """The automatic route hands the reading to the engine, whose row lookup writes its input."""
    extension, read = reading()
    await extension.opened()
    await extension.answers({"content-type": "text/csv"}, f"lamp,{MARK}\nharbour,42\n".encode())
    document = await read
    question = current_focus.set(Focus("harbour", 4000))
    export = table_export.set(Export("", "csv") if saving else None)
    try:
        async with Engine(Settings(), gate=PolicyGate(Settings())) as engine:
            loop = asyncio.get_running_loop()
            shown = await engine._project(ScrapeResult(document), loop.time() + 20)
    finally:
        table_export.reset(export)
        current_focus.reset(question)
    assert shown.document is document
    assert not (hearth_home() / "run" / "tables").exists()


async def test_a_site_preferred_for_its_pages_is_not_asked_for_its_files() -> None:
    settings = Settings(
        policy=(HostPolicy(host="example-forum.com"),), connected_any_site={"enabled": True}
    )
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    extension = Extension(browser, session)
    routes: tuple[tuple[service.After, bool], ...] = (("preferred", False), ("check", True))
    for after, asked in routes:
        read = asyncio.create_task(
            browser.scrape(SITE, ScrapeOptions(timeout_s=20), automatic=True, after=after)
        )
        while (command := await browser.next_command(session))["type"] != "read":
            pass
        assert ("files" in command) is asked
        extension.id = str(command["id"])
        await extension.sends("error", reason="unsupported_document")
        assert (await read).error == "Connected browser: unsupported_document"


async def test_a_file_follows_the_grants_of_a_page() -> None:
    # A final address the person did not allow.
    extension, read = reading()
    await extension.opened()
    await extension.starts(PDF, final_url="https://example.com/annual")
    assert (await read).status == "blocked"
    # Access taken away while the file arrives.
    extension, read = reading()
    await extension.opened()
    await extension.starts(PDF)
    await extension.browser.event(extension.session, Hello(version=1, connected=True))
    refused = await read
    assert refused.status == "blocked" and not refused.markdown


async def test_access_taken_away_while_the_file_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    extension, read = reading()

    def revoked(*args: Any) -> Document | None:
        extension.browser._origins = ()
        return files.document_from_file(*args)

    monkeypatch.setattr(service, "document_from_file", revoked)
    await extension.opened()
    await extension.answers({"content-type": "text/plain"}, MARK.encode())
    refused = await read
    assert refused.status == "blocked" and MARK not in refused.model_dump_json()


async def test_an_older_extension_still_refuses_a_file() -> None:
    extension, read = reading()
    await extension.opened()
    await extension.sends("error", reason="unsupported_document")
    assert (await read).error == "Connected browser: unsupported_document"


async def test_a_check_that_clears_to_a_file_is_not_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "CHECK_CLEARS_S", 0.05)
    monkeypatch.setattr(service, "CLICK_CLEARS_S", 0.05)
    extension, read = reading()
    await extension.opened()
    challenge = Capture(
        id=extension.id,
        url=SITE,
        final_url=SITE,
        http_status=403,
        headers={"cf-mitigated": "challenge"},
        snapshot=_ARTICLE,
    )
    await extension.browser.event(
        extension.session, CaptureCandidate(type="capture_candidate", capture=challenge)
    )
    await extension.starts({"content-type": "text/plain"})
    await asyncio.sleep(0.2)  # Past the time after which an unanswered check is given up.
    await extension.part(b"The report behind the check.")
    await extension.sends("file_ready", size=28, sized=True)
    assert (await read).markdown == "The report behind the check."


def test_a_private_response_can_neither_be_saved_nor_cached(tmp_path: Path) -> None:
    raw = RawResource(SITE, SITE, 200, PDF, b"%PDF-1.4", datetime.now(UTC), private=True)
    assert not raw.storable
    with pytest.raises(ValueError, match="not written"):
        raw.save(tmp_path / "input")
    document = from_raw(raw)
    assert document is not None and document.saved_path is None
    assert list(tmp_path.glob("input*")) == []
