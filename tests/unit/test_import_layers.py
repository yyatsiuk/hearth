"""Import contracts for Hearth's layers, from shared values to the two front ends."""

from pathlib import Path

import pytest

from hearth import registry
from tests.support.import_graph import Edge, adjacency, imports, modules, reachable

ROOT = Path(__file__).resolve().parents[2]

# A: Root values, configuration, ports, and tool contracts.
# B: Output, storage, policy, egress, and read bookkeeping.
# C: Pure snapshot, extraction, detection, and structured content.
# D: Reader implementations, adapters, and fetch orchestration.
# E: Search, answers, and other application services.
# F: Daemon, optional offer handlers, installation, and evaluations.
# G: User-facing CLI and MCP entry points.
LAYERS = {
    "A": ("", "config", "models", "ports", "origin", "tools", "text", "temporal", "worker_process"),
    "B": ("cache", "output", "document_output", "policy", "egress", "reading", "request_context"),
    "C": (
        "engine.snapshot",
        "engine.extract",
        "engine.detect",
        "engine.content",
        "engine.urls",
        "engine.dates",
        "engine.html",
        "structured",
    ),
    "D": ("engine", "fallback", "shopping"),
    "E": ("answers", "search", "crawl", "library", "changes", "connected_browser", "unlock"),
    "F": ("daemon", "registry", "offers", "setup", "evalkit"),
    "G": ("cli", "mcp", "mcp_server", "offers.cli_cars", "offers.cli_offers"),
}
LAYER = {
    ("hearth." + prefix if prefix else "hearth"): layer
    for layer, prefixes in LAYERS.items()
    for prefix in prefixes
}


def layer(module: str) -> str:
    while module not in LAYER:
        module = module.rsplit(".", 1)[0]
    return LAYER[module]


BACK_EDGES: frozenset[tuple[str, str]] = frozenset(
    {
        ("hearth.config", "hearth.connected_browser.origins"),
        ("hearth.connected_browser.limits", "hearth.connected_browser.origins"),
        ("hearth.daemon.one_shot", "hearth.daemon.client"),
        ("hearth.daemon.tool_registry", "hearth.daemon.library_tools"),
        ("hearth.daemon.tool_registry", "hearth.daemon.tool_handlers"),
        ("hearth.engine.adapters.github_page", "hearth.engine.adapters.common"),
        ("hearth.engine.adapters.official", "hearth.engine.adapters.fetch"),
        ("hearth.engine.adapters.research_access", "hearth.engine.adapters.fetch"),
        ("hearth.engine.detect.verdict", "hearth.engine.detect.article_preview"),
        ("hearth.engine.extract.product.reading", "hearth.engine.adapters.common"),
        ("hearth.engine.snapshot.frame_visibility", "hearth.engine.extract.distiller"),
        ("hearth.engine.snapshot.frames", "hearth.engine.snapshot.page"),
        ("hearth.models", "hearth.search.health"),
        ("hearth.offers", "hearth.daemon.offer_tools"),
        ("hearth.offers", "hearth.offers.cli_offers"),
        ("hearth.offers.cars.history.observations", "hearth.offers.cars.history.summary"),
        ("hearth.offers.cars.service", "hearth.offers.cars.fair_service"),
        ("hearth.offers.cars.service", "hearth.offers.cars.history_report"),
        ("hearth.offers.cars.service", "hearth.offers.cars.market_research"),
    }
)
ALLOWED_UPWARD: frozenset[tuple[str, str]] = frozenset(
    {
        ("hearth.answers.evidence.client", "hearth.daemon.client"),
        ("hearth.answers.evidence.client", "hearth.daemon.lifecycle"),
        ("hearth.answers.evidence.client", "hearth.daemon.schemas"),
        ("hearth.cache.inputs", "hearth.engine.direct.client"),
        ("hearth.cache.inputs", "hearth.engine.pdf.reader"),
        ("hearth.cache.store", "hearth.engine.adapters.official_view"),
        ("hearth.cache.store", "hearth.engine.urls"),
        ("hearth.cache.store", "hearth.shopping"),
        ("hearth.config", "hearth.cache.maintenance"),
        ("hearth.config", "hearth.connected_browser.limits"),
        ("hearth.config", "hearth.connected_browser.origins"),
        ("hearth.config", "hearth.connected_browser.protected"),
        ("hearth.config", "hearth.egress.settings"),
        ("hearth.config", "hearth.fallback.settings"),
        ("hearth.config.github_auth", "hearth.fallback.credentials"),
        ("hearth.config.policy_files", "hearth.egress.settings"),
        ("hearth.connected_browser.cli", "hearth.daemon.client"),
        ("hearth.connected_browser.cli", "hearth.daemon.lifecycle"),
        ("hearth.connected_browser.cli", "hearth.daemon.one_shot"),
        ("hearth.connected_browser.cli", "hearth.setup.config"),
        ("hearth.connected_browser.cli", "hearth.setup.files"),
        ("hearth.daemon.tool_registry", "hearth.mcp.packaged_catalog"),
        ("hearth.egress.guarded", "hearth.engine.browser.driver"),
        ("hearth.egress.transport", "hearth.engine.browser.driver"),
        ("hearth.engine.adapters.capture", "hearth.answers.data.output"),
        ("hearth.engine.adapters.release_fields", "hearth.answers.data.output"),
        ("hearth.engine.changes.assemble", "hearth.changes.models"),
        ("hearth.engine.changes.assemble", "hearth.changes.versions"),
        ("hearth.engine.changes.changelogs", "hearth.changes.changelog"),
        ("hearth.engine.changes.changelogs", "hearth.changes.models"),
        ("hearth.engine.changes.changelogs", "hearth.changes.notes"),
        ("hearth.engine.changes.changelogs", "hearth.changes.versions"),
        ("hearth.engine.changes.prereleases", "hearth.changes.models"),
        ("hearth.engine.changes.prereleases", "hearth.changes.notes"),
        ("hearth.engine.changes.prereleases", "hearth.changes.versions"),
        ("hearth.engine.changes.read", "hearth.changes.changelog"),
        ("hearth.engine.changes.read", "hearth.changes.models"),
        ("hearth.engine.changes.releases", "hearth.changes.versions"),
        ("hearth.engine.changes.tags", "hearth.changes.models"),
        ("hearth.engine.changes.tags", "hearth.changes.versions"),
        ("hearth.engine.detect.form_checks", "hearth.connected_browser.origins"),
        ("hearth.engine.direct.public_html_http", "hearth.connected_browser.origins"),
        ("hearth.engine.document.assemble", "hearth.connected_browser.catalog"),
        ("hearth.engine.document.assemble", "hearth.registry"),
        ("hearth.engine.extract.markdown_tables", "hearth.engine.table.columns"),
        ("hearth.engine.extract.place.own", "hearth.connected_browser.catalog"),
        ("hearth.engine.extract.place.own", "hearth.connected_browser.identity_markers"),
        ("hearth.engine.extract.product.data", "hearth.engine.archive.wayback"),
        ("hearth.engine.extract.product.listing", "hearth.connected_browser.catalog"),
        ("hearth.engine.extract.product.reading", "hearth.connected_browser.catalog"),
        ("hearth.engine.extract.product.reading", "hearth.engine.adapters.common"),
        ("hearth.engine.extract.product.reading", "hearth.engine.archive.wayback"),
        ("hearth.engine.extract.product.shop_item", "hearth.connected_browser.catalog"),
        ("hearth.engine.extract.product.shop_item", "hearth.engine.archive.wayback"),
        ("hearth.engine.extract.result_cards", "hearth.connected_browser.catalog"),
        ("hearth.engine.http_first.controller", "hearth.connected_browser.origins"),
        ("hearth.engine.router", "hearth.changes.models"),
        ("hearth.engine.router", "hearth.connected_browser.after_check"),
        ("hearth.engine.router", "hearth.connected_browser.recent_checks"),
        ("hearth.engine.router", "hearth.registry"),
        ("hearth.engine.snapshot.page", "hearth.engine.browser.cdp_reply"),
        ("hearth.engine.snapshot.page", "hearth.engine.browser.numeric_settle"),
        ("hearth.library.requests", "hearth.daemon.schemas"),
        ("hearth.models", "hearth.search.health"),
        ("hearth.offers", "hearth.offers.cli_offers"),
        ("hearth.output.batch", "hearth.answers.passages.history"),
        ("hearth.output.document", "hearth.answers.data.reply"),
        ("hearth.output.document", "hearth.answers.passages.blocks"),
        ("hearth.output.document", "hearth.answers.passages.counts"),
        ("hearth.output.document", "hearth.answers.passages.excerpt"),
        ("hearth.output.document", "hearth.answers.passages.history"),
        ("hearth.output.document", "hearth.answers.passages.more"),
        ("hearth.output.document", "hearth.answers.passages.select"),
        ("hearth.output.document", "hearth.engine.adapters.official_view"),
        ("hearth.output.document", "hearth.engine.adapters.release_fields"),
        ("hearth.output.document", "hearth.engine.archive.wayback"),
        ("hearth.output.document", "hearth.engine.table.excerpt"),
        ("hearth.output.document", "hearth.shopping"),
        ("hearth.output.document", "hearth.structured.tree"),
        ("hearth.output.render", "hearth.search.output"),
        ("hearth.output.withheld_content", "hearth.answers.passages.table_headers"),
        ("hearth.ports", "hearth.egress.settings"),
        ("hearth.reading.journal", "hearth.daemon.legacy_notice"),
        ("hearth.reading.journal", "hearth.daemon.logging"),
        ("hearth.reading.request_feedback", "hearth.engine.detect.verdict"),
        ("hearth.shopping", "hearth.connected_browser.catalog"),
        ("hearth.temporal", "hearth.engine.dates"),
        ("hearth.tools.errors", "hearth.daemon.lifecycle"),
        ("hearth.unlock.cli", "hearth.daemon.one_shot"),
        ("hearth.unlock.cli", "hearth.daemon.schemas"),
        ("hearth.worker_process", "hearth.engine.browser.driver"),
    }
)


@pytest.fixture(scope="module")
def edges() -> list[Edge]:
    return list(imports(modules(ROOT / "src")))


def test_the_core_imports_no_offer_module(edges: list[Edge]) -> None:
    # Include annotations and deferred imports. Only the registration call may cross the seam.
    crossings = [
        e for e in edges if not registry.offer_module(e.source) and registry.offer_module(e.target)
    ]
    assert [e for e in crossings if not e.registration] == [], "\n".join(map(str, crossings))
    assert [(e.source, e.target) for e in crossings] == [("hearth.registry", "hearth.offers")]


def test_engine_imports_neither_front_end(edges: list[Edge]) -> None:
    forbidden = [
        e
        for e in edges
        if e.source.split(".")[:2] == ["hearth", "engine"]
        and e.target.split(".")[1:2] in (["cli"], ["mcp"])
    ]
    assert not forbidden, "\n".join(map(str, forbidden))


def _frozen(actual: list[Edge], expected: frozenset[tuple[str, str]]) -> None:
    pairs = {edge.pair for edge in actual}
    added = [str(edge) for edge in actual if edge.pair not in expected]
    removed = [
        f"Remove obsolete allowance: {src} -> {dst}" for src, dst in sorted(expected - pairs)
    ]
    assert pairs == expected, "\n".join([*added, *removed])


def test_import_time_graph_and_deferred_back_edges(edges: list[Edge]) -> None:
    top = [e for e in edges if e.scope == "top"]
    graph = adjacency(top)
    paths = {source: reachable(graph, source) for source in graph}
    cycles = [e for e in top if e.source == e.target or e.source in paths.get(e.target, ())]
    assert not cycles, "\n".join(map(str, cycles))
    _frozen(
        [
            e
            for e in edges
            if e.scope == "nested" and (e.source == e.target or e.source in paths.get(e.target, ()))
        ],
        BACK_EDGES,
    )


def test_layers_import_downward(edges: list[Edge]) -> None:
    _frozen(
        [e for e in edges if e.scope != "typing" and layer(e.source) < layer(e.target)],
        ALLOWED_UPWARD,
    )
