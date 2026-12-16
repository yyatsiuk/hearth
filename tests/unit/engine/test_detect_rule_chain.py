"""Pin complete detector replies on the status/header/rendering grid and offline snapshots."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hearth.engine.detect.verdict import Verdict, detect
from hearth.engine.document import assemble
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import PageSnapshot, decode_snapshot
from hearth.models import ScrapeOptions
from hearth.raw_resource import RawResource

FIXTURES = Path("tests/fixtures")
PIN = FIXTURES / "detect-verdicts.json"
URL = "https://example.org/guide"
STATUSES = (None, 200, 301, 400, 401, 403, 404, 405, 406, 410, 415, 429, 451, 500, 503, 999)
HEADERS = (
    {},
    {"Content-Type": "text/html; charset=UTF-8"},
    {"Content-Type": "text/plain", "WWW-Authenticate": "Basic"},
    {"CF-Mitigated": "challenge"},
    {"CF-Mitigated": "challenge", "Retry-After": "120"},
    {"X-RateLimit-Remaining": "0"},
    {"RateLimit-Remaining": "4", "RateLimit-Reset": "60"},
)


@dataclass(frozen=True)
class Sample:
    title: str = ""
    text: str = ""
    markers: str = ""
    final_url: str = URL
    requested_url: str = ""
    content: str = ""
    read: int | None = None
    prompt: str | None = None
    consent: bool | None = None


SAMPLES = {
    "empty": Sample(),
    "cloudflare-title": Sample("Just a moment...", "Checking your browser"),
    "doi": Sample(
        "Error: DOI Not Found",
        "This DOI cannot be found in the DOI System.",
        "cf-chl-id",
        "https://doi.org/10.0000/example",
    ),
    "datadome": Sample("Verify", "Verify you are human", "captcha-delivery.com"),
    "perimeterx": Sample("Blocked", "Press and hold", "px-captcha"),
    "akamai": Sample("Access Denied", "Access denied Reference #42", "errors.edgesuite.net"),
    "security-check": Sample("Security check", "Verify you are human", "captcha"),
    "security-measure": Sample("Security measure", "Please verify yourself"),
    "human-title": Sample("Let's confirm you are human"),
    "humanity": Sample(text="Prove your humanity."),
    "automatic-check": Sample("Security verification", "Checking your connection"),
    "browser-notice": Sample(text="Checking your browser"),
    "button": Sample(prompt="Press and hold"),
    "signin": Sample(final_url="https://example.org/workspace-signin"),
    "password": Sample(markers="input password"),
    "security-login": Sample("安全验证", "请您登录后查看更多"),
    "consent": Sample(
        text="Before you continue, choose your consent preferences", markers="dialog"
    ),
    "consent-dismissed": Sample("Consent required", consent=False),
    "consent-only": Sample(consent=True),
    "home-redirect": Sample(final_url="https://example.org/", requested_url=URL),
    "error-redirect": Sample(final_url="https://example.org/pagenotfound.aspx", requested_url=URL),
    "complete-article": Sample("How Cloudflare works", "Cloudflare CAPTCHA protections " * 120),
    "long-menu": Sample(text="Menu " * 350, read=2, content="Bad gateway"),
    "format-probe": Sample(text="Choose a format", requested_url=URL),
    "bad-request": Sample(content="Invalid limit, received: -1. Limit must be positive."),
    "error-title": Sample("404 Not Found", "nginx"),
    "loading": Sample("API", "Docs Guides Loading ...", content="Loading ...", read=1),
    "paywall": Sample(text="Subscribe now to continue reading"),
    "paywall-marker": Sample(markers="paywall"),
    "listing-and-paywall": Sample(
        "Products",
        "Subscription to read",
        final_url="https://example.org/products",
        requested_url="https://example.org/products/lamp",
    ),
}


def grid(sample: Sample) -> Iterator[tuple[str, Verdict]]:
    for status, headers, rendered in product(STATUSES, HEADERS, (False, True)):
        verdict = detect(
            status,
            headers,
            sample.final_url,
            sample.title,
            sample.text,
            sample.markers,
            sample.read,
            rendered=rendered,
            content=sample.content,
            button_prompt=sample.prompt,
            consent_only=sample.consent,
            requested_url=sample.requested_url,
        )
        yield f"{status}, {headers}, rendered={rendered}", verdict


def _html_snapshot(body: bytes) -> PageSnapshot:
    return layout_free_snapshot(
        RawResource(URL, URL, 200, {}, body, datetime(2026, 1, 1, tzinfo=UTC))
    )


def snapshots() -> Iterator[tuple[str, PageSnapshot]]:
    raw = json.loads((FIXTURES / "own-article-cdp.json").read_text(encoding="utf-8"))
    yield "own-article-cdp", decode_snapshot(raw, url="https://fixture.invalid/article")
    for path in sorted(Path("tests/browser/fixtures").glob("*.html")):
        yield path.stem, _html_snapshot(path.read_bytes())
    prompt = b"<h1>Verify you are human</h1>"
    yield (
        "timed-widget",
        _html_snapshot(
            b"<section>"
            + prompt
            + b"<div role='slider'></div><span role='timer'>60</span></section>"
        ),
    )
    yield (
        "notice-only",
        _html_snapshot(b"<main><p>Complete the puzzle to verify you are human.</p></main>"),
    )


def snapshot_verdict(snapshot: PageSnapshot) -> Verdict:
    """Record the decision before from_snapshot adds document-level diagnostics."""
    decisions = []

    def record(*args: Any, **kwargs: Any) -> Verdict:
        verdict = detect(*args, **kwargs)
        decisions.append(verdict)
        return verdict

    with patch.object(assemble, "detect", record):
        assemble.from_snapshot(snapshot, ScrapeOptions())
    (decision,) = decisions
    return decision


def fields(verdict: Verdict) -> dict[str, object]:
    return {
        "status": verdict.status,
        "block": verdict.block.model_dump() if verdict.block else None,
        "warnings": list(verdict.warnings),
    }


def test_detect_rule_chain() -> None:
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    assert SAMPLES.keys() == pin["grid"].keys()
    for name, sample in SAMPLES.items():
        for (dimensions, verdict), index in zip(grid(sample), pin["grid"][name], strict=True):
            assert fields(verdict) == pin["verdicts"][index], (name, dimensions)
    assert {name: fields(snapshot_verdict(snap)) for name, snap in snapshots()} == {
        name: pin["verdicts"][index] for name, index in pin["snapshots"].items()
    }
