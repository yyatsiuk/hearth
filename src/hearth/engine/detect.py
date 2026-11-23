"""Evidence-based failures. Mentioning a WAF in an article is not a block."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.engine.content import content_units
from hearth.engine.urls import home_landing
from hearth.models import BlockInfo, Status

if TYPE_CHECKING:
    from hearth.engine.snapshot import PageSnapshot

_HUMAN = "This site requires a human-operated browser. Do not retry; open it in your own browser."
_CONSENT = "Choose in your own browser."
# The detector's own advice. Anything else was written for one site (Reddit's credentials).
GENERIC_ADVICE = frozenset({_HUMAN, _CONSENT})
# A paywall leaves a teaser. Complete free transcripts carry meter markup too
# (1,500-9,000 words in the eval).
TEASER_UNITS = 1_000
# An error message served with HTTP 200 (Medium's "PAGE NOT FOUND" is 32 words, its
# "something went wrong" page 22). A title that is nothing but the error marks a page of up
# to _ERROR_TITLE_UNITS; the phrase in the text alone needs a page of a few lines. Longer
# pages that discuss an error are articles.
_ERROR_TITLE_UNITS = 120
_ERROR_TEXT_UNITS = 60
# Content units a loading placeholder can hold ("please wait" is two).
_NOT_RENDERED_UNITS = 3
_NOT_FOUND_TEXT = re.compile(
    r"\b(?:page|post|story|article|file|document)\s+(?:was\s+|could\s+)?not\s+(?:be\s+)?found\b"
    r"|\b404\s+not\s+found\b|\berror\s+404\b|\b404\s+error\b"
    r"|\bpage\s+(?:that\s+)?(?:doesn['\u2019]t|does\s+not)\s+exist\b"
    r"|\bpage\s+you\s+(?:are|were)\s+looking\s+for\b"
)
_FAILED_TEXT = re.compile(
    r"\bsomething\s+went\s+wrong\b|\binternal\s+server\s+error\b|\bbad\s+gateway\b"
    r"|\bservice\s+(?:is\s+)?(?:temporarily\s+)?unavailable\b|\bgateway\s+time-?out\b"
    r"|\ban?\s+(?:unexpected\s+)?error\s+(?:has\s+)?occurred\b"
    r"|\b50[0234]\s+error\b|\berror\s+50[0234]\b"
)
_NOT_FOUND_TITLE = re.compile(
    r"(?:404\s*[-:]?\s*)?(?:page\s+)?not\s+found(?:\s*[-:]?\s*404)?|404(?:\s+error)?|error\s+404"
)
_FAILED_TITLE = re.compile(
    r"(?:50[0234]\s*[-:]?\s*)?(?:internal\s+server\s+error|bad\s+gateway|gateway\s+time-?out"
    r"|service\s+(?:temporarily\s+)?unavailable)|50[0234](?:\s+error)?|error(?:\s+50[0234])?"
    r"|something\s+went\s+wrong|oops!?"
)
# A script-drawn page's placeholder: "Loading ...", "Loading…", "Please wait." Redoc API
# references show "Loading ..." until their OpenAPI file is parsed (docs.docker.com).
# Shared with the settle sampler, which keeps waiting while this is all the page shows.
LOADING_TEXT = r"^(?:loading|please wait)(?:\s*[.\u2026])*$"
_LOADING = re.compile(LOADING_TEXT, re.IGNORECASE)
_TITLE_PARTS = re.compile(r"\s+[-|\u00b7\u2022\u2013\u2014]\s+|\s*[|\u00b7\u2022\u2013\u2014]\s*")
_VERIFICATION_TEXT = re.compile(
    r"\bhuman(?:ity)?\b|captcha|security\s+(?:check|verification)"
    r"|(?:checking|verifying)\s+your\s+browser"
)
_HUMAN_TITLE = re.compile(
    r"(?:let(?:'|\u2019)?s )?(?:confirm|verify)(?: that)? you(?:'re|\u2019re| are)"
    r" (?:a )?human[.!]?"
)
# A browser check that redirects when finished (NCBI Bookshelf). Match the notice
# itself, including the optional destination, rather than a mention in a help article.
_BROWSER_CHECK = re.compile(
    r"^(?:(?:please wait while we (?:check|verify))|(?:(?:we are |we're )?"
    r"(?:checking|verifying))) your browser"
    r"(?: before (?:proceeding|(?:accessing|continuing to) [\w.-]+\.[\w-]+))?"
    r"\s*(?:[.!…]+(?:\s|$)|$)"
)


def _subscription_preview(snapshot: "PageSnapshot", read: int) -> bool:
    # Imported on use: a client imports this module for its advice texts and must not load
    # the snapshot reader and the browser library with it (tests/unit/test_client_start.py).
    from hearth.engine.article_preview import subscription_preview  # noqa: PLC0415

    return subscription_preview(snapshot, read)


@dataclass(frozen=True, slots=True)
class Verdict:
    status: Status = "ok"
    block: BlockInfo | None = None
    warnings: tuple[str, ...] = ()


def _blocked(kind: str, evidence: str) -> Verdict:
    return Verdict("blocked", BlockInfo(kind=kind, evidence=evidence, suggestion=_HUMAN))


def _browser_notice(heading: str, message: str, rendered: bool) -> bool:
    notice = _BROWSER_CHECK.match(message)
    if notice is None:
        return False
    titled = heading.rstrip(" .…") in {
        "checking your browser",
        "verifying your browser",
        "please wait",
        "recaptcha",
        "hcaptcha",
    }
    tail = message[notice.end() :].lstrip()
    if not tail:
        return titled or rendered  # a script-bearing HTTP shell still needs Chrome
    return titled and tail.startswith(
        (
            "click here if",
            "please wait",
            "this may take",
            "this process is automatic",
            "you will be redirected",
            "protected by",
            "complete the check",
        )
    )


def standalone_verification(title: str, text: str, *, rendered: bool = False) -> bool:
    """A short verification notice. An unrendered page must also have a check title."""
    heading = _TITLE_PARTS.split(title.lower().strip())[0]
    message = " ".join(text.lower().split())
    return (
        (
            heading in {"security check", "security verification", "安全验证"}
            and (
                "complete the security check to continue" in message
                or "verify you are human" in message
            )
        )
        or (
            heading == "verifying your browser"
            and "complete the check below to continue" in message
        )
        or _browser_notice(heading, message, rendered)
    ) and content_units(message) < 80


def _error_page(
    heading: str, text: str, read: int, http_status: int | None, content: str, short: bool
) -> Verdict | None:
    """A rendered page whose only content is an error message, whatever the HTTP status."""
    parts = [part.strip() for part in _TITLE_PARTS.split(heading) if part.strip()]
    for status, title, body, step in (
        ("not_found", _NOT_FOUND_TITLE, _NOT_FOUND_TEXT, "Check the URL or use an archive."),
        ("error", _FAILED_TITLE, _FAILED_TEXT, "Try later if the site recovers."),
    ):
        titled = read < _ERROR_TITLE_UNITS and next(
            (part for part in parts if title.fullmatch(part)), None
        )
        # The message must be what was read, or the page must be short as a whole: a long
        # page whose extraction failed is not an error page because an example error body
        # appears in it (docs.docker.com's API reference shows {"message": "page not found"}).
        said = read < _ERROR_TEXT_UNITS and (body.search(content) or (short and body.search(text)))
        phrase = titled or (said.group(0) if said else None)
        if phrase:
            served = f"HTTP {http_status}" if http_status is not None else "no HTTP status"
            return Verdict(
                status,  # type: ignore[arg-type]
                BlockInfo(
                    kind="error_page",
                    evidence=f'The page says "{" ".join(phrase.split())}" ({served})',
                    suggestion=step,
                ),
            )
    return None


def _not_rendered(text: str, content: str, read: int) -> Verdict | None:
    """A page whose only words are a loading placeholder its script never replaced."""
    shown = next(
        (" ".join(t.split()) for t in (content, text) if _LOADING.fullmatch(" ".join(t.split()))),
        None,
    )
    if read > _NOT_RENDERED_UNITS or shown is None:
        return None
    return Verdict(
        "error",
        BlockInfo(
            kind="not_rendered",
            evidence=f'The page still showed only "{shown}" when reading stopped: its content'
            " is drawn by a script that had not finished.",
            suggestion="Retry once later; if it fails again, read the data the page loads"
            " (an API reference's OpenAPI file) or open it in your own browser.",
        ),
    )


def detect(  # noqa: PLR0911, PLR0912, PLR0913 - verdicts in evidence order
    http_status: int | None,
    headers: Mapping[str, str],
    final_url: str,
    title: str,
    visible_text: str,
    markers: str,
    content_units_read: int | None = None,
    *,
    rendered: bool = False,
    content: str = "",
    button_prompt: str | None = None,
    requested_url: str = "",
    snapshot: "PageSnapshot | None" = None,
) -> Verdict:
    headers = {k.lower(): v.lower() for k, v in headers.items()}
    rate_headers = {
        key: value
        for key, value in headers.items()
        if key.startswith(("x-ratelimit-", "ratelimit-", "x-rate-limit-")) or key == "retry-after"
    }
    exhausted = any(
        key.endswith("remaining") and value.strip() == "0" for key, value in rate_headers.items()
    )
    limited = exhausted or "retry-after" in rate_headers or http_status == 429
    if http_status in {403, 429, 503} and rate_headers and limited:
        return Verdict(
            "blocked",
            BlockInfo(
                kind="rate_limited",
                evidence=f"HTTP {http_status}; "
                + "; ".join(f"{k}: {v}" for k, v in rate_headers.items()),
                suggestion="Do not retry before the reported reset or retry-after time.",
            ),
        )
    text, heading, dom = visible_text.lower(), title.lower(), markers.lower()
    units = content_units(text)
    short = units < 350
    security_heading = (
        re.fullmatch(
            r"(?:安全验证|security check|security verification)(?:\s*[-|\u2013\u2014].*)?", heading
        )
        is not None
    )
    if headers.get("cf-mitigated") == "challenge":
        return _blocked("cloudflare_challenge", "cf-mitigated: challenge")
    # The DOI resolver's real 404 can also carry a Cloudflare marker (wall-180).
    missing_doi = (
        http_status == 404
        and heading.strip() == "error: doi not found"
        and urlsplit(final_url).hostname == "doi.org"
        and "this doi cannot be found in the doi system" in " ".join(text.split())
        and not _VERIFICATION_TEXT.search(text)
    )
    if short and (heading.startswith("just a moment") or ("cf-chl-" in dom and not missing_doi)):
        return _blocked("cloudflare_challenge", "Cloudflare interstitial did not clear")
    vendors = [
        ("datadome", ("captcha-delivery.com", "datadome-captcha")),
        ("perimeterx", ("px-captcha", "px-block", "perimeterx")),
        ("akamai", ("errors.edgesuite.net", "akamai-error", "akamai-reference")),
    ]
    for kind, signals in vendors:
        if short and any(s in dom for s in signals):
            return _blocked(kind, f"{kind} challenge marker with withheld content")
    if http_status in {404, 410}:
        return Verdict(
            "not_found",
            BlockInfo(
                kind=f"http_{http_status}",
                evidence=f"HTTP {http_status}",
                suggestion="Check the URL or use an archive.",
            ),
        )
    # A site's own check page, titled as a security measure and asking the visitor to verify
    # themselves; a marketplace served it to a signed-in browser as an ordinary 200 page
    # and it was returned as content (2026-11-23).
    verify_yourself = (
        _TITLE_PARTS.split(heading.strip())[0] == "security measure"
        and "please verify yourself" in text
    )
    # A check page whose title is the request itself ("Let's confirm you are human"); a
    # traffic-statistics site served it to the public reader as a 29-word 200 page that was
    # returned as content, while a person's browser got the page (2026-11-23).
    human_title = _HUMAN_TITLE.fullmatch(_TITLE_PARTS.split(heading.strip())[0]) is not None
    if short and (
        (button_prompt and http_status in {200, 403})
        or "prove your humanity" in text
        or verify_yourself
        or (human_title and units < 80)
        or (security_heading and "verify you are human" in text)
        or ("captcha" in dom and ("verify you are human" in text or "security check" in heading))
        or standalone_verification(heading, text, rendered=rendered)
    ):
        evidence = (
            f'Visitor-check form: "{button_prompt}"'
            if button_prompt
            else "Human verification challenge with withheld content"
        )
        return _blocked("waf_generic", evidence)
    login = heading.startswith(("sign in", "log in", "login")) or any(
        p in urlsplit(final_url).path.lower()
        for p in ("/login", "/signin", "/authwall", "-signin", "/sign-in")
    )
    # protected-zhihu-question: a security title plus an explicit login gate, even at HTTP 200.
    login = login or (security_heading and "请您登录后查看更多" in text)
    if http_status in {401, 999} or (short and login):
        return Verdict(
            "login_wall",
            BlockInfo(
                kind="login_required",
                evidence="Content needs an account",
                suggestion="Use an account-specific tool or your own browser.",
            ),
        )
    if short and (
        "consent required" in heading
        or ("before you continue" in text and "consent" in text and "dialog" in dom)
    ):
        return Verdict(
            "consent_wall",
            BlockInfo(
                kind="consent_required",
                evidence="Content is withheld pending consent",
                suggestion=_CONSENT,
            ),
        )
    if http_status in {403, 406, 429}:
        return _blocked("http_429" if http_status == 429 else "http_403", f"HTTP {http_status}")
    if requested_url and home_landing(requested_url, final_url):
        return Verdict(
            "not_found",
            BlockInfo(
                kind="home_redirect",
                evidence=f"The requested page redirected to the site's home page ({final_url}).",
                suggestion="Check the product or page link.",
            ),
        )
    if http_status is not None and http_status >= 500:
        # A complete rendered article can accompany a server error (see design section 5).
        if not short:
            return Verdict(warnings=(f"http_{http_status}_with_content",))
        return Verdict(
            "error",
            BlockInfo(
                kind="http_error",
                evidence=f"HTTP {http_status}",
                suggestion="Try later if the site recovers.",
            ),
        )
    # Thinness depends on extracted content and type, not raw text (text/API exemptions).
    warnings: tuple[str, ...] = ()
    # Publishers can put their name inside the subscription prompt (news-verge-alphago).
    read = content_units(text) if content_units_read is None else content_units_read
    # Only a rendered page has a title and main content to judge; raw API or text bodies
    # are short for other reasons.
    if rendered and (
        failure := _error_page(heading, text, read, http_status, content.lower(), short)
        or _not_rendered(visible_text, content, read)
    ):
        return failure
    if (
        read < TEASER_UNITS
        and (
            (snapshot is None and "paywall" in dom)
            or "subscription to read" in text
            or re.search(r"\bsubscribe\b[^.!?]{0,80}\bto\s+continue\s+reading\b", text)
        )
    ) or (snapshot is not None and _subscription_preview(snapshot, read)):
        warnings += ("possible_paywall",)
    return Verdict(warnings=warnings)


def network_kind(message: str) -> str:
    message = message.lower()
    for kind, signals in [
        ("egress_unavailable", ("egress_unavailable",)),
        ("private_address", ("private_address", "private or non-public")),
        ("timeout", ("timeout", "timed out")),
        ("dns", ("name_not_resolved", "name or service", "nodename")),
        ("tls", ("ssl", "certificate", "cert_", "tls")),
        ("refused", ("refused", "connection reset")),
    ]:
        if any(s in message for s in signals):
            return kind
    return "network"
