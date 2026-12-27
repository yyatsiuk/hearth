"""Read a page once through the person's own browser after a visitor check.

The public reader is a separate Chrome with an empty profile. A check a person can pass
there is often not shown to the person's own Chrome, which carries the site's cookies.
For an origin listed with a connected read limit or product rule, with a profile
connected and the site granted, an ordinary single scrape whose public result is such a
check reads the same URL once more through that profile (docs/CONNECTED_BROWSER.md).
In any-site mode, callers' batch and named evidence pages use the same hook. It runs
for every unprotected origin, and for a plain HTTP 403, a page that only refuses,
a bare HTTP 503, a vendor's check served with status 429, an HTTP/2 stream the site ended,
a page the public reader got only as a loading shell and a page that drew no text there.
"""

import asyncio
import logging
from urllib.parse import urlsplit

from hearth.config import Settings
from hearth.config.connected_browser.catalog import product_target
from hearth.config.connected_browser.limits import CHECK_LIMIT_STEP, ProductPages
from hearth.config.daemon_paths import paths
from hearth.connected_browser import quota
from hearth.connected_browser.arrival import wait_for_chrome
from hearth.connected_browser.fallback import CheckBrowser, account_page
from hearth.connected_browser.install import installation_state
from hearth.connected_browser.service import After, ConnectedBrowser
from hearth.connected_browser.status import UNSUPPORTED, setup_step
from hearth.engine.detect.checks import PASSABLE_KINDS
from hearth.engine.detect.held_back import held_back
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.ladder.signed_in import MET_CHECK, SignedIn
from hearth.models import Document, ScrapeOptions
from hearth.origin import normalize_origin
from hearth.output.document.own_chrome import OfferKind
from hearth.output.warning_text import ABSTRACT_PREVIEW
from hearth.reading.request_budget import request_deadline

logger = logging.getLogger(__name__)

READ = "connected_check_fallback"
PREFERRED = "connected_browser_preferred"
UNAVAILABLE = "connected_check_fallback_unavailable"
MET_LOGIN = "connected_check_fallback_met_login"
# What a connected Chrome is asked for in any-site mode. Akamai's refusal page is a 403
# with the vendor's marks; three shop pages refused in its wording were read through a person's
# Chrome (benchmark 3).
_REFUSALS = PASSABLE_KINDS | {"http_403", "refusal_page", "akamai"}
# Leave enough time to open a tab and start rendering, as after a login wall (fallback.py).
_MIN_READ_S = 3.0
# Kept back so the public result can still be returned inside the request's deadline.
_MARGIN_S = 0.5


def loading_shell(public: Document) -> bool:
    """The public reader returned a page whose main content had not arrived."""
    return public.ok and any(w.startswith(INCOMPLETE) for w in public.diagnostics.warnings)


def _qualifies(public: Document, any_site: bool) -> bool:
    """Whether the public result is one the user's own browser may answer."""
    block = public.block
    if public.status == "blocked" and block is not None:
        # Checks a person passes in a moment; not a rate limit or a gone page (and a bare
        # 403 only in any-site mode).
        return block.kind in (_REFUSALS if any_site else PASSABLE_KINDS)
    if not any_site:
        return False
    if public.status == "error" and block is not None:
        # Benchmark 3 (2026-12-14): on 20 of 60 shop product pages the public reader's first
        # result was not_rendered. Playwright, reading through the same signed-out Chrome
        # profile, answered 16 of those 20, including 9 of the 13 that hearth missed. The
        # error's own advice is to open the page in your own browser.
        if block.kind == "not_rendered":
            return True
        # A shop answered this reader's listing page with a bare 503 and served the user's
        # Chrome the same page, 2,081 words (2026-11-24). A 503 that asks to wait carries
        # rate headers and is a rate limit, not this error (detect.py).
        # A shop refused this reader with 418 "currently unavailable" on every product page
        # (2026-12-24).
        if block.kind == "http_error" and public.http_status in {418, 503}:
            return True
        # A shop ended this reader's HTTP/2 stream on every product page and served the
        # same pages to the user's Chrome (2026-11-23).
        return block.kind == "network" and "err_http2_protocol_error" in block.evidence.lower()
    # An airline page gave the public reader 6 words of a loading shell and the user's
    # Chrome 1,681 words (2026-11-23).
    return loading_shell(public) or held_back(public)


def refused_here(public: Document) -> OfferKind | None:
    """How a site turned hearth's own browser away where the person's Chrome may be let in.

    Narrower than what a connected Chrome is asked for: an outage (503) and an ended stream
    are not named to a person who has not connected one.
    """
    if not _qualifies(public, True) or not _asks_nothing(public, True):
        return None
    if public.ok:
        return "empty" if held_back(public) else None
    if public.block is not None and public.block.kind == "not_rendered":
        return "empty"
    return "refused" if public.status == "blocked" or public.http_status == 418 else None


def _asks_nothing(public: Document, any_site: bool) -> bool:
    """The site neither asked to wait nor answered with a copy or a file."""
    return not (
        _asked_to_wait(public, any_site)
        # By value: a failed recovery attempt leaves an empty `retry_after` on the result.
        or public.meta.get("retry_after")
        or public.meta.get("read_instead")
        or public.content_type != "html"
    )


def _asked_to_wait(public: Document, any_site: bool) -> bool:
    """A 429 is a request to wait; in any-site mode, not when a vendor's check page carries it."""
    if public.http_status != 429:
        return False
    # A travel site served this reader a vendor check with status 429 and the user's Chrome
    # the page, 960 words (2026-11-24). A real rate limit has rate headers and is classified
    # as one before any check. A generic block page with 429 can be either: it waits.
    vendor = public.block is not None and public.block.kind in PASSABLE_KINDS - {"waf_generic"}
    return not (any_site and vendor)


def listed_origin(
    url: str,
    options: ScrapeOptions,
    public: Document,
    settings: Settings,
    requested_url: str | None = None,
) -> str:
    """The listed origin for a matching check, including one still missing its limit entry.

    In any-site mode every unprotected origin counts as listed, and more public results
    qualify: a plain HTTP 403, a bare HTTP 503, a vendor's check served with status 429, an
    HTTP/2 stream the site ended, a page returned as a loading shell, and a page that drew
    no text (`not_rendered`). A rate limit
    never does: the site asked to wait.
    """
    mode = settings.connected_any_site
    listed = settings.connected_check_fallback.origins
    if (
        not (listed or mode.enabled)
        or not _qualifies(public, mode.enabled)
        or not _asks_nothing(public, mode.enabled)
        or options.screenshots
        or options.wait_for
    ):
        return ""
    try:
        origin = normalize_origin(url)
        same = normalize_origin(public.final_url) == origin
    except ValueError:
        return ""
    if mode.enabled:
        # The protected list is the only site rule in this mode; path rules of the per-site
        # mode do not narrow it (docs/CONNECTED_BROWSER.md).
        protected = mode.protected(urlsplit(origin).hostname or "")
        return origin if same and not protected else ""
    if not same or origin not in listed:
        return ""
    entry = settings.connected_limit(origin)
    # Public URL cleanup can strip tracking fields. Check the bytes the caller supplied, and
    # the address the check was served at, before treating a remembered public block as a
    # product request. The connected read then opens the reduced link (service.scrape).
    if isinstance(entry, ProductPages) and not (
        product_target(origin, entry.layout_name, requested_url or url)
        and product_target(origin, entry.layout_name, public.final_url)
    ):
        return ""
    # A path limit narrows the grant: a page outside it is not read with the session at all.
    return origin if entry is None or entry.permits(url) else ""


class AfterCheck:
    """`engine.signed_in.AfterCheck` for one daemon's connected browser."""

    def __init__(self, browser: CheckBrowser, requested_url: str | None = None) -> None:
        self.browser = browser
        self.requested_url = requested_url

    async def __call__(  # noqa: PLR0911 - each refusal preserves the public result
        self, url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        # The publisher explicitly limits this public reading to its abstract.
        if ABSTRACT_PREVIEW in public.diagnostics.warnings:
            return None
        settings = self.browser.gate.settings
        any_site = settings.connected_any_site.enabled
        if any_site:
            account = await account_page(
                self.browser, self.requested_url or url, options, public, deadline
            )
            if account is not None:
                return account
        origin = listed_origin(url, options, public, settings, self.requested_url)
        if not origin:
            return None
        admission = await self.browser.gate.allows_connected(url)
        if not admission.allowed or not admission.retry_on_block:
            # A host rule (deny, connected_browser = false, retry_on_block = false, an egress
            # pin) keeps this page on the public reader; connecting would not change that.
            return None
        if not any_site and settings.connected_limit(origin) is None:
            return SignedIn(warning=UNAVAILABLE, step=f"For {origin}: {CHECK_LIMIT_STEP}")

        def ready() -> bool:
            state = self.browser.status()
            origins = state.get("origins")
            granted = (
                bool(state.get("any_site_active"))
                if any_site
                else isinstance(origins, tuple) and origin in origins
            )
            return bool(state.get("connected")) and granted

        ends = request_deadline(deadline) - _MARGIN_S - _MIN_READ_S
        if not await wait_for_chrome(ready, settings, ends):
            state = self.browser.status()
            stage = await asyncio.to_thread(installation_state, paths())
            step = setup_step(stage, connected=bool(state.get("connected")))
            retry = "" if step == UNSUPPORTED else " Then retry once."
            return SignedIn(warning=UNAVAILABLE, step=f"For {origin}: {step}{retry}")
        outcome = await self._attempt(url, options, deadline, "check")
        if (
            public.ok
            and outcome.document is not None
            and outcome.document.ok
            and len(outcome.document.markdown.split()) <= len(public.markdown.split())
        ):
            # The user's browser showed no more than the short page: the public reading stands.
            return None
        return outcome

    async def _attempt(
        self, url: str, options: ScrapeOptions, deadline: float, after: After
    ) -> SignedIn:
        # One budget: the read runs inside the time the public read left, never past the
        # request's deadline (docs/DESIGN.md section 5, One budget).
        ends = request_deadline(deadline) - _MARGIN_S
        if after == "preferred":
            # Leave time for the public page if the optional bridge stalls.
            ends -= _MIN_READ_S
        remaining = ends - asyncio.get_running_loop().time()
        if remaining < _MIN_READ_S:
            return SignedIn(warning=UNAVAILABLE)
        try:
            async with asyncio.timeout_at(ends):
                candidate = await self.browser.scrape(
                    url,
                    options.model_copy(update={"timeout_s": min(remaining, 120)}),
                    automatic=True,
                    after=after,
                )
        except Exception as exc:
            # Keep the public result when the optional bridge fails. Never log request data.
            logger.info("Connected check fallback failed: %s", type(exc).__name__)
            return SignedIn(warning=UNAVAILABLE)
        return _outcome(candidate, PREFERRED if after == "preferred" else READ)


def _origin(url: str) -> str:
    try:
        return normalize_origin(url)
    except ValueError:
        # A valid public URL need not be safe for a connected tab.
        return ""


def _complete(document: Document | None, origin: str) -> bool:
    if (
        document is None
        or not document.ok
        or not document.markdown.strip()
        or document.cached
        or document.tier != "connected_browser"
        or document.meta.get("read_instead")
        or loading_shell(document)
        or "connected_browser_incomplete" in document.diagnostics.warnings
        or ABSTRACT_PREVIEW in document.diagnostics.warnings
    ):
        return False
    return bool(origin) and _origin(document.final_url) == origin


class AutomaticRead(AfterCheck):
    """Only for a caller's single auto scrape. At most one connected attempt, and one more for
    a file on a site preferred for its pages."""

    def __init__(self, browser: ConnectedBrowser, requested_url: str) -> None:
        super().__init__(browser, requested_url)
        self.connected = browser
        self.preferences = browser.preferences
        self.attempted: SignedIn | None = None

    async def before_public(
        self, url: str, options: ScrapeOptions, deadline: float
    ) -> Document | None:
        mode = self.browser.gate.settings.connected_any_site
        if (
            self.preferences is not self.connected.preferences
            or not mode.enabled
            or self.attempted is not None
            or options.screenshots
            or options.wait_for
            or mode.protected(urlsplit(url).hostname or "")
        ):
            return None
        origin = _origin(url)
        if (
            not origin
            or not self.preferences.prefers(origin)
            or not self.browser.status().get("any_site_active")
        ):
            return None
        admission = await self.browser.gate.allows_connected(url)
        if (
            not admission.allowed
            or not admission.retry_on_block
            or self.browser.gate.pause_remaining(url)
            or self.preferences is not self.connected.preferences
        ):
            return None
        outcome = await self._attempt(url, options, deadline, "preferred")
        doc = outcome.document
        if _complete(doc, origin):
            return doc
        # A file goes to the public reader first, and to Chrome again only if that is refused.
        if outcome is not _A_FILE:
            self.preferences.forget(origin)
            if doc and doc.block and doc.block.kind == "rate_limited":
                return doc
            self.attempted = outcome if doc is None else SignedIn(warning=UNAVAILABLE)
        return None

    async def __call__(
        self, url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        if self.attempted is not None:
            return self.attempted if _qualifies(public, True) else None
        outcome = await super().__call__(url, options, public, deadline)
        if (
            outcome
            and self.browser.gate.settings.connected_any_site.enabled
            and public.status == "blocked"
            and public.block
            and public.block.kind in PASSABLE_KINDS | {"http_403", "refusal_page"}
        ):
            origin = _origin(url)
            if _complete(outcome.document, origin):
                self.preferences.remember(origin)
            else:
                self.preferences.forget(origin)
        return outcome


# Why the public result stands, by what the connected tab showed; each with the next step.
_MET_CHECK = SignedIn(
    warning=MET_CHECK,
    step=(
        "The user's own Chrome met a check on this page too: ask the user to open the page "
        "in Chrome and pass it, then retry once."
    ),
)
# A refusal with no check to pass (a bare 403, an Akamai denial): nothing for the person to do.
_MET_REFUSAL = SignedIn(
    warning=MET_CHECK,
    step="The user's own Chrome was refused on this page too; no check was offered to pass.",
)
_MET_LOGIN = SignedIn(
    warning=MET_LOGIN,
    step=(
        "The user's own Chrome met a sign-in page here: ask the user to sign in to this "
        "site in Chrome, then retry once."
    ),
)
_A_FILE = SignedIn(warning=UNAVAILABLE)  # Compared by identity.
_REFUSED = {
    "Connected browser: unsupported_document": _A_FILE,
    quota.CEILING: SignedIn(
        warning=quota.CEILING,
        step=(
            "Automatic reads through the user's Chrome for this site reached their hourly "
            "ceiling (automatic_reads_per_hour)."
        ),
    ),
    quota.TOTAL_CEILING: SignedIn(
        warning=quota.TOTAL_CEILING,
        step=(
            "Automatic reads through the user's Chrome reached their shared hourly ceiling; "
            "retry after that hour has passed."
        ),
    ),
    quota.UNAVAILABLE: SignedIn(warning=quota.UNAVAILABLE),
}


def _outcome(candidate: Document, warning: str = READ) -> SignedIn:
    if candidate.block is not None and candidate.block.kind == "rate_limited":
        return SignedIn(document=candidate)  # the site asked to wait; said, as after a login
    if candidate.ok and candidate.markdown.strip():
        diagnostics = candidate.diagnostics.model_copy(
            update={"warnings": (*candidate.diagnostics.warnings, warning)}
        )
        return SignedIn(document=candidate.model_copy(update={"diagnostics": diagnostics}))
    # The connected reader reports a recognized check as blocked with no error (reader.py);
    # its own refusals (grant, policy, path, ceiling) carry an error and no block.
    if candidate.status == "blocked" and candidate.block is not None and not candidate.error:
        return _MET_CHECK if candidate.block.kind in PASSABLE_KINDS else _MET_REFUSAL
    if candidate.status == "login_wall":
        return _MET_LOGIN
    if candidate.status == "not_found" and not candidate.error:
        # A restaurant page answered the public reader 403 and the user's Chrome 404
        # (2026-11-24): the page is gone, which is the answer, not "unavailable".
        return SignedIn(document=candidate)
    return _REFUSED.get(candidate.error or "", SignedIn(warning=UNAVAILABLE))
