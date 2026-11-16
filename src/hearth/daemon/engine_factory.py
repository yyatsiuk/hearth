"""The sole service-layer import of the engine, deferred until daemon startup."""

import importlib
import os
from collections.abc import Callable
from typing import cast

from hearth.config import Settings
from hearth.ports import DocumentCache, Gatekeeper, ScrapeEngine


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
    return factory(settings=settings, cache=cache, gate=gate)
