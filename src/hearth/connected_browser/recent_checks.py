"""Short-lived records of failed public recovery and connected checks in this daemon."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from weakref import WeakKeyDictionary

from hearth.connected_browser.origins import normalize_origin
from hearth.egress.context import current_trace
from hearth.engine.detect.checks import unlock_command
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.ladder.signed_in import after_check
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions, Tier
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import RECOVERY_RATE_LIMIT_STEP, HostCooldown, recovery_evidence
from hearth.policy.throttle import retry_after_seconds
from hearth.ports import Gatekeeper

_TTL_S = 10 * 60
_MAX_CHECKS = 256


@dataclass(frozen=True, slots=True)
class RecoveryScope:
    route: str
    partition: str
    fallback: bool
    browser_http: bool
    connected: bool
    wait_for: str | None

    @classmethod
    def for_read(cls, options: ScrapeOptions) -> "RecoveryScope":
        trace = current_trace.get()
        return cls(
            trace.primary if trace else "direct",
            trace.partition if trace else "",
            bool(options.fallback),
            bool(options.browser_http),
            after_check.get() is not None,
            options.wait_for,
        )


@dataclass(frozen=True, slots=True)
class RecoveryFailure:
    final_url: str
    retry_s: float
    tier: Tier
    retry_after: str
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RecentCheck:
    when: float
    checked_at: datetime
    url: str
    block: BlockInfo
    http_status: int | None
    recovery: RecoveryFailure | None = None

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

    def recovery_answer(
        self, url: str, age: int, pause: HostCooldown | None, refused: Document | None = None
    ) -> Document:
        failure = self.recovery
        assert failure is not None
        same = self.url == url
        # A host pause can cover an unvisited sibling. Never attribute the old page's
        # text or status to the new address.
        if same:
            evidence = self.block.evidence
        elif self.block.kind == "rate_limited":
            evidence = "Recovery received a rate limit"
        else:
            evidence = f"The earlier result was {self.block.kind}"
        block = self.block
        step = block.suggestion.replace(unlock_command(self.url), unlock_command(url))
        if refused is not None:
            assert refused.block is not None
            block = refused.block
            evidence = f"{block.evidence.rstrip('. ')}. {evidence}"
            step = block.suggestion
        elif pause is not None and self.block.kind != "rate_limited":
            # A later ordinary read can be the source of the active server pause.
            step = RECOVERY_RATE_LIMIT_STEP
        if pause is None:
            evidence = recovery_evidence(evidence, age, sibling=not same)
            if 0 < failure.retry_s <= age:
                evidence += " The reported pause has ended."
                if refused is None and step == RECOVERY_RATE_LIMIT_STEP:
                    step = "Use another source or read the page now."
            step += " A scrape with fresh=true asks the site again."
        block = block.model_copy(update={"evidence": evidence, "suggestion": step})
        document = (
            refused.model_copy(update={"block": block})
            if refused is not None
            else Document(
                url=url,
                final_url=failure.final_url if same else url,
                status="blocked",
                cached=True,
                tier=failure.tier,
                http_status=self.http_status if same else None,
                block=block,
                # Positive values described the original response. The scheduler supplies the
                # current reset above; only an explicit zero is still meaningful verbatim.
                meta={"retry_after": "0"} if same and failure.retry_after.strip() == "0" else {},
                diagnostics=Diagnostics(attempts=0, warnings=failure.warnings),
                fetched_at=self.checked_at,
            )
        )
        return (
            pause.describe_recovery(document, sibling=not same, checked_at=self.checked_at)
            if pause is not None
            else document
        )


class RecentChecks:
    def __init__(self) -> None:
        # A connected check has no public-recovery scope. All scopes share the bound.
        self._records: OrderedDict[tuple[str, RecoveryScope | None, str], RecentCheck | None] = (
            OrderedDict()
        )

    def get(self, url: str) -> RecentCheck | None:
        key = (_origin(url), None, "")
        recent = self._records.get(key)
        if recent is not None and asyncio.get_running_loop().time() - recent.when >= _TTL_S:
            del self._records[key]
            return None
        return recent

    def recorded_recovery(self, url: str) -> bool:
        """This daemon saw the refusal, even if a later success has since cleared it."""
        origin = _origin(url)
        return any(site == origin and scope is not None for site, scope, _ in self._records)

    def failed_recovery(
        self, url: str, options: ScrapeOptions, gate: Gatekeeper, *, refused: Document | None = None
    ) -> tuple[Document, datetime] | None:
        if not self._records:
            return None
        origin, scope = _origin(url), RecoveryScope.for_read(options)
        if refused is not None and _origin(refused.final_url) != origin:
            return None
        recent = self._records.get((origin, scope, url))
        address = url
        if refused is not None:
            address = refused.final_url
        elif recent is not None and recent.recovery:
            address = recent.recovery.final_url
        now = asyncio.get_running_loop().time()
        # Only a server pause can answer for an unvisited page. The ordinary reader
        # still waits out its own pacing when it asks that page.
        pause = (
            gate.cooldown_past(address, now, server_only=True)
            if isinstance(gate, PolicyGate)
            else None
        )
        if options.fresh and pause is None:
            return None

        def valid(record: RecentCheck | None) -> bool:
            if record is None or record.recovery is None:
                return False
            age = now - record.when
            if pause is not None:
                return age < max(_TTL_S, record.recovery.retry_s)
            return age < _TTL_S and (options.max_age_s is None or age <= options.max_age_s)

        # Several paths can have their own recovery receipt (fresh or concurrent reads).
        # A sibling's receipt saves recovery only after this address itself refuses.
        if not valid(recent):
            if refused is None and pause is None:
                return None
            recent = next(
                (
                    record
                    for (site, reader, _), record in reversed(self._records.items())
                    if site == origin and reader == scope and valid(record)
                ),
                None,
            )
        if recent is None:
            return None
        return recent.recovery_answer(
            url, int(now - recent.when), pause, refused
        ), recent.checked_at

    def remember(
        self, url: str, public: Document, *, recovery: ScrapeOptions | None = None
    ) -> None:
        origin = _origin(url)
        if (
            not origin
            or _origin(public.final_url) != origin
            or public.status != "blocked"
            or public.block is None
        ):
            return
        key = (
            (origin, RecoveryScope.for_read(recovery), url)
            if recovery is not None
            else (origin, None, "")
        )
        retry = public.meta.get("retry_after", "")
        failure = (
            RecoveryFailure(
                public.final_url,
                retry_after_seconds(retry),
                public.tier,
                retry,
                public.diagnostics.warnings,
            )
            if recovery is not None
            else None
        )
        self._records[key] = RecentCheck(
            asyncio.get_running_loop().time(),
            datetime.now(UTC),
            url,
            public.block,
            public.http_status,
            failure,
        )
        self._records.move_to_end(key)
        if len(self._records) > _MAX_CHECKS:
            self._records.popitem(last=False)

    def clear_on_success(self, document: Document) -> None:
        if (
            self._records
            and document.ok
            and not document.cached
            and not document.meta.get("read_instead")
            and document.tier != "fallback"
            and not any(w.startswith(INCOMPLETE) for w in document.diagnostics.warnings)
        ):
            origin = _origin(document.final_url)
            self._records.pop((origin, None, ""), None)
            # Leave bounded markers so older SQLite blocks cannot undo the success.
            for key in self._records:
                if key[0] == origin:
                    self._records[key] = None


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
