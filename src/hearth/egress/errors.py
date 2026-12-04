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


def network_kind(message: str) -> str:
    # Browser discovery and headless launch can fail before Chrome makes a request.
    if message.startswith("Chrome not found;"):
        return "browser_missing"
    if message.startswith("Chrome override ") and message.endswith(
        " is not a usable app or executable"
    ):
        return "browser_config"
    if message.startswith("BrowserType.launch: Executable doesn't exist at "):
        return "chromium_missing"
    # Playwright prefixes an exception from evaluated JavaScript with the operation.
    if message.startswith("Reader evaluation: ") or re.match(
        r"^(?:Page|Frame|Locator|JSHandle|ElementHandle)\.evaluate(?:_handle|_all)?: "
        r"(?:[A-Za-z]*Error|DOMException):",
        message,
    ):
        return "script_error"
    message = message.lower()
    for kind, signals in [
        ("browser_closed", (BROWSER_CLOSED.lower(),)),
        ("browser_refused", ("browser_refused", "err_blocked_by_client")),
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
