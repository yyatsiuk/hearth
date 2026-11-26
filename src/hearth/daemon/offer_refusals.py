"""Publishers that refused a car read recently in this daemon, so later calls do not ask."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from weakref import WeakKeyDictionary

from hearth.cars.source_reads import REMEMBERED_REFUSAL
from hearth.daemon.tool_support import current
from hearth.models import Document
from hearth.policy import PolicyGate

# The same window the daemon keeps an origin that refused both readers (recent_checks.py).
_TTL_S = 10 * 60
_MAX_PUBLISHERS = 256


@dataclass(frozen=True, slots=True)
class _Refusal:
    when: float
    doc: Document


def _age(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "less than a minute"
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


class PublisherRefusals:
    def __init__(self) -> None:
        self._seen: OrderedDict[str, _Refusal] = OrderedDict()

    def answer(self, url: str, keys: tuple[str, ...]) -> Document | None:
        """The remembered refusal for any of these keys, without asking the publisher."""
        now = asyncio.get_running_loop().time()
        for key in keys:
            refusal = self._seen.get(key)
            if refusal is None:
                continue
            if now - refusal.when >= _TTL_S:
                del self._seen[key]
                continue
            text = f"Refused {_age(now - refusal.when)} ago, not asked again."
            return Document(
                url=url,
                final_url=url,
                status="blocked",
                http_status=refusal.doc.http_status,
                error=text,
                meta={REMEMBERED_REFUSAL: text},
                fetched_at=refusal.doc.fetched_at,
            )
        return None

    def remember(self, keys: tuple[str, ...], doc: Document) -> None:
        now = asyncio.get_running_loop().time()
        for key in keys:
            self._seen[key] = _Refusal(now, doc)
            self._seen.move_to_end(key)
        while len(self._seen) > _MAX_PUBLISHERS:
            self._seen.popitem(last=False)


# Keyed like recent_checks: dropping a daemon drops its records with it.
_by_gate: WeakKeyDictionary[PolicyGate, PublisherRefusals] = WeakKeyDictionary()


def daemon_refusals() -> PublisherRefusals:
    """The running daemon's record. A read outside a daemon call keeps its own."""
    call = current.get(None)
    gate = call.reads.service.gate if call is not None else None
    # As the router does for recent checks: without a daemon's gate, keep a call-local record.
    if not isinstance(gate, PolicyGate):
        return PublisherRefusals()
    if (refusals := _by_gate.get(gate)) is None:
        refusals = _by_gate[gate] = PublisherRefusals()
    return refusals
