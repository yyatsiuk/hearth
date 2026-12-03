"""Import contracts for Hearth's layers, from shared values to the two front ends."""

from pathlib import Path

import pytest

from hearth import registry
from tests.support.import_graph import (
    Edge,
    LoaderIssue,
    adjacency,
    imports,
    modules,
    offer_module,
    reachable,
)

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


BACK_EDGES: frozenset[tuple[str, str]] = frozenset()
ALLOWED_UPWARD: frozenset[tuple[str, str]] = frozenset(
    {
        ("hearth.answers.evidence.client", "hearth.daemon.lifecycle"),
        ("hearth.answers.evidence.client", "hearth.daemon.schemas"),
        ("hearth.cache.inputs", "hearth.engine.direct.client"),
        ("hearth.cache.inputs", "hearth.engine.pdf.reader"),
        ("hearth.cache.store", "hearth.engine.adapters.official_view"),
        ("hearth.cache.store", "hearth.engine.urls"),
        ("hearth.cache.store", "hearth.shopping"),
        ("hearth.config", "hearth.cache.maintenance"),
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
        ("hearth.engine.document.assemble", "hearth.registry"),
        ("hearth.engine.extract.markdown_tables", "hearth.engine.table.columns"),
        ("hearth.engine.extract.place.own", "hearth.connected_browser.identity_markers"),
        ("hearth.engine.extract.product.data", "hearth.engine.archive.wayback"),
        ("hearth.engine.extract.product.reading", "hearth.engine.archive.wayback"),
        ("hearth.engine.extract.product.shop_item", "hearth.engine.archive.wayback"),
        ("hearth.engine.router", "hearth.changes.models"),
        ("hearth.engine.router", "hearth.connected_browser.after_check"),
        ("hearth.engine.router", "hearth.connected_browser.recent_checks"),
        ("hearth.engine.router", "hearth.registry"),
        ("hearth.engine.snapshot.page", "hearth.engine.browser.cdp_reply"),
        ("hearth.engine.snapshot.page", "hearth.engine.browser.numeric_settle"),
        ("hearth.library.requests", "hearth.daemon.schemas"),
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
        ("hearth.temporal", "hearth.engine.dates"),
        ("hearth.tools.errors", "hearth.daemon.lifecycle"),
        ("hearth.unlock.cli", "hearth.daemon.one_shot"),
        ("hearth.unlock.cli", "hearth.daemon.schemas"),
        ("hearth.worker_process", "hearth.engine.browser.driver"),
    }
)


COMPUTED_IMPORTS = {
    # The car registry selects same-package provider families from its fixed list.
    ("offers/cars/registry.py", "_load"),
    # The engine override is for local tests and is never accepted over the wire.
    ("daemon/engine_factory.py", "create_engine"),
}


@pytest.fixture(scope="module")
def scan() -> list[Edge | LoaderIssue]:
    return list(imports(modules(ROOT / "src")))


@pytest.fixture(scope="module")
def edges(scan: list[Edge | LoaderIssue]) -> list[Edge]:
    return [item for item in scan if isinstance(item, Edge)]


def test_only_known_functions_use_computed_imports(scan: list[Edge | LoaderIssue]) -> None:
    observed = set()
    failures = []
    for item in scan:
        if isinstance(item, LoaderIssue):
            key = (item.path.relative_to(ROOT / "src/hearth").as_posix(), item.function)
            if item.alias or key not in COMPUTED_IMPORTS:
                failures.append(str(item))
            else:
                observed.add(key)
    failures.extend(
        f"Remove obsolete computed-import exemption: {key}"
        for key in sorted(COMPUTED_IMPORTS - observed)
    )
    assert not failures, "\n".join(failures)


def test_the_core_imports_no_offer_module(edges: list[Edge]) -> None:
    # Include annotations and deferred imports. Only the registration call may cross the seam.
    crossings = [e for e in edges if not offer_module(e.source) and offer_module(e.target)]
    for e in edges:
        assert offer_module(e.target) == registry.offer_module(e.target), str(e)
    assert [e for e in crossings if not e.registration] == [], "\n".join(map(str, crossings))
    assert [(e.source, e.target) for e in crossings] == [("hearth.registry", "hearth.offers")], (
        "\n".join(map(str, crossings))
    )


def test_engine_imports_neither_front_end(edges: list[Edge]) -> None:
    forbidden = [
        e
        for e in edges
        if e.source.split(".")[:2] == ["hearth", "engine"]
        and e.target.split(".")[1:2] in (["cli"], ["mcp"], ["mcp_server"])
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


def test_literal_imports_of_optional_modules_are_visible_even_if_absent(tmp_path: Path) -> None:
    package = tmp_path / "hearth"
    package.mkdir()
    (package / "caller.py").write_text(
        "from importlib import import_module as load\n"
        "from typing import TYPE_CHECKING as checking\n"
        "if checking:\n"
        "    from hearth.daemon import offer_missing\n"
        "if __name__ == '__main__':\n"
        "    load(name='hearth.offers')\n"
        "def later():\n"
        "    load('.offers.missing', package=__package__)\n"
        "    import hearth.offers.absent\n"
    )
    found = list(imports(modules(tmp_path)))
    assert not [item for item in found if isinstance(item, LoaderIssue)]
    assert [(e.scope, e.target, e.line) for e in found if isinstance(e, Edge)] == [
        ("typing", "hearth.daemon.offer_missing", 4),
        ("main", "hearth.offers", 6),
        ("nested", "hearth.offers.missing", 8),
        ("nested", "hearth.offers.absent", 9),
    ]


def test_loader_module_aliases_and_builtin_fromlists_are_visible(tmp_path: Path) -> None:
    package = tmp_path / "hearth"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "caller.py").write_text(
        "import importlib as lib\n"
        "alias = lib\n"
        "def read(children):\n"
        "    __import__('hearth', fromlist=['offers'])\n"
        "    __import__('hearth', fromlist=children)\n"
    )
    found = list(imports(modules(tmp_path)))
    assert [(e.line, e.target) for e in found if isinstance(e, Edge)] == [
        (4, "hearth"),
        (4, "hearth.offers"),
    ]
    assert [(e.line, e.alias) for e in found if isinstance(e, LoaderIssue)] == [
        (2, True),
        (5, False),
    ]
