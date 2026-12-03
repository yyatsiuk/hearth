"""Failures shared by public endpoint readers and their dispatcher."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.engine.direct.client import RawResource


class AdapterEndpointError(ValueError):
    """Keep the endpoint response available to classify without a misleading fallback."""

    def __init__(self, resource: RawResource, *, quota: str | None = None) -> None:
        super().__init__(quota or f"Adapter endpoint returned HTTP {resource.status}")
        self.quota = quota
        self.resource = resource
