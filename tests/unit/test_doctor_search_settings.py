"""Doctor compares the running container with the settings setup would install."""

import asyncio
import hashlib
import subprocess
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from hearth.config import SearchSettings, Settings, hearth_home
from hearth.setup import doctor, plan, search_settings
from hearth.setup.files import apply_plan, plan_search

_PASS = "PASS Search settings: The search container uses this version's settings."
_STALE = (
    "WARN Search settings: The search container's settings are out of date after a hearth upgrade "
    "or a search configuration change. Run hearth setup to apply the current settings."
)
_NO_STAMP = (
    "The container has no settings stamp from hearth setup, as can happen with a repository "
    "checkout. Its settings are unverified."
)
_UNCHECKED = "WARN Search settings: Not checked. "


@pytest.fixture
def healthy_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    check = doctor.Check(name="Scrape canary", passed=True, detail="ok")

    async def local_checks(_: Settings) -> tuple[list[doctor.Check], bool]:
        return [], True

    monkeypatch.setattr(doctor, "_local_checks", local_checks)
    monkeypatch.setattr(doctor, "_scrape_canary", AsyncMock(return_value=check))
    monkeypatch.setattr(doctor, "_search_check", AsyncMock(return_value=[]))
    monkeypatch.setattr(doctor, "_stray_check", lambda _: check)
    monkeypatch.setattr(doctor, "registered_tool_sets", lambda *_: ())


async def expect_line(settings: Settings, expected: str) -> None:
    report = await doctor.diagnose(settings)
    assert report.exit_code == 0
    full = doctor.render_doctor(report).splitlines()
    assert [line for line in full if "Search settings:" in line] == [expected]
    compact = doctor.render_doctor(report, compact=True).splitlines()
    visible = [expected] if expected.startswith("WARN ") else []
    assert [line for line in compact if "Search settings:" in line] == visible


def inspected(stdout: str = "", error: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], int(bool(error)), stdout, error)


@pytest.mark.usefixtures("healthy_reader")
async def test_compares_with_the_stamp_setup_gives_compose(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_SEARXNG_PORT", "8081")
    monkeypatch.setenv("HEARTH_SEARCH__DISABLED_ENGINES", '["yandex"]')
    compose = Mock()
    monkeypatch.setattr(subprocess, "run", compose)
    monkeypatch.setattr(plan, "_wait_for_search", AsyncMock())
    # _start_search runs its async readiness check from a synchronous CLI.
    installed = await asyncio.to_thread(plan._start_search)
    stamp = compose.call_args.kwargs["env"]["HEARTH_SETTINGS_SHA256"]
    settings_file = installed.directory / "searxng/settings.yml"
    assert stamp == hashlib.sha256(settings_file.read_bytes()).hexdigest()
    settings_file.write_bytes(b"# stale installed file\n")
    inspect = Mock(return_value=inspected(f"true\n127.0.0.1:8081\n{stamp}\n"))
    monkeypatch.setattr(subprocess, "run", inspect)
    await expect_line(Settings(), _PASS)
    args = inspect.call_args.args[0]
    assert args[:3] == ["docker", "container", "inspect"]
    assert args[-1] == f"{installed.project}-searxng-1"
    assert 'index .Config.Labels "org.hearth.settings-sha256"' in args[4]
    assert inspect.call_args.kwargs["timeout"] <= 2
    monkeypatch.setenv("HEARTH_SEARCH__DISABLED_ENGINES", "[]")
    await expect_line(Settings(), _STALE)


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (FileNotFoundError(), "Docker is not installed."),
        (inspected(error="Cannot connect to the Docker daemon"), "Docker is not running."),
        (
            inspected(error="Error: No such container: example"),
            "No container made by hearth setup was found for this home. "
            "If search runs from another container, such as one started from a repository "
            "checkout, its settings are unverified.",
        ),
        (inspected("false\n\n\n"), "The hearth search container is stopped."),
        (inspected("true\n127.0.0.1:8081\n\n"), _NO_STAMP),
        (inspected("true\n127.0.0.1:8081\ncheckout\n"), _NO_STAMP),
        (subprocess.TimeoutExpired("docker", 2), "Docker took too long to respond."),
        (PermissionError(), "Docker could not inspect the search container."),
    ],
)
@pytest.mark.usefixtures("healthy_reader")
async def test_unchecked_reason_keeps_doctor_healthy(
    monkeypatch: pytest.MonkeyPatch,
    result: subprocess.CompletedProcess[str] | Exception,
    reason: str,
) -> None:
    inspect = (
        Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    )
    monkeypatch.setattr(subprocess, "run", inspect)
    monkeypatch.setenv("HEARTH_SEARXNG_PORT", "8081")  # search belongs to a container here
    await expect_line(Settings(), _UNCHECKED + reason)


@pytest.mark.usefixtures("healthy_reader")
async def test_checks_only_the_configured_search_service(monkeypatch: pytest.MonkeyPatch) -> None:
    inspect = Mock(side_effect=AssertionError("inspected Docker for a remote SearXNG"))
    monkeypatch.setattr(subprocess, "run", inspect)
    own = "PASS Search settings: Not checked. Search uses your own SearXNG address."
    await expect_line(Settings(search=SearchSettings(searxng_url="https://search.example")), own)

    # A managed container can coexist with another server on a different loopback port.
    managed = plan_search(hearth_home(), "19234", None)
    apply_plan(managed)
    inspect.side_effect = None
    inspect.return_value = inspected("true\n127.0.0.1:19234\n" + "a" * 64 + "\n")
    await expect_line(Settings(), _STALE)
    await expect_line(Settings(search=SearchSettings(searxng_url="http://127.0.0.1:19876")), own)


@pytest.mark.usefixtures("healthy_reader")
async def test_unreadable_packaged_settings_keep_doctor_healthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        subprocess, "run", Mock(return_value=inspected("true\n127.0.0.1:8081\n" + "a" * 64 + "\n"))
    )
    monkeypatch.setattr(search_settings, "search_settings_content", Mock(side_effect=OSError))
    await expect_line(Settings(), _UNCHECKED + "Could not read the packaged search settings.")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps Docker")
@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("current", f"PASS Search settings: {search_settings._OWN_CURRENT}"),
        ("outdated", f"WARN Search settings: {search_settings._OWN_OUTDATED}"),
        ("missing", f"{_UNCHECKED}SearXNG is not completely installed. Run hearth setup."),
        (None, f"{_UNCHECKED}Web search is not installed."),
    ],
)
@pytest.mark.usefixtures("healthy_reader")
async def test_says_whether_the_program_hearth_runs_is_current(
    monkeypatch: pytest.MonkeyPatch, state: str | None, expected: str
) -> None:
    monkeypatch.setattr(search_settings.Program, "chosen", state is not None)
    monkeypatch.setattr(search_settings.Program, "state", lambda _: state)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=FileNotFoundError()))
    await expect_line(Settings(), expected)
