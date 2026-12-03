"""The widget markers in `identity.toml`, read once.

`generic` marks account widgets, `places` the store and location widgets, and `options` the
words that turn a delivery marker into an offer ("Ship to Home"). The connected-browser identity
pass uses `generic` and `places`; the reader's own-place pass (engine/extract/place/own.py) uses
`places` on every route.
"""

import tomllib
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class GenericMarkers(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    generic: tuple[str, ...]
    places: tuple[str, ...]
    options: tuple[str, ...]


@cache
def generic_markers() -> GenericMarkers:
    raw = Path(__file__).with_name("identity.toml").read_text(encoding="utf-8")
    return GenericMarkers.model_validate(tomllib.loads(raw))
