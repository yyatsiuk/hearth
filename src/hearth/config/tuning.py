"""Forward-compatible options for local timing and result-count tuning."""

import logging
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, ConfigDict, PrivateAttr

logger = logging.getLogger(__name__)


class TuningSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    _unknown: tuple[str, ...] = PrivateAttr(default=())

    def __init__(self, **data: Any) -> None:
        super().__init__(**data)
        self._unknown = tuple(sorted(data.keys() - type(self).model_fields.keys()))

    def warnings(self, table: str) -> tuple[str, ...]:
        # TOML quoted keys can contain newlines. Never interpolate an option's value.
        return tuple(f"Ignored unknown key {key!a} in [{table}]" for key in self._unknown)


@lru_cache(maxsize=256)
def log_once(warning: str) -> None:
    logger.warning({"operation": "config", "status": "warning", "detail": "Unknown tuning option"})
