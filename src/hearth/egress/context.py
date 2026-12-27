"""Task-local route provenance; public documents remain immutable values."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from hearth.models import Document
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_context import current_job


class RouteTrace:
    def __init__(self, primary: str, partition: str) -> None:
        self.primary, self.partition = primary, partition
        self._routes = [primary]

    def record(self, name: str) -> None:
        if name not in self._routes:
            self._routes.append(name)

    def include(self, other: "RouteTrace") -> None:
        for name in other._routes:
            self.record(name)

    def stamp(self, document: Document) -> Document:
        return document.model_copy(
            update={
                "diagnostics": document.diagnostics.model_copy(
                    update={"egress": self.primary, "egress_routes": tuple(self._routes)}
                )
            }
        )


current_trace: ContextVar[RouteTrace | None] = ContextVar("hearth_egress_trace", default=None)


@contextmanager
def route_scope(primary: str, partition: str = "") -> Iterator[RouteTrace]:
    trace = RouteTrace(primary, partition)
    token = current_trace.set(trace)
    try:
        yield trace
    finally:
        current_trace.reset(token)


def record_route(name: str) -> None:
    if trace := current_trace.get():
        trace.record(name)


def cache_partition() -> str:
    trace = current_trace.get()
    return trace.partition if trace else ""


def routing_active(gate: Gatekeeper) -> bool:
    if not isinstance(gate, PolicyGate):
        return False
    settings = gate.settings
    return (
        bool(settings.egress)
        or any(name != "direct" for name in settings.routing.model_dump().values())
        or any(
            rule.egress not in {None, "direct"}
            for rule in (*settings.policy, *settings.machine_policy.rules)
        )
    )


def route_partition(gate: Gatekeeper) -> str:
    if isinstance(gate, PolicyGate) and routing_active(gate):
        return gate.settings.policy_hash + ":" + current_job.get()
    return ""
