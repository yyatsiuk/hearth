"""Every command pays for its imports. Measure each path in a fresh interpreter."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hearth.config import Settings, hearth_home
from hearth.daemon import build


def _run(code: str, *args: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[-1]


def _modules_after(code: str, *args: str) -> set[str]:
    return set(
        json.loads(_run(code + "\nimport json, sys\nprint(json.dumps(list(sys.modules)))", *args))
    )


def loaded(module: str, *unneeded: str) -> set[str]:
    watch = {"playwright", "hearth.engine.router", "hearth.engine.snapshot.page", *unneeded}
    return _modules_after(f"import {module}").intersection(watch)


_READERS = {
    "lxml",
    "playwright",
    "hearth.search",
    "hearth.engine.direct",
    "hearth.engine.router",
    "hearth.engine.snapshot.page",
    "hearth.output.document",
    "hearth.output.render",
    "hearth.answers.passages.select",
    "hearth.daemon.app",
    "hearth.daemon.scrape_call",
    "hearth.offers.cars.reader",
    "hearth.offers.cars.registry",
    "hearth.offers.availability.reader",
    "hearth.daemon.tool_handlers",
    "hearth.daemon.library_tools",
    "hearth.library.sync",
    "hearth.changes.render",
    "hearth.answers.evidence.client",
    "hearth.daemon.stats",
}


def _check_client(modules: set[str], max_hearth: int, *unneeded: str) -> None:
    hearth = {name for name in modules if name == "hearth" or name.startswith("hearth.")}
    assert len(hearth) <= max_hearth, sorted(hearth)
    unexpected = modules & _READERS.union(unneeded)
    assert not unexpected, sorted(unexpected)


_CLI = """
import sys
from hearth.cli import app
app(args=sys.argv[1:], prog_name="hearth", standalone_mode=False)
"""

# Stub the wire, so a command reaches its actual POST, with no daemon or network needed.
_WIRE = """
import json, sys, httpx
from hearth import __version__
from hearth.config import Settings
from hearth.daemon.build import LOADED_BUILD

sent = []

async def respond(self, request, **kwargs):
    if request.method == "GET" and request.url.path == "/v1/health":
        settings = Settings()
        body = {
            "version": __version__, "pid": 42, "build_id": LOADED_BUILD,
            "policy_hash": settings.policy_hash,
            "policy_identity": [item.model_dump(mode="json") for item in settings.policy_identity],
        }
    else:
        assert request.method == "POST" and request.url.path == "/v1/reply/tools/" + sys.argv[1]
        assert json.loads(request.content)["source"] == "cli"
        sent.append(request.url.path)
        body = {"text": "synthetic reply"}
    return httpx.Response(200, json=body, request=request)

httpx.AsyncClient.send = respond
"""


def test_help_starts_without_the_readers() -> None:
    _check_client(_modules_after(_CLI, "--help"), 52, "mcp", "httpx")


@pytest.mark.slow
def test_the_stored_opening_is_answered_without_the_models_or_the_sdk() -> None:
    modules = _modules_after("import hearth.launch, hearth.mcp.relay")
    heavy = modules & {"hearth.config", "hearth.models", "mcp", "pydantic", "httpx", "typer"}
    assert not heavy, sorted(heavy)


@pytest.mark.slow
@pytest.mark.parametrize(
    "args",
    [
        ("scrape", "https://example.org/fixture", "--no-fallback"),
        ("search", "sample text"),
        ("evidence", "Which sample?"),
    ],
    ids=["scrape", "search", "evidence"],
)
def test_sending_a_cli_request_does_not_load_the_readers(args: tuple[str, ...]) -> None:
    _check_client(_modules_after(_WIRE + _CLI + "\nassert len(sent) == 1", *args), 70, "mcp")


@pytest.mark.slow
def test_the_mcp_handshake_holds_data_without_loading_the_clients() -> None:
    code = """
from hearth.mcp.server import main, server
server.run = lambda *, transport: None
main()
"""
    modules = _modules_after(code)
    _check_client(modules, 31, "httpx", "typer", "hearth.registry", "hearth.offers")


@pytest.mark.slow
@pytest.mark.parametrize(
    ("entry", "tool_set", "list_budget", "whole_budget"),
    [("server", "all", 64, 242), ("cli", "core", 74, 252), ("cli", "all", 74, 252)],
)
def test_offline_listing_and_whole_session_fit_their_module_budgets(
    entry: str, tool_set: str, list_budget: int, whole_budget: int
) -> None:
    setup = """
import asyncio, json, sys
from threading import Event
from unittest.mock import patch
from hearth.mcp import server as mcp, session_build as builds

def list_once(*, transport):
    assert transport == "stdio" and not mcp.paths().socket.exists()
    release = Event()
    loading = Event()
    load_client = builds._load_client
    def after_list():
        loading.set()
        assert release.wait(10), "offline listing waited for the full client"
        load_client()
    with patch.object(builds, "_load_client", after_list):
        try:
            names = {tool.name for tool in asyncio.run(mcp.server.list_tools())}
            assert "scrape" in names and ("offers" in names) == (sys.argv[-1] == "all")
            assert loading.wait(10), "listing did not start the session load"
            listed = list(sys.modules)
        finally:
            release.set()
        assert mcp.session_build.start().result() == "whole"
        print(json.dumps([listed, list(sys.modules)]))
mcp.server.run = list_once
"""
    invoke = _CLI if entry == "cli" else "\nmcp.main(sys.argv[-1])"
    listed, modules = map(set, json.loads(_run(setup + invoke, "mcp", "--tools", tool_set)))
    _check_client(listed, list_budget, "hearth.daemon.batch_recovery")
    assert "hearth.daemon.batch_recovery" in modules
    unwanted = {
        "playwright",
        "hearth.daemon.app",
        "hearth.engine.router",
        "hearth.engine.html",
        "hearth.engine.office.reader",
    }
    assert not (modules & unwanted), sorted(modules & unwanted)
    hearth = {name for name in modules if name == "hearth" or name.startswith("hearth.")}
    assert len(hearth) <= whole_budget, sorted(hearth)


@pytest.mark.slow
def test_first_offline_list_uses_the_current_configuration() -> None:
    code = r"""
import asyncio
from hearth.config import hearth_home
from hearth.mcp.server import hold_catalog, server, session_build

hold_catalog()
assert session_build.start().result() == "whole"
(hearth_home() / "config.toml").write_text("[output]\ndefault_max_chars = 17321\n")
tools = asyncio.run(server.list_tools())
scrape = next(tool for tool in tools if tool.name == "scrape")
print(scrape.input_schema["properties"]["max_chars"]["default"])
"""
    assert _run(code) == "17321"


async def test_unix_socket_clients_do_not_need_a_ca_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hearth.daemon.client import ServiceError, catalog_once  # noqa: PLC0415
    from hearth.daemon.lifecycle import probe_health  # noqa: PLC0415

    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "no-ca-bundle.pem"))
    # With no daemon, both requests should reach the missing socket.
    assert await probe_health() is None
    with pytest.raises(ServiceError, match="Daemon catalog unavailable"):
        await catalog_once("core")


@pytest.mark.slow
@pytest.mark.parametrize(
    ("offers", "allow_mcp", "any_site", "max_chars"),
    [
        (True, False, False, 30_000),
        (False, False, False, 30_000),
        (True, True, False, 18_000),
        (True, True, True, 18_000),
        (True, False, True, 18_000),
    ],
    ids=["installed", "absent", "granted", "any-site", "any-site-mcp-off"],
)
def test_packaged_catalog_matches_generated_definitions_and_revision(
    offers: bool, allow_mcp: bool, any_site: bool, max_chars: int
) -> None:
    # Both paths read settings when loaded. A fresh process also isolates registry caches.
    (hearth_home() / "config.toml").write_text(
        f"[connected_browser]\nallow_mcp = {str(allow_mcp).lower()}\n"
        f"[connected_any_site]\nenabled = {str(any_site).lower()}\n"
        f"[output]\ndefault_max_chars = {max_chars}\n",
        encoding="utf-8",
    )
    settings = Settings()
    assert (
        settings.connected_mcp,
        settings.connected_any_site.enabled,
        settings.output.default_max_chars,
    ) == (allow_mcp, any_site, max_chars)
    setup = "" if offers else "import tests.support.without_offers\n"
    code = """
from hearth.daemon.tool_registry import catalog
from hearth.mcp.server import packaged_catalog
from hearth.tools.sets import TOOL_SETS

for tool_set in TOOL_SETS:
    fallback = packaged_catalog(tool_set).model_dump_json()
    assert fallback == catalog(tool_set).model_dump_json(), tool_set
print("matched")
"""
    assert _run(setup + code) == "matched"


def test_build_id_follows_installed_sources_and_keeps_its_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build, "package_directory", lambda: tmp_path)
    # Path orders the 'a' directory before 'a.py', unlike sorting raw POSIX strings.
    package = tmp_path / "a"
    package.mkdir()
    nested = package / "name.py"
    nested.write_text("abc", encoding="utf-8")
    (tmp_path / "a.py").touch()

    def expected() -> str:
        digest = hashlib.sha256()
        for path in sorted(tmp_path.rglob("*.py")):
            stat = path.stat()
            digest.update(
                f"{path.relative_to(tmp_path)}:{stat.st_mtime_ns}:{stat.st_size}\n".encode()
            )
        return digest.hexdigest()[:16]

    initial = expected()
    assert build.build_id() == initial
    cache = package / "__pycache__"
    cache.mkdir()
    (cache / "name.pyc").touch()
    assert build.build_id() == initial

    stamp = nested.stat().st_mtime_ns + 1_000_000_000
    os.utime(nested, ns=(stamp, stamp))
    touched = expected()
    assert touched != initial and build.build_id() == touched

    nested.write_text("larger", encoding="utf-8")
    os.utime(nested, ns=(stamp, stamp))
    resized = expected()
    assert resized != touched and build.build_id() == resized

    library = package / "libhearth_core.so"  # the same Python code, now with its library
    library.write_bytes(b"made")
    assert build.build_id() != resized
    library.unlink()
    assert build.build_id() == resized

    new_source = tmp_path / "another.py"
    new_source.touch()
    added = expected()
    assert added != resized and build.build_id() == added
    new_source.unlink()
    assert build.build_id() == resized


def test_the_engine_is_still_importable_from_its_package() -> None:
    from hearth.engine import Engine  # noqa: PLC0415
    from hearth.engine.router import Engine as RouterEngine  # noqa: PLC0415

    assert Engine is RouterEngine


@pytest.mark.slow
def test_setup_and_doctor_defer_playwright_until_needed() -> None:
    for module in ("hearth.setup.plan", "hearth.setup.doctor", "hearth.connected_browser.cli"):
        assert not loaded(module)
