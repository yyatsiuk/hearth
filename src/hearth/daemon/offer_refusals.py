"""Publishers that refused a car read recently in this daemon, so later calls do not ask."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from weakref import WeakKeyDictionary

from hearth.config import paths
from hearth.daemon.offer_refusal_horizon import HORIZON, RefusalHorizon
from hearth.daemon.tool_support import current
from hearth.models import Document
from hearth.offers.cars.source_reads import REMEMBERED_REFUSAL
from hearth.policy.gate import PolicyGate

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


def _held(url: str, until: datetime) -> Document:
    text = f"Refuses automated reads; not asked until {until:%Y-%m-%d %H:%M} UTC."
    meta = {REMEMBERED_REFUSAL: text}
    # Dated by the refusal that started the hold, as the ten-minute memory dates its answer.
    return Document(
        url=url, final_url=url, status="blocked", error=text, meta=meta, fetched_at=until - HORIZON
    )


class PublisherRefusals:
    def __init__(self, horizon: RefusalHorizon | None = None) -> None:
        self._seen: OrderedDict[str, _Refusal] = OrderedDict()
        # Three refusals in a row hold a publisher for a day (offer_refusal_horizon.py).
        self._horizon = horizon or RefusalHorizon(None)

    def answer(self, url: str, keys: tuple[str, ...]) -> Document | None:
        """The remembered refusal for any of these keys, without asking the publisher."""
        if until := self._horizon.until(keys, datetime.now(UTC)):
            return _held(url, until)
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
        self._horizon.record(keys, refused=True, now=datetime.now(UTC))

    def answered(self, keys: tuple[str, ...]) -> None:
        """A read the publisher answered starts its refusal count over."""
        self._horizon.record(keys, refused=False, now=datetime.now(UTC))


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
        horizon = RefusalHorizon(paths().home / "car-refusals.json")
        refusals = _by_gate[gate] = PublisherRefusals(horizon)
    return refusals
