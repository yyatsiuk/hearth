"""W2 admission: a visitor check the ordinary browser can still read."""

from __future__ import annotations

import re

from evals.capability.capture_manual import visitor_check
from evals.capability.controls_b3 import wall_cause
from evals.capability.network import Page, Reject
from evals.capability.shops_b3 import PageView

# Measured 2026-12-12 with the W2 probe: Zillow answered 403 "Press & Hold to confirm you are a
# human", and G2 and Ticketmaster answered 403 with an empty page. The Cloudflare signals alone
# called all three readable, and the pilot's W2 found 5 checks in 200 candidates.
_CHALLENGE = re.compile(
    r"press (?:&|and) hold|are you a (?:human|robot)|not a (?:bot|robot)|unusual traffic"
    r"|pardon our interruption|request (?:was )?blocked"
    r"|access (?:to this page )?(?:has been )?denied|captcha|bot detection",
    re.I,
)
REFUSED = frozenset({403, 429, 503})
# A refusal shows little. A long page under one of these words or statuses is an article.
SHORT = 2000


def automated_blocked(text: str, status: int = 200) -> bool:
    """True when logged-out Chromium is still on a visitor check, or the site refused it."""
    page = Page("https://draw.example/item", status or 200, {}, text.encode())
    if visitor_check(page):
        return True
    if len(text.strip()) >= SHORT:
        return False
    return status in REFUSED or bool(_CHALLENGE.search(text))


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
