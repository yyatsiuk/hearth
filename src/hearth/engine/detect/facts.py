"""Inputs and shared observations for one detector invocation."""

import re
from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass, field
from functools import cached_property
from types import MappingProxyType
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.engine.content import content_units

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import PageSnapshot

_SUBSTANTIAL_UNITS = 350
# A site's own check page by its title: the detector's English and Chinese names and a
# Polish shop's JDM Shield proof-of-work check ("Weryfikacja bezpieczeństwa · JDM Shield",
# 2026-11-30). Shared with the settle sampler, which waits on such a page as on any check.
SECURITY_TITLE = (
    "(?:\u5b89\u5168\u9a8c\u8bc1|security check|security verification"
    "|weryfikacja bezpiecze\u0144stwa)(?:\\s*[-|\u00b7\u2022\u2013\u2014].*)?"
)


@dataclass(frozen=True)
class _Facts:
    http_status: int | None
    headers: Mapping[str, str]
    final_url: str
    title: str
    visible_text: str
    markers: str
    content_units_read: int | None
    _: KW_ONLY
    rendered: bool
    content: str
    button_prompt: str | None
    consent_only: bool | None
    requested_url: str
    snapshot: "PageSnapshot | None"

    rate_headers: Mapping[str, str] = field(init=False)
    limited: bool = field(init=False)
    html_page: bool = field(init=False)

    def __post_init__(self) -> None:
        headers = {k.lower(): v.lower() for k, v in self.headers.items()}
        rate_headers = {
            key: value
            for key, value in headers.items()
            if key.startswith(("x-ratelimit-", "ratelimit-", "x-rate-limit-"))
            or key == "retry-after"
        }
        exhausted = any(
            key.endswith("remaining") and value.strip() == "0"
            for key, value in rate_headers.items()
        )
        limited = exhausted or "retry-after" in rate_headers or self.http_status == 429
        object.__setattr__(self, "headers", MappingProxyType(headers))
        object.__setattr__(self, "rate_headers", MappingProxyType(rate_headers))
        object.__setattr__(self, "limited", limited)
        object.__setattr__(
            self,
            "html_page",
            self.rendered or headers.get("content-type", "").startswith("text/html"),
        )

    # A rate limit can be decided from the headers alone. Scan the page only on demand.
    @cached_property
    def text(self) -> str:
        return self.visible_text.lower()

    @cached_property
    def heading(self) -> str:
        return self.title.lower()

    @cached_property
    def dom(self) -> str:
        return self.markers.lower()

    @cached_property
    def units(self) -> int:
        return content_units(self.text)

    @cached_property
    def short(self) -> bool:
        return self.units < _SUBSTANTIAL_UNITS

    @cached_property
    def security_heading(self) -> bool:
        return re.fullmatch(SECURITY_TITLE, self.heading.strip()) is not None

    @cached_property
    def login(self) -> bool:
        # Earlier checks can decide without parsing the URL, even when it is malformed.
        login = self.heading.startswith(("sign in", "log in", "login")) or any(
            p in urlsplit(self.final_url).path.lower()
            for p in ("/login", "/signin", "/authwall", "-signin", "/sign-in")
        )
        # protected-zhihu-question: a security title plus an explicit login gate, even at HTTP 200.
        return login or (self.security_heading and "请您登录后查看更多" in self.text)
