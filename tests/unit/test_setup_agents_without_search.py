"""Setup connects agents whenever pages can be read; a failing search does not hold them back."""

from pathlib import Path

import pytest

from hearth.setup import doctor
from hearth.setup import plan as setup
from hearth.setup.check import Check

_READER = ("Chrome", "Daemon", "Cache")


@pytest.fixture
def offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    calls: list[bool] = []
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HEARTH_SEARCH__SEARXNG_URL", "http://127.0.0.1:19321")
    monkeypatch.setattr(setup, "_offer", lambda emit, *, dry_run: calls.append(dry_run))
    return calls


def _doctor_finds(monkeypatch: pytest.MonkeyPatch, *failed: str) -> None:
    checks = tuple(
        Check(name=name, passed=name not in failed, detail="engines refused this address")
        for name in (*_READER, "Scrape canary", "Web search")
    )

    async def diagnose(**_: object) -> doctor.DoctorReport:
        return doctor.DoctorReport(checks=checks, exit_code=int(bool(failed)))

    monkeypatch.setattr(setup, "diagnose", diagnose)


def _run() -> tuple[int, str]:
    lines: list[str] = []
    code = setup.run_setup(dry_run=False, quick=False, emit=lines.append)
    return code, "\n".join(lines)


def test_agents_are_offered_when_only_search_fails(
    offered: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    _doctor_finds(monkeypatch, "Web search")
    code, output = _run()
    assert offered == [False]
    assert code == 1
    assert (
        "Page reading works. Web search does not work yet: engines refused this address" in output
    )
    assert output.splitlines()[-1].endswith("run hearth setup.")


def test_a_failed_test_read_is_not_called_working(
    offered: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    _doctor_finds(monkeypatch, "Scrape canary", "Web search")
    code, output = _run()
    assert (offered, code) == ([False], 1)
    assert "Page reading works" not in output and "Web search does not work yet" in output


@pytest.mark.parametrize("broken", _READER)
def test_agents_are_not_offered_a_reader_that_cannot_read(
    offered: list[bool], monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    _doctor_finds(monkeypatch, broken, "Web search")
    code, output = _run()
    assert (offered, code) == ([], 1)
    assert "does not work yet" not in output
