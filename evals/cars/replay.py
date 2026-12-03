"""Read authored or authorized Documents into actual provider parsers."""

from datetime import UTC, datetime
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Literal, Protocol, cast

from archives import prepare_archive
from panel import Probe, route_key, url_key
from transport import Attempt, Read, SkippedRead, refused

from fixtures import filtered_fixture, synthetic_document
from hearth.models import Document
from hearth.offers.cars.analysis import analyze
from hearth.offers.cars.contracts import Batch, CarQuery, Coverage, Provider, ReadTarget, Report

FIXTURES = Path(__file__).with_name("fixtures")


class Research(Protocol):
    async def __call__(
        self, q: CarQuery, read: Read, *, families: tuple[Provider, ...]
    ) -> Report: ...


def research_path() -> Research:
    module = "hearth.offers.cars.service"
    if find_spec(module) is None:
        return replay_research
    return cast(Research, import_module(module).research)


class ReplayReader:
    def __init__(self, probes: dict[str, Probe], captures: Path | None) -> None:
        self.probes = probes
        self.by_url = {
            route_key(url): probe
            for probe in probes.values()
            for url in (probe.requested, probe.landed)
        }
        self.captures = captures
        self.attempts: list[Attempt] = []
        self.missing: list[str] = []
        self.query: CarQuery | None = None

    async def __call__(self, target: ReadTarget) -> Document:
        probe = self.by_url.get(route_key(target.url))
        if probe is None and self.captures is None:
            probe = filtered_fixture(self.query, target, self.probes)
        if probe is None or target.source != probe.provider:
            return self._missing(target, None, "No dated fixture for routed address")
        doc = self._document(target, probe)
        if doc is None:
            return self._missing(target, probe, "Fixture is missing")
        if probe.id == "inv_data" and self.query is not None:
            doc = prepare_archive(self.query, doc, self.captures)
        self.attempts.append(Attempt(target, doc))
        return doc

    def _missing(self, target: ReadTarget, probe: Probe | None, reason: str) -> Document:
        self.missing.append(f"{probe.id if probe else target.source} ({reason})")
        self.attempts.append(Attempt(target, None, reason))
        # The timestamp here marks the error, never an observation of the publisher.
        return Document(
            url=target.url,
            final_url=target.url,
            status="error",
            error=reason,
            fetched_at=datetime.now(UTC),
        )

    def _document(self, target: ReadTarget, probe: Probe) -> Document | None:
        if self.captures is not None:
            path = self.captures / f"{probe.id}.json"
            if not path.is_file():
                return None
            doc = Document.model_validate_json(path.read_bytes())
            if (
                url_key(doc.url) != url_key(probe.requested)
                or url_key(doc.final_url) != url_key(probe.landed)
                or doc.fetched_at != probe.at
            ):
                raise ValueError(f"{probe.id}: capture identity, landing URL or date differs")
            # Never dereference paths from capture metadata. The exact NHTSA sidecar
            # is copied through a byte ceiling and validated by the official preparer.
            if doc.saved_path is not None:
                doc = doc.model_copy(update={"saved_path": None})
            return doc
        return synthetic_document(target, probe, FIXTURES)


def _coverage(status: Coverage) -> Batch:
    return Batch(rows=(), coverage=(status,))


def _result(q: CarQuery, provider: Provider, target: ReadTarget, doc: Document) -> Batch:
    if refused(doc):
        return _coverage(
            Coverage(
                source=target.source,
                url=target.url,
                read_at=doc.fetched_at,
                status="refused",
                reason="Public source refused this read.",
                human_action="Open this public page in your browser.",
            ),
        )
    if not doc.ok:
        status = doc.status if doc.status in {"not_found", "unsupported"} else "error"
        return _coverage(
            Coverage(
                source=target.source,
                url=target.url,
                read_at=doc.fetched_at,
                status=status,
                reason=doc.error or "No usable document.",
            ),
        )
    return provider.parse(q, target, doc)


def _targets(
    q: CarQuery, families: tuple[Provider, ...]
) -> tuple[tuple[ReadTarget, ...], tuple[Coverage, ...]]:
    if not q.urls:
        return tuple(dict.fromkeys(t for provider in families for t in provider.targets(q))), ()
    reads: list[ReadTarget] = []
    missing: list[Coverage] = []
    for index, url in enumerate(q.urls):
        provider = next((p for p in families if p.matches(url)), None)
        if provider is None:
            missing.append(
                Coverage(
                    source="registry",
                    url=url,
                    read_at=None,
                    status="unsupported",
                    reason="No installed provider matches the requested public address.",
                )
            )
        else:
            reads.append(_explicit_target(q, provider, url, index))
    return tuple(reads), tuple(missing)


def _explicit_target(q: CarQuery, provider: Provider, url: str, index: int) -> ReadTarget:
    for route in provider.targets(q):
        if route.url == url:
            return route
    role: Literal["subject", "inventory", "detail", "record"]
    if q.kind == "compare":
        role = "detail"
    elif q.kind == "listings":
        role = "inventory"
    elif index == 0 and q.effective_topic in {"fair", "price"}:
        role = "subject"
    else:
        role = "record"
    return ReadTarget(source=provider.key, url=url, role=role)


async def _attempt(q: CarQuery, read: Read, provider: Provider, target: ReadTarget) -> Batch:
    try:
        doc = await read(target)
    except SkippedRead as exc:
        return _coverage(
            Coverage(
                source=target.source,
                url=target.url,
                read_at=None,
                status="skipped",
                reason=str(exc),
            ),
        )
    return _result(q, provider, target, doc)


async def replay_research(q: CarQuery, read: Read, *, families: tuple[Provider, ...]) -> Report:
    """Standalone provider harness for partial checkouts, using injected reads."""
    providers = {p.key: p for p in families}
    targets, unavailable = _targets(q, families)
    batches = [Batch(rows=(), coverage=unavailable)]
    refused_sources: set[str] = set()
    seen: set[str] = set()
    primary = [(target, False) for target in targets]
    for target, followed in primary:
        if target.url in seen:
            continue
        provider = providers.get(target.source)
        if provider is None or not provider.matches(target.url):
            continue
        if target.source in refused_sources:
            batches.append(
                _coverage(
                    Coverage(
                        source=target.source,
                        url=target.url,
                        read_at=None,
                        status="skipped",
                        reason="Publisher already refused.",
                    ),
                )
            )
            continue
        seen.add(target.url)
        batch = await _attempt(q, read, provider, target)
        batches.append(batch)
        if any(item.status in {"refused", "paywall"} for item in batch.coverage):
            refused_sources.add(target.source)
        if not followed:
            primary.extend((item, True) for item in batch.followups)
    return analyze(q, tuple(batches))
