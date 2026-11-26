"""Starting a client must not load the reading engine: every CLI call pays for its imports."""

import subprocess
import sys


def loaded(module: str, *unneeded: str) -> set[str]:
    watch = ("playwright", "hearth.engine.router", "hearth.engine.snapshot", *unneeded)
    code = (
        f"import {module}, sys; print(','.join(sorted(m for m in {watch!r} if m in sys.modules)))"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    return set(filter(None, done.stdout.strip().split(",")))


def test_the_command_line_starts_without_the_engine_or_playwright() -> None:
    assert (
        loaded(
            "hearth.cli",
            "hearth.library.sync",
            "hearth.changes.render",
            "hearth.evidence_client",
            "hearth.stats",
            "mcp",
        )
        == set()
    )


def test_the_mcp_server_starts_without_the_engine_or_playwright() -> None:
    assert loaded("hearth.mcp_server", "hearth.cars", "hearth.availability") == set()


def test_the_engine_is_still_importable_from_its_package() -> None:
    from hearth.engine import Engine  # noqa: PLC0415
    from hearth.engine.router import Engine as RouterEngine  # noqa: PLC0415

    assert Engine is RouterEngine


def test_packaged_catalog_does_not_load_engine_readers() -> None:
    watch = (
        "playwright",
        "hearth.engine.router",
        "hearth.engine.snapshot",
        "hearth.engine.direct",
        "hearth.daemon.app",
        "hearth.daemon.reads",
        "hearth.evidence_client",
        "hearth.availability",
        "hearth.cars.reader",
        "hearth.cars.registry",
    )
    code = (
        "import sys; from hearth.daemon.tool_registry import catalog; "
        "assert len(catalog('all').tools) == 15; "
        f"assert not set(sys.modules).intersection({watch!r})"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=15)


def test_setup_and_doctor_defer_playwright_until_needed() -> None:
    for module in ("hearth.setup", "hearth.doctor", "hearth.browser_cli"):
        assert loaded(module) == set()
