"""Setup installs SearXNG in one step, from a checked archive, and moves nobody off Docker."""

import gzip
import hashlib
import io
import re
import subprocess
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.setup import default_server, searxng_install, searxng_program
from hearth.setup import plan as setup
from hearth.setup.searxng_program import COMMIT, Program, pin, python_in, runs_program

pytestmark = pytest.mark.usefixtures("own_program")


def _archive(**files: str) -> bytes:
    packed = io.BytesIO()
    with tarfile.open("", "w", packed) as tar:
        for name, text in files.items():
            member = tarfile.TarInfo(f"searxng-{COMMIT}/{name}")
            member.size = len(text)
            tar.addfile(member, io.BytesIO(text.encode()))
    return packed.getvalue()


_TAR = _archive(**{"LICENSE": "AGPL", "searx/webapp.py": "run()", "docs/index.rst": "docs"})


class GitHub:
    """Answers each download with the next body; the last one repeats."""

    def __init__(self) -> None:
        self.bodies = [gzip.compress(_TAR)]
        self.asked = 0

    @contextmanager
    def stream(self, method: str, url: str, **_: object) -> Iterator[httpx.Response]:
        assert (method, url) == ("GET", searxng_program.ARCHIVE_URL)
        body = self.bodies[min(self.asked, len(self.bodies) - 1)]
        self.asked += 1
        # A stream, as from the network: a body given as bytes counts as read already.
        yield httpx.Response(200, stream=httpx.ByteStream(body), request=httpx.Request(method, url))


@pytest.fixture
def own_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(searxng_program.sys, "platform", "linux")
    monkeypatch.delenv("HEARTH_SEARXNG_PORT", raising=False)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    served = GitHub()
    monkeypatch.setattr(searxng_install.httpx, "stream", served.stream)
    monkeypatch.setattr(searxng_install, "ARCHIVE_SHA256", hashlib.sha256(_TAR).hexdigest())

    def build(folder: Path) -> None:
        python_in(folder).parent.mkdir(parents=True)
        python_in(folder).touch()

    monkeypatch.setattr(searxng_install, "_environment", build)
    return served


def _earlier(program: Program) -> None:
    python_in(program.folder).parent.mkdir(parents=True)
    python_in(program.folder).touch()
    (program.folder / "pin").write_text("earlier\n", "utf-8")


def test_it_appears_complete_and_replaces_an_earlier_one(github: GitHub, tmp_path: Path) -> None:
    program, replaced = Program(tmp_path), []
    assert program.state() == "missing"
    _earlier(program)
    assert program.state() == "outdated"
    searxng_install.install(program, lambda: replaced.append(program.state()))
    assert (program.state(), replaced) == ("current", ["outdated"])
    source = program.folder / "src"
    assert (source / "searx/webapp.py").read_text("utf-8") == "run()"
    assert "VERSION_STRING" in (source / "searx/version_frozen.py").read_text("utf-8")
    assert (source / "LICENSE").is_file() and not (source / "docs").exists()
    assert [entry.name for entry in (tmp_path / "search").iterdir()] == ["program"]


def test_a_download_that_breaks_starts_again(github: GitHub, tmp_path: Path) -> None:
    whole = github.bodies[0]
    github.bodies = [whole[: len(whole) // 2], whole]
    searxng_install.install(Program(tmp_path), lambda: None)
    assert (github.asked, Program(tmp_path).state()) == (2, "current")


@pytest.mark.parametrize("fault", ["another archive", "broken off", "packages", "daemon"])
def test_a_failure_keeps_the_earlier_program_and_leaves_no_parts(
    github: GitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    program = Program(tmp_path)
    _earlier(program)
    (tmp_path / "search/program.new").mkdir()  # an interrupted run left this

    def fail(*_: object) -> None:
        raise ValueError(fault)

    if fault == "another archive":
        github.bodies = [gzip.compress(_archive(**{"searx/webapp.py": "other()"}))]
    elif fault == "broken off":
        github.bodies = [github.bodies[0][:40]]
    elif fault == "packages":
        monkeypatch.setattr(searxng_install, "_environment", fail)
    with pytest.raises(ValueError, match=r"not the one|Could not download|packages|daemon"):
        searxng_install.install(program, fail if fault == "daemon" else lambda: None)
    assert program.state() == "outdated"
    assert [entry.name for entry in (tmp_path / "search").iterdir()] == ["program"]


def test_a_member_outside_the_archive_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / "a.tar").write_bytes(_archive(**{"searx/../../../outside": "x"}))
    with pytest.raises(tarfile.FilterError):
        searxng_install._unpack(tmp_path / "a.tar", tmp_path / "in/src")
    assert not (tmp_path / "outside").exists()


def test_every_dependency_has_a_version_and_hashes() -> None:
    text = searxng_program.requirements().decode()
    entries = [e for e in re.split(r"\n(?=[a-z])", text) if not e.startswith("#")]
    assert len(entries) > 20
    assert all("==" in e.splitlines()[0] and "--hash=sha256:" in e for e in entries)


def test_both_ways_of_running_search_use_the_same_release() -> None:
    compose = searxng_program.files("hearth.setup").joinpath("data", "compose.yaml")
    version = searxng_program.VERSION.replace("+", "-")
    assert f"searxng/searxng:{version}\n" in compose.read_text("utf-8")
    assert COMMIT.startswith(version.rpartition("-")[2])


def test_only_a_home_without_docker_or_an_address_runs_the_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default, chosen = SearchSettings(), SearchSettings(searxng_url="http://127.0.0.1:8081")
    assert runs_program(tmp_path, default)
    assert not runs_program(tmp_path, chosen)
    monkeypatch.setattr(searxng_program.sys, "platform", "win32")
    assert not runs_program(tmp_path, default)
    monkeypatch.setattr(searxng_program.sys, "platform", "darwin")
    (tmp_path / "search").mkdir()
    (tmp_path / "search/.env").touch()
    assert not runs_program(tmp_path, default)


@pytest.fixture
def lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.delenv("HEARTH_SEARCH__SEARXNG_URL", raising=False)
    monkeypatch.setattr(default_server, "answers", lambda: False)
    monkeypatch.setattr(default_server, "is_hearths", lambda: False)
    monkeypatch.setattr(setup, "_stop_daemon", lambda: None)
    return []


def test_setup_installs_once_and_docker_users_keep_their_container(
    github: GitHub, lines: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert setup._install_program(lines.append) is None
    assert setup._install_program(lines.append) is None
    assert github.asked == 1
    assert Program(tmp_path).state() == "current"
    assert (tmp_path / "search/program/pin").read_text("utf-8") == pin() + "\n"
    (tmp_path / "search/.env").touch()
    assert not setup._own_program()
    monkeypatch.setattr(setup, "docker_problem", lambda: "Start Docker")
    assert setup._start_container(lines.append) == "Start Docker"
    assert "USAGE.md#leave-docker" in lines[-1]


def _docker_lists(monkeypatch: pytest.MonkeyPatch, *containers: str) -> None:
    listed = subprocess.CompletedProcess([], 0, "\n".join(containers), "")
    monkeypatch.setattr(default_server.subprocess, "run", lambda *_, **__: listed)
    monkeypatch.setattr(default_server, "answers", lambda: True)
    monkeypatch.setattr(default_server, "is_hearths", _is_hearths)


_is_hearths = default_server.is_hearths


@pytest.mark.usefixtures("github")
@pytest.mark.parametrize("container", ["checkout\tsearxng\tanything", "\tsearxng\thearth-3585"])
def test_setup_keeps_the_container_of_a_checkout(
    lines: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, container: str
) -> None:
    _docker_lists(monkeypatch, container)
    assert setup._install_program(lines.append) is None
    assert not Program(tmp_path).chosen
    assert lines == ["Search keeps using the SearXNG at http://127.0.0.1:8081."]


@pytest.mark.usefixtures("github")
@pytest.mark.parametrize("containers", [(), ("\tweb\tshop",)])
def test_a_stranger_on_the_default_port_is_not_used_even_after_it_answered_searches(
    lines: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, containers: tuple[str, ...]
) -> None:
    (tmp_path / "logs").mkdir()
    entry = '{"operation": "search", "status": "ok"}\n'  # before setup, or after --no-search
    (tmp_path / "logs/hearthd.jsonl").write_text(entry, "utf-8")
    _docker_lists(monkeypatch, *containers)
    assert setup._install_program(lines.append) is None
    assert Program(tmp_path).state() == "current" and Program(tmp_path).chosen
    assert "A server answers at http://127.0.0.1:8081. hearth does not use it" in lines[0]


def test_after_a_failed_install_a_stranger_is_still_not_used(
    github: GitHub, lines: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.bodies = [b"not gzip"]
    assert setup._install_program(lines.append) is not None
    monkeypatch.setattr(default_server, "answers", lambda: True)
    monkeypatch.setattr(default_server, "is_hearths", lambda: True)
    assert Program(tmp_path).chosen
    assert setup._install_program(lines.append) is not None


def test_a_failed_install_is_a_problem_with_its_reason(github: GitHub, lines: list[str]) -> None:
    github.bodies = [b"not gzip"]
    problem = setup._install_program(lines.append)
    assert problem is not None and "Could not download SearXNG" in problem


def test_a_failed_update_leaves_search_as_it_was(
    github: GitHub, lines: list[str], tmp_path: Path
) -> None:
    _earlier(Program(tmp_path))
    github.bodies = [b"not gzip"]
    assert setup._install_program(lines.append) is None
    assert "Search keeps the SearXNG installed before" in lines[-1]
