"""Optional document restrictions on an existing grant in the connected profile."""

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

CHECK_LIMIT_STEP = "Add [[connected_read_limits]] or [[connected_product_pages]] for this origin."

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


# Match raw links before URL normalization can collapse dot segments. Only the ID
# becomes part of a document request. Catalog slugs and variant selectors are disposable.
_SLUG = r"[A-Za-z0-9][A-Za-z0-9_-]*"
_AMAZON = re.compile(rf"/(?:(?:{_SLUG}/)?dp|gp/product)/([A-Z0-9]{{10}})(?:/ref=[A-Za-z0-9_-]+)?/?")
_WALMART = re.compile(rf"/ip/(?:{_SLUG}/)?([0-9]{{1,20}})/?")


class ConnectedProductPages(_OriginLimit):
    layout: Literal["amazon", "walmart"]

    def target(self, url: str) -> str | None:
        """Map a requested product link to the only URL sent to Chrome."""
        if len(url) > 8192 or not url.startswith(self.origin + "/") or "#" in url:
            return None
        path, sep, query = url[len(self.origin) :].partition("?")
        amazon = self.layout == "amazon"
        if sep:
            selectors = query.split("&")
            if amazon:
                if not all(re.fullmatch(r"(?:th|psc)=[01]", item) for item in selectors):
                    return None
                if len({item.split("=")[0] for item in selectors}) != len(selectors):
                    return None
            elif query != "classType=VARIANT":
                return None
        match = (_AMAZON if amazon else _WALMART).fullmatch(path)
        return self.origin + ("/dp/" if amazon else "/ip/") + match[1] if match else None

    def permits(self, url: str) -> bool:
        """A redirect or a final document must itself be a product link of the shop.

        Not the bare link only: Amazon lands a read of `/dp/ID` on `/dp/ID?th=1` (hearth's
        public read of 2026-11-20), and a bare-only rule would refuse every such read.
        """
        return self.target(url) is not None


type SiteLimit = ConnectedReadLimit | ConnectedProductPages
