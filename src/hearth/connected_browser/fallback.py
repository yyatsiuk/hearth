"""Retry a single application's genuine login wall using its operator-granted session."""

import asyncio
import logging
import re
from typing import Protocol

from hearth.connected_browser import quota
from hearth.connected_browser.origins import normalize_connected_url, normalize_origin
from hearth.connected_browser.service import After, ConnectedBrowser
from hearth.engine.ladder.signed_in import SignedIn
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate

logger = logging.getLogger(__name__)
# Leave enough time to open a tab and start rendering within the caller's deadline.
_MIN_READ_S = 3.0


class CheckBrowser(Protocol):
    """The connected operations needed to answer a public check or account page."""

    @property
    def gate(self) -> PolicyGate: ...

    def status(self) -> dict[str, object]: ...

    async def scrape(
        self, url: str, options: ScrapeOptions, *, automatic: bool, after: After = "login"
    ) -> Document: ...


def _unavailable(
    public: Document, warning: str = "connected_login_fallback_unavailable"
) -> Document:
    diagnostics = public.diagnostics.model_copy(
        update={"warnings": (*public.diagnostics.warnings, warning)}
    )
    return public.model_copy(update={"diagnostics": diagnostics})


def _same_listed_origin(url: str, final_url: str, origins: tuple[str, ...]) -> bool:
    try:
        origin = normalize_origin(url)
        return origin in origins and normalize_origin(final_url) == origin
    except ValueError:
        return False


def _login_wall(public: Document) -> bool:
    return (
        public.status == "login_wall"
        and public.http_status in {200, 401}
        and public.block is not None
        and public.block.kind == "login_required"
        and public.meta.get("login_evidence") in {"http_401", "password_form", "email_code_form"}
    )


# Some publishers end the excerpt with an explicit cut-off instead of paywall markup.
_CUTOFF = re.compile(
    r"(?:^|\n)\s*(?:this (?:article|story) continues for subscribers|"
    r"(?:the rest of this (?:article|story) is (?:available |reserved )?"
    r"(?:for|to) subscribers)(?: only)?)[.!]?\s*$",
    re.IGNORECASE,
)


def _preview(doc: Document) -> bool:
    return "possible_paywall" in doc.diagnostics.warnings or bool(
        _CUTOFF.search(doc.markdown[-256:])
    )


async def after_login(
    browser: ConnectedBrowser, url: str, options: ScrapeOptions, public: Document, started: float
) -> Document:
    origins = browser.gate.settings.connected_browser.login_fallback_origins
    if (
        not origins
        or not _login_wall(public)
        or public.tier != "browser"
        or public.content_type != "html"
        or public.cached
        or "retry_after" in public.meta
        or "read_instead" in public.meta
        or not _same_listed_origin(url, public.final_url, origins)
        or options.screenshots
        or options.wait_for
        or options.first_page != 1
    ):
        return public
    deadline = started + options.budget_s
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining < _MIN_READ_S:
        return _unavailable(public)
    try:
        async with asyncio.timeout_at(deadline):
            candidate = await browser.scrape(
                url, options.model_copy(update={"timeout_s": remaining}), automatic=True
            )
    except Exception as exc:
        # Preserve the public result when the optional bridge fails. Never log request data.
        logger.info("Connected login fallback failed: %s", type(exc).__name__)
        return _unavailable(public)
    if not (candidate.ok and candidate.markdown.strip()) and not (
        candidate.block and candidate.block.kind == "rate_limited"
    ):
        if candidate.error in (quota.CEILING, quota.UNAVAILABLE):
            return _unavailable(public, candidate.error)
        return _unavailable(public)
    diagnostics = candidate.diagnostics.model_copy(
        update={
            "warnings": (*candidate.diagnostics.warnings, "connected_login_fallback"),
            "total_ms": int((asyncio.get_running_loop().time() - started) * 1000),
            "attempts": public.diagnostics.attempts + candidate.diagnostics.attempts,
        }
    )
    return candidate.model_copy(update={"diagnostics": diagnostics})


async def account_page(  # noqa: PLR0911 - each refusal preserves the public result
    browser: CheckBrowser,
    requested: str,
    options: ScrapeOptions,
    public: Document,
    deadline: float,
) -> SignedIn | None:
    """Read the same account page once, before public recovery, including cached previews."""
    preview = public.ok and public.http_status == 200 and _preview(public)
    login = _login_wall(public)
    if (
        not (login or preview)
        or public.content_type != "html"
        or public.tier not in {"browser", "direct", "cache"}
        or "retry_after" in public.meta
        or "read_instead" in public.meta
        or options.screenshots
        or options.wait_for
        or options.first_page != 1
    ):
        return None
    try:
        if normalize_connected_url(requested) != normalize_connected_url(public.final_url):
            return None
    except ValueError:
        return None
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining < _MIN_READ_S:
        return None
    try:
        async with asyncio.timeout_at(deadline):
            result = await browser.scrape(
                requested, options.model_copy(update={"timeout_s": remaining}), automatic=True
            )
    except Exception as exc:
        logger.info("Connected account read failed: %s", type(exc).__name__)
        return SignedIn(warning="connected_account_read_unavailable")
    if not result.ok or not result.markdown.strip():
        if result.block and result.block.kind == "rate_limited":
            return SignedIn(document=result)
        return SignedIn(
            warning=result.error
            if result.error
            and result.error in {quota.TOTAL_CEILING, quota.CEILING, quota.UNAVAILABLE}
            else "connected_account_read_unavailable"
        )
    warning = "connected_login_fallback" if login else "connected_subscription_read"
    if _preview(result) or (preview and result.markdown == public.markdown):
        warning = "connected_subscription_preview"
    diagnostics = result.diagnostics.model_copy(
        update={"warnings": (*result.diagnostics.warnings, warning)}
    )
    return SignedIn(document=result.model_copy(update={"diagnostics": diagnostics}))
