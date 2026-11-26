"""Short-lived records of origins that refused both readers in this daemon."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from weakref import WeakKeyDictionary

from hearth.connected_browser.origins import normalize_origin
from hearth.engine.checks import unlock_command
from hearth.engine.page_completeness import INCOMPLETE
from hearth.models import BlockInfo, Diagnostics, Document
from hearth.policy import PolicyGate

_TTL_S = 10 * 60
_MAX_ORIGINS = 256


@dataclass(frozen=True, slots=True)
class RecentCheck:
    when: float
    checked_at: datetime
    url: str
    block: BlockInfo
    http_status: int | None

    def answer(self, url: str, copy: Document | None = None) -> Document:
        minutes = int((asyncio.get_running_loop().time() - self.when) // 60)
        age = (
            "less than a minute"
            if minutes < 1
            else f"{minutes} minute{'s' if minutes != 1 else ''}"
        )
        step = (
            f"Both readers met a check here {age} ago. Ask the user to open the page once "
            f"in Chrome or run `{unlock_command(url)}`, then try a fresh read."
        )
        if copy is not None:
            diagnostics = copy.diagnostics
            return copy.model_copy(
                update={
                    "diagnostics": diagnostics.model_copy(
                        update={"warnings": (*diagnostics.warnings, step)}
                    )
                }
            )
        evidence = (
            self.block.evidence if url == self.url else f"The public reader met {self.block.kind}."
        )
        return Document(
            url=url,
            final_url=url,
            status="blocked",
            block=BlockInfo(kind=self.block.kind, evidence=evidence, suggestion=step),
            diagnostics=Diagnostics(attempts=0),
            http_status=self.http_status,
            fetched_at=self.checked_at,
        )


class RecentChecks:
    def __init__(self) -> None:
        self._origins: OrderedDict[str, RecentCheck] = OrderedDict()

    def get(self, url: str) -> RecentCheck | None:
        origin = _origin(url)
        recent = self._origins.get(origin)
        if recent is not None and asyncio.get_running_loop().time() - recent.when >= _TTL_S:
            del self._origins[origin]
            return None
        return recent

    def remember(self, url: str, public: Document) -> None:
        origin = _origin(url)
        if (
            not origin
            or _origin(public.final_url) != origin
            or public.status != "blocked"
            or public.block is None
        ):
            return
        self._origins[origin] = RecentCheck(
            asyncio.get_running_loop().time(),
            datetime.now(UTC),
            url,
            public.block,
            public.http_status,
        )
        self._origins.move_to_end(origin)
        if len(self._origins) > _MAX_ORIGINS:
            self._origins.popitem(last=False)

    def clear_on_success(self, document: Document) -> None:
        if (
            document.ok
            and not document.cached
            and not document.meta.get("read_instead")
            and document.tier != "fallback"
            and not any(w.startswith(INCOMPLETE) for w in document.diagnostics.warnings)
        ):
            self._origins.pop(_origin(document.final_url), None)


def _origin(url: str) -> str:
    try:
        return normalize_origin(url)
    except ValueError:
        return ""


# The daemon's public engine and connected reader share its gate. Dropping the daemon drops
# the records with it, including when several daemon instances are used in one process.
_by_gate: WeakKeyDictionary[PolicyGate, RecentChecks] = WeakKeyDictionary()


def recent_checks(gate: PolicyGate) -> RecentChecks:
    if (checks := _by_gate.get(gate)) is None:
        checks = _by_gate[gate] = RecentChecks()
    return checks
