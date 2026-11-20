"""Safe failures for a required egress route."""

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager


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
