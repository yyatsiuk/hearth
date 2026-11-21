"""Optional document restrictions on an existing grant in the connected profile."""

import re
from abc import ABC, abstractmethod
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hearth.connected_browser.catalog import product_target, search_target, shop_layout

CHECK_LIMIT_STEP = (
    "Add [[connected_read_limits]], [[connected_product_pages]] or [[connected_shops]] "
    "for this origin."
)

# Literal segments only. Browsers, proxies, SPAs and servers can interpret escaped
# separators, matrix parameters, queries and fragments as a different route.
_PATH = re.compile(r"(?:/[A-Za-z0-9_~.-]+)+/?")


def _literal_path(path: str) -> bool:
    return bool(_PATH.fullmatch(path)) and not {".", ".."}.intersection(path.split("/"))


class _OriginLimit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    origin: str
    automatic_reads_per_hour: int = Field(default=30, ge=0, le=1000, strict=True)

    @field_validator("origin")
    @classmethod
    def exact_origin(cls, value: str) -> str:
        # The URL normalizer imports the policy gate which imports Settings.
        from hearth.connected_browser.origins import normalize_origin  # noqa: PLC0415

        if normalize_origin(value) != value:
            raise ValueError("Use an exact canonical HTTP(S) origin without a path")
        return value


class ConnectedReadLimit(_OriginLimit):
    path_prefixes: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("path_prefixes")
    @classmethod
    def literal_prefixes(cls, values: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if values is None:
            return None
        if not all(len(path) <= 2048 and _literal_path(path) for path in values):
            raise ValueError("Use absolute paths with literal segments, such as /products")
        return tuple(dict.fromkeys(path.rstrip("/") for path in values))

    def permits(self, url: str) -> bool:
        if self.path_prefixes is None:
            return True
        parsed = urlsplit(url)
        return (
            not parsed.query
            and not parsed.fragment
            and _literal_path(parsed.path)
            and any(parsed.path == p or parsed.path.startswith(p + "/") for p in self.path_prefixes)
        )


class ProductPages(_OriginLimit, ABC):
    @property
    @abstractmethod
    def layout_name(self) -> str: ...

    def target(self, url: str) -> str | None:
        return product_target(self.origin, self.layout_name, url)

    def permits(self, url: str) -> bool:
        return self.target(url) is not None


class ConnectedProductPages(ProductPages):
    # Old MCP sessions validate this table locally. Keep exactly its original vocabulary.
    layout: Literal["amazon", "walmart"]

    @property
    def layout_name(self) -> str:
        return self.layout


class ConnectedShop(ProductPages):
    def target(self, url: str) -> str | None:
        return super().target(url) or search_target(self.origin, self.layout_name, url)

    @field_validator("origin")
    @classmethod
    def reviewed_shop(cls, value: str) -> str:
        if shop_layout(value) is None:
            raise ValueError("Use an exact HTTPS origin in the built-in shop catalog")
        return value

    @property
    def layout_name(self) -> str:
        layout = shop_layout(self.origin)
        assert layout is not None  # validated above
        return layout


type SiteLimit = ConnectedReadLimit | ProductPages
