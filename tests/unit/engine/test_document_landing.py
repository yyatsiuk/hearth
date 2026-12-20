"""A document address that ends on a front page is not the document, whatever status it came with.

The case: a publisher's old DOI address answered a Cloudflare check, and once the recovery
browser cleared it the site had redirected, on another host, to the journal's front page. That
was returned as `ok`. Synthetic pages and example.com hosts; nothing reaches the network.
"""

import asyncio
import time
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.challenge import controller
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import DirectClient
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.raw_resource import RawResource
from tests.support.public_ladder import ScriptedPublicEngine
from tests.unit.test_fallback_policy import public_dns

DOI = "10.1234/abc.2023-0456xy"
REQUESTED = f"https://journals.example.com/doi/pdf/{DOI.upper()}?download=true&cookieSet=1"
FRONT = "https://platform.example.com/journalx?download=true&cookieSet=1"
FRONT_TEXT = "Journal X publishes research on tide tables and harbour logistics. " * 40
HTML = {"Content-Type": "text/html; charset=utf-8"}


def _detect(
    *,
    final: str = FRONT,
    text: str = FRONT_TEXT,
    markers: str = "",
    requested: str = REQUESTED,
    headers: dict[str, str] | None = None,
    rendered: bool = True,
):
    return detect(
        200,
        HTML if headers is None else headers,
        final,
        "Journal X | Platform",
        text,
        markers,
        rendered=rendered,
        requested_url=requested,
    )


def test_a_doi_address_that_ends_on_a_front_page_naming_no_doi_is_not_the_document() -> None:
    verdict = _detect()
    assert verdict.status == "not_found"
    assert verdict.block is not None and verdict.block.kind == "home_redirect"
    # The reply says what happened, in words an agent can act on.
    assert DOI in verdict.block.evidence.lower()
    assert "front page" in verdict.block.evidence and FRONT in verdict.block.evidence


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"text": FRONT_TEXT + f" Cite as doi:{DOI}."}, "the page prints the DOI"),
        ({"markers": f"citation_doi {DOI.upper()}"}, "the page's metadata carries the DOI"),
        ({"markers": "https://doi.org/10.1234%2FABC.2023-0456XY"}, "an encoded DOI link"),
        (
            {"final": f"https://platform.example.com/doi/{DOI}"},
            "the final address names the document",
        ),
        (
            {"final": "https://platform.example.com/journalx/article/123/issue"},
            "a deeper page may be another article, not a front page",
        ),
        ({"requested": "https://journals.example.com/doi/pdf/viewer"}, "no DOI was asked for"),
        ({"headers": {"Content-Type": "application/pdf"}, "rendered": False}, "a file, not a page"),
    ],
)
def test_other_landings_are_left_alone(overrides: dict, why: str) -> None:
    verdict = _detect(**overrides)
    assert verdict.status == "ok", why


def test_the_same_address_is_not_a_landing() -> None:
    assert _detect(final=REQUESTED).status == "ok"


def _read(final: str, html: str) -> Document:
    raw = RawResource(REQUESTED, final, 200, HTML, html.encode(), datetime.now(UTC))
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())


def test_a_read_page_of_the_front_is_not_content() -> None:
    body = "<main><h1>Journal X</h1><p>" + FRONT_TEXT + "</p></main>"
    document = _read(
        FRONT, f"<html><head><title>Journal X</title></head><body>{body}</body></html>"
    )
    assert document.status == "not_found" and not document.markdown
    assert document.block is not None and document.block.kind == "home_redirect"


def test_the_document_page_itself_is_content() -> None:
    body = f"<main><h1>The paper</h1><p>{FRONT_TEXT}</p><p>https://doi.org/{DOI}</p></main>"
    document = _read(FRONT, f"<html><head><title>Paper</title></head><body>{body}</body></html>")
    assert document.status == "ok"


# The recovery browser: a site that sends it, once its check is cleared, to a page that is not
# the one asked for says more than the check that stopped the ordinary read did.
def _wall() -> Document:
    return Document(
        url=REQUESTED,
        final_url=FRONT,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Wait"),
    )


def _landed(kind: str = "home_redirect", status: str = "not_found") -> Document:
    return _wall().model_copy(
        update={
            "status": status,
            "block": BlockInfo(kind=kind, evidence=f"fixture {kind}", suggestion="Check the link"),
            "tier": "browser_recovery",
        }
    )


@pytest.mark.parametrize(
    ("candidate", "answers"),
    [
        (_landed("home_redirect"), True),
        (_landed("error_redirect"), True),
        # Any other refusal still leaves the ordinary read's verdict standing.
        (_landed("http_404"), False),
        (_landed("error_page", "error"), False),
    ],
    ids=["home", "error-page-redirect", "plain-404", "error"],
)
async def test_recovery_reports_a_wrong_landing_instead_of_the_check(
    monkeypatch: pytest.MonkeyPatch, candidate: Document, answers: bool
) -> None:
    async def read(*args, **kwargs):
        return controller.RecoveryRead(candidate)

    monkeypatch.setattr(controller, "read_with_artifact", read)
    settings = Settings()
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(1)
    )
    result = await recovery.recover(
        _wall(), ScrapeOptions(browser_recovery=True), time.monotonic() + 75
    )
    assert result is not None
    assert result.retained_original is (not answers)
    assert (result.document.block == candidate.block) is answers


class _Walled(ScriptedPublicEngine):
    async def read_public(self, *args, **kwargs):
        return ScrapeResult(_wall())


async def test_the_reply_tells_an_agent_the_site_sent_its_front_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def read(url, **kwargs):
        return controller.RecoveryRead(_landed())

    monkeypatch.setattr(controller, "read_with_artifact", read)

    def archive(request: httpx.Request) -> httpx.Response:
        # The archive is asked for a copy of the gone page and has none.
        assert request.url.host == "archive.org"
        return httpx.Response(200, json={"url": REQUESTED, "archived_snapshots": {}})

    settings = Settings()
    gate = PolicyGate(settings, resolver=public_dns)
    async with _Walled(
        settings, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(archive))
    ) as engine:
        document = await engine.scrape(REQUESTED, ScrapeOptions(fresh=True))
    assert not document.ok and document.status == "not_found"
    assert document.block is not None and document.block.kind == "home_redirect"
    assert document.tier == "browser_recovery"
    assert "fixture home_redirect" in render_document(document)
