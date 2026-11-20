"""Retry a single application's genuine login wall using its operator-granted session."""

import asyncio
import logging

from hearth.connected_browser import quota
from hearth.connected_browser.origins import normalize_origin
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import Document, ScrapeOptions

logger = logging.getLogger(__name__)
# Leave enough time to open a tab and start rendering within the caller's deadline.
_MIN_READ_S = 3.0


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


async def after_login(
    browser: ConnectedBrowser, url: str, options: ScrapeOptions, public: Document, started: float
) -> Document:
    origins = browser.gate.settings.connected_browser.login_fallback_origins
    if (
        not origins
        or public.status != "login_wall"
        or public.tier != "browser"
        or public.content_type != "html"
        or public.cached
        or public.http_status not in {200, 401}
        or not public.block
        or public.block.kind != "login_required"
        or public.meta.get("login_evidence") not in {"http_401", "password_form", "email_code_form"}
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
