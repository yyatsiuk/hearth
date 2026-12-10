"""W2 admission: a visitor check the ordinary browser can still read."""

from __future__ import annotations

from evals.capability.capture_manual import visitor_check
from evals.capability.controls_b3 import wall_cause
from evals.capability.network import Page, Reject
from evals.capability.shops_b3 import PageView


def automated_blocked(text: str) -> bool:
    """True when logged-out Chromium is still on a visitor check."""
    page = Page("https://draw.example/item", 200, {}, text.encode())
    return visitor_check(page)


def gold_text(view: PageView) -> str:
    """Text from the ordinary capbench-gold window, which must not be a login."""
    if view.visitor_check:
        raise Reject("visitor check")
    if view.needs_login or wall_cause(view.text):
        raise Reject("login or paywall")
    if not view.text.strip():
        raise Reject("ordinary browser could not read the page")
    return view.text


def admit(page: Page, view: PageView) -> str:
    """Readable text, or a reject that sends a login or paywall back to W3."""
    if not automated_blocked(page.body.decode("utf-8", "replace")) and not visitor_check(page):
        raise Reject("not a visitor check")
    return gold_text(view)
