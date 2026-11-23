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
