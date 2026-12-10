"""W2 admission: a visitor check the ordinary browser can still read."""

from __future__ import annotations

from evals.capability.capture_manual import visitor_check
from evals.capability.controls_b3 import wall_cause
from evals.capability.network import Page, Reject
from evals.capability.shops_b3 import PageView


def admit(page: Page, view: PageView) -> str:
    """Readable text, or a reject that sends a login or paywall back to W3."""
    shown = page.body.decode("utf-8", "replace")
    if wall_cause(shown) or view.needs_login or wall_cause(view.text):
        raise Reject("login or paywall")
    if not visitor_check(page):
        raise Reject("not a visitor check")
    if not view.text.strip():
        raise Reject("ordinary browser could not read the page")
    return view.text
