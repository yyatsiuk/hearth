"""Safe failures for a required egress route."""

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal


class OriginRefused(ConnectionError):
    """The admitted direct destination refused or reset the socket."""

    def __init__(self, reason: Literal["refused", "reset"]) -> None:
        self.kind = f"connection_{reason}"
        super().__init__(f"Connection {reason} by the origin")


def origin_refusal(error: BaseException) -> OriginRefused | None:
    while error is not None:
        if isinstance(error, OriginRefused):
            return error
        if isinstance(error, ConnectionResetError):
            return OriginRefused("reset")
        if isinstance(error, ConnectionRefusedError):
            return OriginRefused("refused")
        if error.__cause__ is None:
            break
        error = error.__cause__
    return None


class EgressUnavailable(ConnectionError):
    def __init__(self, route: str) -> None:
        self.route = route if re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", route) else "configured"
        self.diagnostics: dict[str, str | int] = {}
        super().__init__(f"egress_unavailable: route '{self.route}' is unavailable")


@contextmanager
def reader_phase(name: str, original_block: str | None = None) -> Iterator[None]:
    """Attach only fixed labels and durations; a route error may surface after cleanup."""
    started = time.monotonic()
    try:
        yield
    except EgressUnavailable as error:
        error.diagnostics.update(
            reader_phase=name, phase_ms=int((time.monotonic() - started) * 1000)
        )
        if original_block:
            error.diagnostics["original_block"] = original_block
        raise


# Playwright's dispatcher has lost the page GUID, or Chromium no longer has the
# attached session named by Target.detachFromTarget. Other protocol errors stand.
def browser_target_gone(message: str) -> bool:
    first = message.partition("\n")[0].lower()
    if "net::err_" in first:
        return False
    diagnostic = first.partition(": ")[2] or first
    return (
        diagnostic.startswith(
            (
                "target page, context or browser has been closed",
                "page has been closed",
                "pipe has been closed",
                "webview has been closed",
            )
        )
        or diagnostic.startswith("session already detached. most likely the page has been closed")
        or diagnostic.startswith(
            ("page crashed", "target crashed", "navigation failed because page crashed")
        )
        or first.startswith("browsercontext.new_cdp_session: page: no object with guid page@")
        or first
        == "cdpsession.detach: protocol error (target.detachfromtarget): no session with given id"
    )


BROWSER_CLOSED = "The browser tab or its session closed again during the retry."
PAGE_RELOADING = "The page kept reloading while it was read"
SANDBOX_REFUSED = "The system refused Chrome its sandbox"
DRIVER_FAILED = "Playwright's driver did not start"


def browser_start_failure(error: Exception) -> str | None:
    """What kept the browser from starting on this machine, or None for any other failure.

    Playwright reports the first as a closed page, which a retry would be right for, and the
    second as a bare Exception.
    """
    message = str(error)
    if (
        "Chromium sandboxing failed" in message  # Playwright's words for "No usable sandbox"
        or "No usable sandbox" in message
        or "without --no-sandbox is not supported" in message  # started as root
    ):
        return SANDBOX_REFUSED
    if message == "Connection closed while reading from the driver":
        return DRIVER_FAILED
    return None


def _start_kind(message: str) -> str | None:
    """Browser discovery and launch can fail before Chrome makes a request."""
    if message.startswith("Chrome not found;"):
        return "browser_missing"
    if message.startswith("Chrome override ") and message.endswith(
        " is not a usable app or executable"
    ):
        return "browser_config"
    if message.startswith("BrowserType.launch: Executable doesn't exist at "):
        return "chromium_missing"
    return {SANDBOX_REFUSED: "browser_sandbox", DRIVER_FAILED: "browser_driver"}.get(message)


def network_kind(message: str) -> str:
    if kind := _start_kind(message):
        return kind
    if message.startswith(PAGE_RELOADING):
        return "page_reloading"
    # Playwright prefixes an exception from evaluated JavaScript with the operation.
    if message.startswith("Reader evaluation: ") or re.match(
        r"^(?:Page|Frame|Locator|JSHandle|ElementHandle)\.evaluate(?:_handle|_all)?: "
        r"(?:[A-Za-z]*Error|DOMException):",
        message,
    ):
        return "script_error"
    # The address is never evidence: a host or path that contains "ssl" or "timeout" says
    # nothing about the failure. Playwright quotes it after "at" and again in its call log.
    message = _ADDRESS.sub(" ", message)
    if code := _CHROME_CODE.search(message.partition("\n")[0]):
        return _chrome_kind(code[1])
    message = message.lower()
    tls = bool(_TLS_WORD.search(message)) or "certificate" in message or "cert_" in message
    for kind, found in [
        ("browser_closed", BROWSER_CLOSED.lower() in message),
        ("browser_refused", "browser_refused" in message or "err_blocked_by_client" in message),
        ("egress_unavailable", "egress_unavailable" in message),
        ("private_address", "private_address" in message or "private or non-public" in message),
        ("timeout", "timeout" in message or "timed out" in message),
        ("dns", any(s in message for s in ("name_not_resolved", "name or service", "nodename"))),
        ("tls", tls),
        ("refused", "refused" in message or "connection reset" in message),
    ]:
        if found:
            return kind
    return "network"


# Chrome words a failure `net::ERR_<CODE>`; the code is the whole evidence (egress/browser_errors.py
# lists them).
_CHROME_CODE = re.compile(r"net::ERR_([A-Z][A-Z_0-9]*)")
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")
_TLS_WORD = re.compile(r"(?<![a-z])(?:ssl|tls)")
_CHROME_KINDS = (
    ("browser_refused", ("BLOCKED_BY_CLIENT",)),
    ("timeout", ("TIMED_OUT", "TIMEOUT")),
    ("dns", ("NAME_NOT_RESOLVED", "NAME_RESOLUTION_FAILED", "DNS_")),
    ("tls", ("SSL_", "CERT_", "BAD_SSL_", "TLS13_", "CERTIFICATE_TRANSPARENCY")),
    ("refused", ("CONNECTION_REFUSED", "CONNECTION_RESET")),
)


def _chrome_kind(code: str) -> str:
    for kind, markers in _CHROME_KINDS:
        if any(marker in code for marker in markers):
            return kind
    return "network"
