"""Evidence-based failures. Mentioning a WAF in an article is not a block."""

import json
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from hearth.engine.content import content_units
from hearth.engine.detect.check_page import SHORT_UNITS, check_page
from hearth.engine.detect.constants import TEASER_UNITS
from hearth.engine.detect.facts import SUBSTANTIAL_UNITS, Facts
from hearth.engine.detect.landing import lost_document
from hearth.engine.detect.login_teaser import login_preview
from hearth.engine.detect.refusal import only_asks_proof, only_refuses
from hearth.engine.detect.region_restricted import region_restriction
from hearth.engine.detect.script_required import script_required
from hearth.engine.detect.subscription import subscription_preview
from hearth.models import BlockInfo, Document, Status
from hearth.policy.host_pause import RATE_LIMIT_STEP
from hearth.policy.throttle import retry_after_seconds
from hearth.text.links import clean_url, home_landing

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import PageSnapshot

_HUMAN = "This site requires a human-operated browser. Do not retry; open it in your own browser."
_CONSENT = "Choose in your own browser."
# The detector's own advice. Anything else was written for one site (Reddit's credentials).
GENERIC_ADVICE = frozenset({_HUMAN, _CONSENT})
# An error message served with HTTP 200 (Medium's "PAGE NOT FOUND" is 32 words, its
# "something went wrong" page 22). A title that is nothing but the error marks a page of up
# to _ERROR_TITLE_UNITS; the phrase in the text alone needs a page of a few lines. Longer
# pages that discuss an error are articles.
_ERROR_TITLE_UNITS = 120
_ERROR_TEXT_UNITS = 60
_LISTING_WARNING = "Redirected to a general page. The requested detail page was not returned."
# A path segment that names an error page as a whole, once separators and a file extension
# are dropped. Caltrans (Sitecore) sends a missing page to
# /Configuration/Error-Pages/Error-404-Page?item=<the path> and answers it with 200 and the
# title "Content Not Available" (2026-11-30). A status code or "not found" names a missing
# page by itself; a bare "error" or "errors" segment needs the page's own words to agree.
_CODE = r"(?:404|410)"
_MISSING_SEGMENT = re.compile(
    rf"(?:http|errors?)?{_CODE}(?:errors?|pages?|notfound)?"
    rf"|(?:http)?errors?(?:pages?)?{_CODE}(?:pages?)?"
    r"|(?:page|file|content|item|resource)?not(?:found|available)(?:pages?)?"
)
_ERROR_SEGMENT = re.compile(r"(?:http)?errors?(?:pages?)?")
_PAGE_SUFFIX = re.compile(r"\.(?:aspx?|html?|php|jsp|cfm)$")
_GONE_TITLE = re.compile(
    r"(?:the\s+)?(?:content|page|item|resource|document|file|article)\s+(?:is\s+)?"
    r"(?:(?:currently|temporarily)\s+)?(?:not|no\s+longer)\s+available"
    r"|(?:content|page)\s+(?:is\s+)?unavailable"
)
# Words of an address too common to show that a page is about it.
_ADDRESS_STOPWORDS = frozenset(
    {"the", "and", "for", "with", "from", "page", "pages", "index", "default", "home", "www"}
)
# Content units a loading placeholder can hold: the site's name and "please wait". A Chinese
# or Japanese character is a unit.
_NOT_RENDERED_UNITS = 10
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
# A short validation reply names the bad field, the received value and its required constraint.
_REQUEST_NOTICE = re.compile(
    r"invalid\s+(?P<field>[\w-]+)\s*[,.;:]?\s*received\s*:\s*[^,;\s]{1,80}"
    r"\s*[,.;]?\s*(?P=field)\s+must\s+be\s+\S.+",
    re.I,
)
# A script-drawn page's placeholder: "Loading ...", "Loading…", "Please wait." Redoc API
# references show "Loading ..." until their OpenAPI file is parsed (docs.docker.com).
# Shared with the settle sampler, which keeps waiting while this is all the page shows.
_LOADING_WORDS = (
    r"(?:loading|please wait|cargando|carregando|chargement(?: en cours)?|caricamento(?: in corso)?"
    r"|wird geladen|\u0142adowanie|y\u00fckleniyor|\u0437\u0430\u0433\u0440\u0443\u0437\u043a\u0430"
    r"|\u0437\u0430\u0432\u0430\u043d\u0442\u0430\u0436\u0435\u043d\u043d\u044f|(?:\u6b63\u5728)?(?:\u52a0\u8f7d|\u8f7d\u5165)\u4e2d?"
    r"|\u8aad\u307f\u8fbc\u307f\u4e2d|\ub85c\ub529 ?\uc911)(?:\s*[.\u2026])*$"
)
LOADING_TEXT = "^" + _LOADING_WORDS
# The whole page: up to two words, the site's name, may stand before it. A film site shows its
# name and "loading" for three seconds, then goes on to the page (2026-12-26).
LOADING_PAGE = r"^(?:\S{1,20} ){0,2}" + _LOADING_WORDS
_LOADING = re.compile(LOADING_PAGE, re.IGNORECASE)
_TITLE_PARTS = re.compile(r"\s+[-|\u00b7\u2022\u2013\u2014]\s+|\s*[|\u00b7\u2022\u2013\u2014]\s*")
_VERIFICATION_TEXT = re.compile(
    r"\bhuman(?:ity)?\b|captcha|security\s+(?:check|verification)"
    r"|(?:checking|verifying)\s+your\s+browser"
)
# What such a check page says while it runs or has just passed: "This process is automatic
# and takes a few seconds", "Checking your connection" (JDM Shield, in English and Polish).
_CHECK_RUNNING = re.compile(
    r"this process is automatic|checking your connection|ten proces jest automatyczny"
    r"|sprawdzamy twoje po\u0142\u0105czenie"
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


def _listing_redirect(requested: str, final: str, heading: str) -> bool:
    # A generic title corroborates a detail-to-listing path change on the same site.
    start, end = urlsplit(requested), urlsplit(final)
    if (
        not start.hostname
        or start.netloc.lower().removeprefix("www.") != end.netloc.lower().removeprefix("www.")
        or end.fragment
        or (end.query and urlsplit(clean_url(final) or final).query)
    ):
        return False
    source = start.path.lower().strip("/").split("/")
    target = end.path.lower().strip("/").split("/")
    if len(source) < 2 or source == target:
        return False
    label = _TITLE_PARTS.split(heading.strip())[0].removeprefix("all ")
    if source[-2] in {"p", "product", "products", "item", "items"}:
        return label in {"products", "catalog", "catalogue"} and (
            target[-1] in {"products", "catalog", "catalogue"}
            or (len(target) >= 2 and target[-2] in {"cat", "category", "categories", "collections"})
        )
    return (
        source[-2] in {"article", "articles", "post", "posts", "story", "stories"}
        and target[-1] in {"articles", "posts", "stories"}
        and label == target[-1]
    )


def _segments(path: str) -> list[str]:
    names = (_PAGE_SUFFIX.sub("", part) for part in unquote(path).lower().split("/"))
    return [re.sub(r"[\W_]+", "", name) for name in names if name]


def _address_words(path: str) -> set[str]:
    """The words of the address's last segment: what the requested page was about."""
    leaf = _PAGE_SUFFIX.sub("", unquote(path).lower().rstrip("/").rpartition("/")[2])
    return {
        word
        for word in re.findall(r"[^\W_]+", leaf)
        if len(word) >= 3 and word not in _ADDRESS_STOPWORDS
    }


def error_landing(requested: str, final: str, heading: str, text: str, read: int) -> str | None:
    """Why a redirected read landed on the site's error page, or None.

    A short page on another path qualifies when that path names a missing page (404, "not
    found"), or when it names a generic error page or is titled as missing content and its
    text does not use a word of the requested address. Without a redirect a page titled "Not
    available" is a page (tests/unit/engine/test_detect_direct.py).
    """
    start, end = urlsplit(requested), urlsplit(final)
    if (
        not start.hostname
        or not end.hostname
        or read >= SUBSTANTIAL_UNITS
        or start.path.rstrip("/").lower() == end.path.rstrip("/").lower()
    ):
        return None
    asked, landed = _segments(start.path), _segments(end.path)
    if any(_MISSING_SEGMENT.fullmatch(s) or _ERROR_SEGMENT.fullmatch(s) for s in asked):
        return None  # the address itself names an error page; this is not a lost page
    if any(_MISSING_SEGMENT.fullmatch(s) for s in landed):
        return "the site's error page"
    parts = [part.strip() for part in _TITLE_PARTS.split(heading) if part.strip()]
    gone = next(
        (p for p in parts if _GONE_TITLE.fullmatch(p) or _NOT_FOUND_TITLE.fullmatch(p)), None
    )
    if not gone and not any(_ERROR_SEGMENT.fullmatch(s) for s in landed):
        return None
    if any(re.search(rf"\b{re.escape(word)}\b", text) for word in _address_words(start.path)):
        return None
    return f'an error page titled "{gone}"' if gone else "the site's error page"


def _request_notice(text: str, read: int) -> str | None:
    if read >= _ERROR_TEXT_UNITS:
        return None
    message = " ".join(text.split())
    return message if len(message) <= 400 and _REQUEST_NOTICE.fullmatch(message) else None


def stale_page_verdict(document: Document) -> bool:
    """Re-read a previously successful page if it now carries evidence of a different verdict."""
    if not document.ok or document.meta.get("read_instead"):
        return False
    status = document.http_status
    read = document.stats.words
    if status is not None and status >= 400 and (status < 500 or read < SUBSTANTIAL_UNITS):
        return True
    if document.content_type != "html":
        return False
    title = (document.title or "").lower()
    if document.url != document.final_url and (
        error_landing(document.url, document.final_url, title, document.markdown.lower(), read)
        or (
            _LISTING_WARNING not in document.diagnostics.warnings
            and _listing_redirect(document.url, document.final_url, title)
        )
    ):
        return True
    if read < _ERROR_TEXT_UNITS and "invalid" in document.markdown.lower():
        # Browser Markdown may put the validation heading on a line of its own.
        return bool(_request_notice(re.sub(r"^#{1,6} ", "", document.markdown, flags=re.M), read))
    return False


# The next step for a page that did not draw its content (both verdicts below).
_NOT_RENDERED_STEP = (
    "Retry once later; if it fails again, read the data the page loads"
    " (an API reference's OpenAPI file) or open it in your own browser."
)
# A letter or digit in any script: anything a reader could read.
_READABLE = re.compile(r"[^\W_]")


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
            suggestion=_NOT_RENDERED_STEP,
        ),
    )


def _needs_script(text: str, read: int) -> Verdict | None:
    """A page whose only words say it needs JavaScript or a supported browser."""
    notice = script_required(text, read)
    if notice is None:
        return None
    return Verdict(
        "error",
        BlockInfo(
            kind="not_rendered",
            evidence=f"The page showed only a notice that it needs JavaScript or another "
            f'browser: "{notice}". Its content was not drawn.',
            suggestion=_NOT_RENDERED_STEP,
        ),
    )


# A one-line service bulletin can itself be the answer, even when marked as its H1.
_STATUS_BULLETIN = re.compile(
    r"(?i)\b(?:operational|degraded|out of service|closed|suspended|cancelled|delayed)"
    r"(?: (?:today|until further notice))?[.!]?$"
)


# A prompt is a complete instruction even when a form's button is omitted from the text.
_ACTION_PROMPT = re.compile(r"^#{1,6} (?:press|click|tap|select|choose|enter)\b.+[.!]$", re.I)


def unreadable_body(document: Document, visible: str, retained: str) -> BlockInfo | None:
    """The delivered reading contains only a title or no textual body (L9)."""
    body = document.markdown.strip()
    if "[Image: " in body and "[Image: " not in retained:
        # Ignore only generated alt labels. Literal examples in prose or code are retained
        # text. A linked group of image labels leaves an empty Markdown link behind.
        body = re.sub(r"\[Image: (?:\\.|[^\]\n])*\]", "", body)
        body = re.sub(r"\[\]\([^()\n]*\)", "", body).strip()
    if not _READABLE.search(body):
        if not _READABLE.search(visible) and not _READABLE.search(document.markdown):
            return BlockInfo(
                kind="not_rendered",
                evidence="The page rendered no text: nothing readable was on screen when reading"
                " stopped.",
                suggestion=_NOT_RENDERED_STEP,
            )
        gap = "No body text was read from the page."
    else:
        # An authored code sample may contain "# Heading", and a sole linked item can
        # itself give the reader a value. Respect its fence or link when testing the title.
        lines = (line.strip() for line in body.splitlines() if line.strip() not in {"", "---"})
        heading = next(lines, "")
        if not (
            re.match(r"^#{1,6} ", heading)
            or (document.title and heading.casefold() == document.title.strip().casefold())
        ) or any(_READABLE.search(line) for line in lines):
            return None
        if _ACTION_PROMPT.fullmatch(heading) or re.search(r"(?<!\\)\[[^\]]+\]\(https?://", heading):
            return None
        if _STATUS_BULLETIN.search(heading) and not any(
            warning.startswith("incomplete:") for warning in document.diagnostics.warnings
        ):
            return None
        gap = "Only the page title was read. No body text was available."
    return BlockInfo(
        kind="not_rendered",
        evidence=gap,
        suggestion="Open the page in a browser to inspect its contents.",
    )


def _rate_limited(page: Facts) -> Verdict | None:
    if page.http_status in {403, 429, 503} and page.rate_headers and page.limited:
        return Verdict(
            "blocked",
            BlockInfo(
                kind="rate_limited",
                evidence=_limit_evidence(page),
                suggestion=_limit_step(page),
            ),
        )
    return None


def _limit_evidence(page: Facts) -> str:
    # A 503 is an outage or maintenance that names a wait (RFC 9110 15.6.4), not a rate limit:
    # the kind stays `rate_limited` because every reader stops and pauses on it alike.
    status = (
        "HTTP 503 service unavailable" if page.http_status == 503 else f"HTTP {page.http_status}"
    )
    return f"{status}; " + "; ".join(f"{k}: {v}" for k, v in page.rate_headers.items())


def _limit_step(page: Facts) -> str:
    # Retry-After: 0 and a reset of 0 say the wait is over, so they name no time to wait for.
    named = any(
        retry_after_seconds(value) > 0 if key == "retry-after" else value.strip() not in {"", "0"}
        for key, value in page.rate_headers.items()
        if key == "retry-after" or key.endswith("reset")
    )
    wait = "Do not retry before the reported reset or retry-after time."
    if page.http_status == 503:
        return "The service is unavailable. " + (wait if named else "Try again later.")
    return wait if named else RATE_LIMIT_STEP


def _cloudflare_challenge(page: Facts) -> Verdict | None:
    if page.headers.get("cf-mitigated") == "challenge":
        return _blocked("cloudflare_challenge", "cf-mitigated: challenge")
    # The DOI resolver's real 404 can also carry a Cloudflare marker (wall-180).
    missing_doi = (
        page.http_status == 404
        and page.heading.strip() == "error: doi not found"
        and urlsplit(page.final_url).hostname == "doi.org"
        and "this doi cannot be found in the doi system" in " ".join(page.text.split())
        and not _VERIFICATION_TEXT.search(page.text)
    )
    if page.short and (
        page.heading.startswith("just a moment") or ("cf-chl-" in page.dom and not missing_doi)
    ):
        return _blocked("cloudflare_challenge", "Cloudflare interstitial did not clear")
    return None


def _vendor_challenge(page: Facts) -> Verdict | None:
    vendors = [
        ("datadome", ("captcha-delivery.com", "datadome-captcha")),
        ("perimeterx", ("px-captcha", "px-block", "perimeterx")),
        ("akamai", ("errors.edgesuite.net", "akamai-error", "akamai-reference")),
    ]
    for kind, signals in vendors:
        if page.short and any(s in page.dom for s in signals):
            return _blocked(kind, f"{kind} challenge marker with withheld content")
    return None


def _check_product_page(page: Facts) -> Verdict | None:
    # A page that is only a visitor check, by its product's markers or by its shape
    # (detect/check_page.py). Served as an ordinary 200 page, it was returned as content.
    if page.http_status not in {None, 200, 202, 403, 503}:
        return None
    evidence = check_page(
        heading=page.heading,
        text=page.text,
        dom=page.dom,
        content=page.content.lower(),
        units=page.units,
        headers=page.headers,
    )
    return _blocked("waf_generic", evidence) if evidence else None


def _gone(page: Facts) -> Verdict | None:
    if page.http_status in {404, 410}:
        return Verdict(
            "not_found",
            BlockInfo(
                kind=f"http_{page.http_status}",
                evidence=f"HTTP {page.http_status}",
                suggestion="Check the URL or use an archive.",
            ),
        )
    return None


def _timed_verification(page: Facts) -> Verdict | None:
    # These checks inspect the captured DOM. Importing the detector stays browser-free.
    from hearth.engine.detect.verification_widget import timed_check  # noqa: PLC0415

    if (
        page.short
        and page.snapshot
        and page.http_status in {200, 403}
        and timed_check(page.snapshot, page.text)
    ):
        return _blocked(
            "verification_widget", "The page asks the visitor to complete a verification check."
        )
    return None


def _human_verification(page: Facts) -> Verdict | None:
    # A site's own check page, titled as a security measure and asking the visitor to verify
    # themselves; a marketplace served it to a signed-in browser as an ordinary 200 page
    # and it was returned as content (2026-11-23).
    verify_yourself = (
        _TITLE_PARTS.split(page.heading.strip())[0] == "security measure"
        and "please verify yourself" in page.text
    )
    # A check page whose title is the request itself ("Let's confirm you are human"); a
    # traffic-statistics site served it to the public reader as a 29-word 200 page that was
    # returned as content, while a person's browser got the page (2026-11-23).
    human_title = _HUMAN_TITLE.fullmatch(_TITLE_PARTS.split(page.heading.strip())[0]) is not None
    if page.short and (
        (page.button_prompt and page.http_status in {200, 403})
        or "prove your humanity" in page.text
        or verify_yourself
        or (human_title and page.units < 80)
        or (page.security_heading and "verify you are human" in page.text)
        or (
            page.security_heading
            and page.units < 80
            and _CHECK_RUNNING.search(page.text) is not None
        )
        or (
            "captcha" in page.dom
            and ("verify you are human" in page.text or "security check" in page.heading)
        )
        or standalone_verification(page.heading, page.text, rendered=page.rendered)
    ):
        evidence = (
            f'Visitor-check form: "{page.button_prompt}"'
            if page.button_prompt
            else "Human verification challenge with withheld content"
        )
        return _blocked("waf_generic", evidence)
    return None


def _proof_page(page: Facts) -> Verdict | None:
    # A check in the site's own words, served as an ordinary page after two reloads and
    # returned as content (2026-12-26).
    # The size test comes first, so that the tree of an ordinary page is not walked again.
    if page.http_status not in {None, 200, 202, 403} or page.units >= SHORT_UNITS:
        return None
    text = page.visible_text
    if page.snapshot:
        # A rendered read's visible text is one line; the request is one block of the screen.
        from hearth.engine.detect.verification_widget import screen_lines  # noqa: PLC0415

        text = "\n".join(screen_lines(page.snapshot.root))
    title = page.title.strip()
    named = only_asks_proof(title, _TITLE_PARTS.split(title), text)
    if named is None:
        return None
    said = f'The page asks "{" ".join(named.split())}" and only explains the check'
    return _blocked("waf_generic", said)


def _verification_notice(page: Facts) -> Verdict | None:
    from hearth.engine.detect.verification_widget import verification_notice  # noqa: PLC0415

    if (
        page.short
        and page.snapshot
        and page.http_status in {200, 403}
        and verification_notice(page.snapshot, page.text)
    ):
        return _blocked(
            "verification_widget", "The page asks the visitor to complete a verification check."
        )
    return None


def _region_restricted(page: Facts) -> Verdict | None:
    # The site sent the read to its own page for refused regions; read as ok, it looked like
    # an empty page. Nothing a person's window can pass: the region is the refusal.
    segment = region_restriction(page.requested_url, page.final_url, page.units)
    if segment is None:
        return None
    return Verdict(
        "blocked",
        BlockInfo(
            kind="region_restricted",
            evidence=(
                f'The request was redirected to "{segment}", the site\'s page for regions it '
                "refuses."
            ),
            suggestion="The site refuses this region. Do not retry; use another source.",
        ),
    )


def _plain_rate_limit(page: Facts) -> Verdict | None:
    if page.http_status == 429:
        return Verdict(
            "blocked", BlockInfo(kind="http_429", evidence="HTTP 429", suggestion=RATE_LIMIT_STEP)
        )
    return None


def _bare_401(page: Facts) -> Verdict | None:
    from hearth.engine.detect.unauthorized import REFUSAL, bare_401  # noqa: PLC0415

    if bare_401(
        page.http_status,
        page.headers,
        page.dom,
        sign_in=page.login,
        html=page.html_page,
        snapshot=page.snapshot,
    ):
        return Verdict("blocked", REFUSAL)
    return None


def _login_wall(page: Facts) -> Verdict | None:
    if page.http_status in {401, 999} or (page.short and page.login):
        return Verdict(
            "login_wall",
            BlockInfo(
                kind="login_required",
                evidence="Content needs an account",
                suggestion="Use an account-specific tool or your own browser.",
            ),
        )
    return None


def _consent_wall(page: Facts) -> Verdict | None:
    if page.consent_only or (
        page.consent_only is None
        and page.short
        and (
            "consent required" in page.heading
            or (
                "before you continue" in page.text
                and "consent" in page.text
                and "dialog" in page.dom
            )
        )
    ):
        return Verdict(
            "consent_wall",
            BlockInfo(
                kind="consent_required",
                evidence="Content is withheld pending consent",
                suggestion=_CONSENT,
            ),
        )
    return None


def _forbidden(page: Facts) -> Verdict | None:
    if page.http_status in {403, 406}:
        return _blocked("http_403", f"HTTP {page.http_status}")
    return None


def _refusal_page(page: Facts) -> Verdict | None:
    # A refusal served as an ordinary page: three shop pages answered 200 with "Access
    # Denied" and 12 words (2026-12-24).
    if page.http_status not in {None, 200, 202}:
        return None
    title = page.title.strip()
    named = only_refuses(title, _TITLE_PARTS.split(title), page.visible_text)
    if named is None:
        return None
    served = f"HTTP {page.http_status}" if page.http_status else "no HTTP status"
    said = f'The page says "{" ".join(named.split())}" and nothing else ({served})'
    return _blocked("refusal_page", said)


def _home_redirect(page: Facts) -> Verdict | None:
    if not page.requested_url:
        return None
    if home_landing(page.requested_url, page.final_url):
        return Verdict(
            "not_found",
            BlockInfo(
                kind="home_redirect",
                evidence=(
                    f"The requested page redirected to the site's home page ({page.final_url})."
                ),
                suggestion="Check the product or page link.",
            ),
        )
    lost = (
        lost_document(page.requested_url, page.final_url, page.text, page.dom)
        if page.html_page
        else None
    )
    return Verdict("not_found", lost) if lost else None


def _error_redirect(page: Facts) -> Verdict | None:
    landed = (page.http_status is None or page.http_status < 400) and error_landing(
        page.requested_url,
        page.final_url,
        page.heading,
        page.content.lower() or page.text,
        page.units if page.content_units_read is None else page.content_units_read,
    )
    if landed:
        return Verdict(
            "not_found",
            BlockInfo(
                kind="error_redirect",
                evidence=f"The requested page redirected to {landed} ({page.final_url}).",
                suggestion="Check the URL or use an archive.",
            ),
        )
    return None


def _http_error(page: Facts) -> Verdict | None:
    # A format/method refusal on the optional public HTTP probe still gets a browser read.
    # Its first check has only headers. Its HTML check has visible markup but no measured
    # extraction. Typed resources and finished rendered readings keep the actual status.
    html = page.headers.get("content-type", "").partition(";")[0].strip() == "text/html"
    provisional = (
        page.http_status in {400, 405, 415}
        and page.content_units_read is None
        and (
            (not page.rendered and not page.requested_url and (not page.visible_text or html))
            or (page.rendered and page.requested_url and html and not page.content)
        )
    )
    if page.http_status is not None and page.http_status >= 400 and not provisional:
        # A complete article can accompany a server error. Count main text when available,
        # so a long navigation menu cannot turn a short outage notice into an article.
        if (
            page.http_status >= 500
            and not page.short
            and (page.content_units_read is None or page.content_units_read >= SUBSTANTIAL_UNITS)
        ):
            return Verdict(warnings=(f"http_{page.http_status}_with_content",))
        shown = " ".join((page.content or page.visible_text).split())
        evidence = f"HTTP {page.http_status}"
        if (
            shown
            and len(shown) <= 300
            and (page.rendered or page.headers.get("content-type", "").startswith("text/plain"))
        ):
            evidence += ": " + json.dumps(shown, ensure_ascii=False)
        return Verdict(
            "error",
            BlockInfo(
                kind="http_error",
                evidence=evidence,
                suggestion="Try later if the site recovers."
                if page.http_status >= 500
                else "Check the site's response and the request.",
            ),
        )
    return None


Rule = Callable[[Facts], Verdict | None]
_BLOCKING: tuple[Rule, ...] = (
    _rate_limited,
    _cloudflare_challenge,
    _vendor_challenge,
    _check_product_page,
    _gone,
    _timed_verification,
    _human_verification,
    _verification_notice,
    _proof_page,
    # A login-looking path does not turn a plain rate limit into a sign-in request.
    _plain_rate_limit,
    _region_restricted,
    _bare_401,
    _login_wall,
    _consent_wall,
    _forbidden,
    _refusal_page,
    _home_redirect,
    # A redirect that ends in a server error keeps the error below.
    _error_redirect,
    _http_error,
)


def _warnings(page: Facts) -> Verdict:
    # Thinness depends on extracted content and type, not raw text (text/API exemptions).
    warnings: tuple[str, ...] = ()
    # Publishers can put their name inside the subscription prompt (news-verge-alphago).
    read = content_units(page.text) if page.content_units_read is None else page.content_units_read
    # Only a rendered page has a title and main content to judge; raw API or text bodies
    # are short for other reasons.
    if page.rendered and (message := _request_notice(page.content or page.visible_text, read)):
        return Verdict(
            "error",
            BlockInfo(
                kind="error_page",
                evidence=message,
                suggestion="Correct the request using the page's instructions.",
            ),
        )
    if page.rendered and (
        failure := _error_page(
            page.heading, page.text, read, page.http_status, page.content.lower(), page.short
        )
        or _not_rendered(page.visible_text, page.content, read)
        or _needs_script(page.content or page.visible_text, read)
    ):
        return failure
    if (
        read < TEASER_UNITS
        and (
            (page.snapshot is None and "paywall" in page.dom)
            or "subscription to read" in page.text
            or re.search(r"\bsubscribe\b[^.!?]{0,80}\bto\s+continue\s+reading\b", page.text)
        )
    ) or (
        page.snapshot is not None
        and (subscription_preview(page.snapshot, read) or login_preview(page.snapshot, read))
    ):
        warnings += ("possible_paywall",)
    if page.requested_url and _listing_redirect(page.requested_url, page.final_url, page.heading):
        warnings += (_LISTING_WARNING,)
    return Verdict(warnings=warnings)


def detect(  # noqa: PLR0913 - public detector signature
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
    consent_only: bool | None = None,
    requested_url: str = "",
    snapshot: "PageSnapshot | None" = None,
) -> Verdict:
    """Return the first matching verdict, or inspect the rendered content and its warnings."""
    page = Facts(
        http_status, headers, final_url, title, visible_text, markers, content_units_read,
        rendered=rendered, content=content, button_prompt=button_prompt,
        consent_only=consent_only, requested_url=requested_url, snapshot=snapshot,
    )  # fmt: skip
    for rule in _BLOCKING:
        if (verdict := rule(page)) is not None:
            return verdict
    return _warnings(page)


def browser_missing_step(platform: str) -> str:
    """What to do when hearth finds no browser; each system has a different way to get one."""
    if platform == "darwin":
        return "Install Google Chrome in /Applications, then retry the read."
    if platform == "win32":
        return (
            "Install Google Chrome or Microsoft Edge, or install Playwright Chromium with the "
            "command shown by hearth doctor, then retry the read."
        )
    return (
        "Install Google Chrome, or the chromium package of your distribution (not Ubuntu's, "
        "which is a snap), or set browser.chrome_app to one that is installed elsewhere, then "
        "retry the read."
    )


def _chromium_missing_step(platform: str) -> str:
    if platform == "linux":
        return browser_missing_step(platform)
    return "Install Playwright Chromium with the command shown by hearth doctor."


def driver_failed_step(platform: str) -> str:
    if platform == "linux":
        return (
            "Install the libatomic library (Debian and Ubuntu: sudo apt install libatomic1; "
            "Fedora: sudo dnf install libatomic), then retry the read."
        )
    return "Run hearth doctor. If its Chrome line fails too, install hearth again."


# A refusal inside hearth is not the user's network problem (2026-11-30: Chrome's own block
# of an http fallback answered "Check the URL and network connection").
REFUSAL_STEPS = {
    "browser_closed": "Retry the page in a new read.",
    "browser_missing": browser_missing_step(sys.platform),
    "browser_config": "Set browser.chrome_app to an installed Chrome in Hearth config.toml.",
    "chromium_missing": _chromium_missing_step(sys.platform),
    "browser_sandbox": (
        "Chrome shields the computer from web pages with a sandbox, and this system refused it. "
        "On Ubuntu, install Google Chrome: the system allows it there. As root or in a container, "
        "follow https://github.com/yyatsiuk/hearth/blob/main/docs/LINUX.md#containers-and-root."
    ),
    "browser_driver": driver_failed_step(sys.platform),
    "script_error": (
        "A script failed while hearth was reading the page. Open it in your browser "
        "or use another source."
    ),
    "page_reloading": (
        "The page replaced itself each time it was read. Open it in your browser or use "
        "another source."
    ),
    "browser_refused": (
        "Chrome inside hearth refused this read; it is not the site's answer or a network "
        "fault. Do not retry; tell the user, and open the address in the user's own browser."
    ),
    "policy_refused": (
        "hearth's own host policy refused this address or the page it redirected to (see "
        "Evidence); it is not a network fault. The policy in hearth's config.toml decides it."
    ),
}
