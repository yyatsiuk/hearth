"""The sole service-layer import of the engine, deferred until daemon startup."""

import importlib
import os
from collections.abc import Callable
from typing import cast

from hearth.config import Settings
from hearth.ports import DocumentCache, Gatekeeper, ScrapeEngine

_PAGE_CORE = "hearth.engine.core"


def create_engine(settings: Settings, *, cache: DocumentCache, gate: Gatekeeper) -> ScrapeEngine:
    # HEARTH_ENGINE is an explicit, local test override; never accepted over the wire.
    target = os.environ.get("HEARTH_ENGINE", "hearth.engine:Engine")
    module, separator, name = target.partition(":")
    if not separator or not name:
        raise RuntimeError("HEARTH_ENGINE must name module:Class")
    try:
        factory = cast(Callable[..., ScrapeEngine], getattr(importlib.import_module(module), name))
    except (ImportError, AttributeError) as exc:
        raise RuntimeError(
            f"Engine {target} is unavailable; "
            "HEARTH_ENGINE=tests.support.http_engine:HttpEngine is only for service checks."
        ) from exc
    # The page read of the whole daemon: Python's, or Rust's with Python behind it.
    importlib.import_module(_PAGE_CORE).use(settings.reading.core)
    return factory(settings=settings, cache=cache, gate=gate)


def page_counts() -> dict[str, int]:
    """What became of the pages of the Rust read (`hearth stats`)."""
    counts: dict[str, int] = importlib.import_module(_PAGE_CORE).counts()
    return counts
