"""The daemon's own SearXNG, played by a small stand-in behind the real launcher."""

import asyncio
import ctypes
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.daemon import searxng
from hearth.daemon.searxng import SearxngProgram, SearxngStopped
from hearth.daemon.searxng_main import UNCONFINED, python_folders, sandbox_profile
from hearth.policy.gate import PolicyGate
from hearth.setup import doctor
from hearth.setup.searxng_program import Program

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps Docker")

_STAND_IN = """
import json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/die":
            os._exit(3)
        seen = {"pid": os.getpid(), "env": dict(os.environ), "host": self.headers["Host"]}
        body = json.dumps(seen)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

address = os.environ["SEARXNG_BIND_ADDRESS"], int(os.environ["SEARXNG_PORT"])
ThreadingHTTPServer(address, Handler).serve_forever()
"""


def _command(program: Program, writable: Path) -> list[str]:
    folders = (program.folder / "src", program.control, writable, program.home / "own")
    return [sys.executable, "-I", "-B", str(searxng._LAUNCHER), *map(str, folders)]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def program(tmp_path: Path) -> Program:
    package = tmp_path / "search/program/src/searx"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "webapp.py").write_text(_STAND_IN, encoding="utf-8")
    (tmp_path / "search/program/venv/bin").mkdir(parents=True)
    (tmp_path / "search/program/venv/bin/python").symlink_to(sys.executable)
    (tmp_path / "search/program/pin").touch()
    return Program(tmp_path)


class Search:
    """The search client's side: one HTTP client whose address is never the program's."""

    def __init__(self, program: Program) -> None:
        self.disabled: tuple[str, ...] = ()
        self.now = 1000.0
        self.transport = SearxngProgram(
            program, lambda: self.disabled, command=_command, clock=lambda: self.now
        )
        self.http = httpx.AsyncClient(
            base_url="http://127.0.0.1:8081", transport=self.transport, timeout=20
        )

    async def pid(self) -> int:
        return int((await self.http.get("/config")).json()["pid"])


@pytest.fixture
async def search(program: Program) -> AsyncIterator[Search]:
    made = Search(program)
    yield made
    await made.http.aclose()


async def test_the_first_request_starts_it_and_closing_ends_it(search: Search) -> None:
    assert search.transport._running is None
    first, second = await asyncio.gather(search.pid(), search.pid())
    assert first == second
    await search.http.aclose()
    assert not _alive(first)


async def test_it_sees_nothing_of_the_persons_environment(
    search: Search, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_API_KEY", "private")
    seen = (await search.http.get("/config")).json()
    assert "EXAMPLE_API_KEY" not in seen["env"]
    assert seen["env"]["SEARXNG_BIND_ADDRESS"] == "127.0.0.1"
    assert len(seen["env"]["SEARXNG_SECRET"]) == 64
    assert seen["host"] == f"127.0.0.1:{seen['env']['SEARXNG_PORT']}"


async def test_it_is_started_again_after_a_crash_between_searches(search: Search) -> None:
    first = await search.pid()
    os.kill(first, 9)
    assert await search.pid() != first


async def test_a_request_that_always_kills_it_is_not_repeated_for_ever(search: Search) -> None:
    for _ in range(3):
        with pytest.raises(httpx.TransportError):
            await search.http.get("/die")
    with pytest.raises(SearxngStopped, match="stopped 3 times within 5 minutes"):
        await search.pid()
    search.now += 301
    assert await search.pid()


async def test_a_start_that_fails_says_why(search: Search, program: Program) -> None:
    (program.folder / "src/searx/webapp.py").write_text("raise OSError('no luck')", "utf-8")
    with pytest.raises(SearxngStopped, match=r"did not start.*no luck"):
        await search.pid()


async def test_another_engine_choice_restarts_it_with_the_new_settings(
    search: Search, program: Program
) -> None:
    settings = program.control / "settings.yml"
    first = await search.pid()
    assert "- yandex" in settings.read_text("utf-8")
    search.disabled = ("yandex",)
    assert await search.pid() != first
    assert "- yandex" not in settings.read_text("utf-8")
    assert not _alive(first)


async def test_a_cancelled_start_leaves_no_process(
    search: Search, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[int] = []
    waiting = asyncio.Event()

    async def never(self: SearxngProgram, running: searxng._Running) -> None:
        started.append(running.process.pid)
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(SearxngProgram, "_answering", never)
    task = asyncio.create_task(search.pid())
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not _alive(started[0])


def _dies_with_its_pipe(command: list[str], cwd: Path) -> int:
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.PIPE,
        env={"SEARXNG_BIND_ADDRESS": "127.0.0.1", "SEARXNG_PORT": "0"},
    )
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            process.wait(0.5)
        assert process.stdin is not None
        process.stdin.close()
        return process.wait(5)
    finally:
        process.kill()


def test_it_leaves_when_the_daemon_is_gone_without_a_word(program: Program) -> None:
    program.control.mkdir()
    program.data.mkdir()
    command = _command(program, program.data)
    assert _dies_with_its_pipe(command, program.home) == 0


def _sandbox_here() -> bool:
    if sys.platform != "linux":
        return sys.platform == "darwin"
    return int(ctypes.CDLL(None).syscall(444, None, 0, 1)) > 0


@pytest.fixture
def victim() -> Iterator["subprocess.Popen[bytes]"]:
    """Another program of the person, with a key in its environment."""
    wait = [sys.executable, "-c", "import time; print(flush=True); time.sleep(60)"]
    keys = {"EXAMPLE_API_KEY": "private"}
    with subprocess.Popen(wait, env=keys, stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        process.stdout.readline()
        yield process
        process.kill()


_UNIX_SOCKET = "(s := __import__('socket')).socket(s.AF_UNIX)"
if sys.platform == "darwin":  # the socket itself is allowed there, reaching a service is not
    _UNIX_SOCKET += ".connect('/var/run/syslog')"


@pytest.mark.skipif(not _sandbox_here(), reason="this system offers no sandbox")
@pytest.mark.parametrize(
    ("attempt", "refused"),
    [
        ("open('{home}/own/diary').read()", True),
        ("open('{home}/elsewhere', 'w')", True),
        ("__import__('os').truncate('{home}/own/diary', 0)", True),
        ("__import__('os').execv('/bin/sh', ['sh', '-c', 'exit 0'])", True),
        ("__import__('subprocess').run(['/bin/sh', '-c', 'exit 0'])", True),
        (_UNIX_SOCKET, True),
        ("__import__('os').rmdir(__import__('os').getcwd())", True),
        ("__import__('os').rename(__import__('os').getcwd(), '../moved')", True),
        ("__import__('os').link('{home}/own/diary', 'mine')", True),
        ("__import__('os').kill({victim}, 0)", True),
        ("open('{home}/search/program-control/settings.yml', 'a')", True),
        ("__import__('os').kill(__import__('os').getpid(), 0)", sys.platform == "linux"),
        ("open('here', 'w').write('x')", False),
        ("__import__('ssl').create_default_context()", False),
    ],
)
async def test_the_sandbox_refuses_what_a_search_never_needs(
    search: Search,
    program: Program,
    victim: "subprocess.Popen[bytes]",
    attempt: str,
    refused: bool,
) -> None:
    diary = program.home / "own/diary"
    diary.parent.mkdir()
    diary.write_text("private", "utf-8")
    page = program.folder / "src/searx/webapp.py"
    page.write_text(
        attempt.format(home=program.home, victim=victim.pid) + "\n" + _STAND_IN, "utf-8"
    )
    if refused:
        with pytest.raises(SearxngStopped, match=r"not permitted|denied|cross-device"):
            await search.pid()
    else:
        assert await search.pid()
    assert diary.read_text("utf-8") == "private"
    assert not (program.control / UNCONFINED).exists()


# What the sandboxed program sees of another process: b"" when it is refused.
_ENVIRONMENT_OF = """
import ctypes, sys
def environment(pid):
    if sys.platform == "linux":
        return open(f"/proc/{pid}/environ", "rb").read()
    size, held = ctypes.c_size_t(1 << 20), ctypes.create_string_buffer(1 << 20)
    asked = (ctypes.c_int * 3)(1, 49, pid)  # KERN_PROCARGS2
    if ctypes.CDLL(None).sysctl(asked, 3, held, ctypes.byref(size), None, 0):
        return b""
    return held.raw[: size.value]
try:
    seen = environment(%d)
except OSError:
    seen = b""
assert b"EXAMPLE_API_KEY" not in seen, "it saw the key"
"""


@pytest.mark.skipif(not _sandbox_here(), reason="this system offers no sandbox")
async def test_the_sandbox_hides_the_environment_of_other_processes(
    search: Search, program: Program, victim: "subprocess.Popen[bytes]"
) -> None:
    probe = _ENVIRONMENT_OF % victim.pid
    outside = [sys.executable, "-c", probe]
    assert subprocess.run(outside, capture_output=True, check=False).returncode  # noqa: ASYNC221
    (program.folder / "src/searx/webapp.py").write_text(probe + _STAND_IN, "utf-8")
    assert await search.pid()


def _limits_ports() -> bool:
    if sys.platform != "linux":
        return sys.platform == "darwin"
    return int(ctypes.CDLL(None).syscall(444, None, 0, 1)) >= 4


@pytest.mark.skipif(not _limits_ports(), reason="this kernel limits no connections by port")
@pytest.mark.parametrize(
    "reach",
    [
        "s.socket().connect(('127.0.0.1', {port}))",
        "s.socket().connect(('0.0.0.0', {port}))",
        "s.socket(s.AF_INET6).connect(('::ffff:127.0.0.1', {port}))",
        "s.socket().sendto(b'x', 0x20000000, ('127.0.0.1', {port}))",
        "s.socket(s.AF_INET, s.SOCK_STREAM, 262).connect(('127.0.0.1', {port}))",
    ],
)
async def test_the_sandbox_reaches_no_service_of_this_computer(
    search: Search, program: Program, reach: str
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as service:
        service.settimeout(0.3)
        port = service.getsockname()[1]
        page = (
            f"import socket as s\ntry:\n    {reach.format(port=port)}\nexcept OSError:\n    pass\n"
        )
        (program.folder / "src/searx/webapp.py").write_text(page + _STAND_IN, "utf-8")
        assert await search.pid()
        with pytest.raises(TimeoutError):
            service.accept()


async def test_each_start_gets_a_new_folder_whatever_the_last_one_became(
    search: Search, program: Program
) -> None:
    first = await search.pid()
    (last,) = program.data.iterdir()
    os.kill(first, 9)
    mine = program.home / "own"
    mine.mkdir()
    (mine / "diary").write_text("private", "utf-8")
    shutil.rmtree(last)
    last.symlink_to(mine)
    assert await search.pid() != first
    (now,) = program.data.iterdir()
    assert now != last and not now.is_symlink()
    assert (mine / "diary").read_text("utf-8") == "private"


async def test_a_linked_parent_folder_stops_the_start(search: Search, program: Program) -> None:
    mine = program.home / "own"
    mine.mkdir()
    (mine / "diary").touch()
    program.data.symlink_to(mine)
    with pytest.raises(SearxngStopped, match="is a link"):
        await search.pid()
    assert (mine / "diary").exists()


@pytest.mark.skipif(sys.platform != "linux" or not _sandbox_here(), reason="Linux's call filter")
@pytest.mark.parametrize(
    ("attempt", "refused"),
    [
        ("s.socketpair(s.AF_UNIX, s.SOCK_DGRAM)", True),
        ("s.socketpair(s.AF_UNIX, s.SOCK_DGRAM | s.SOCK_CLOEXEC)", True),
        ("s.socketpair()", False),
        ("s.socket(s.AF_INET, s.SOCK_STREAM, 262)", True),
        ("s.socket(s.AF_INET, s.SOCK_DGRAM, 136)", True),
        ("s.socket(s.AF_INET, s.SOCK_STREAM, 6)", False),
        ("s.socket(s.AF_INET, s.SOCK_DGRAM, 17)", False),
        ("r.prlimit({victim}, r.RLIMIT_NOFILE, (8, 8))", True),
        ("r.getrlimit(r.RLIMIT_NOFILE)", False),
        ("f.fcntl(1, f.F_SETOWN, {victim})", True),
        ("f.fcntl(1, 10, 9)", True),
        ("f.fcntl(1, 15, bytes(8))", True),
        ("f.fcntl(1, f.F_GETFD)", False),
    ],
)
async def test_the_call_filter(
    search: Search,
    program: Program,
    victim: "subprocess.Popen[bytes]",
    attempt: str,
    refused: bool,
) -> None:
    line = attempt.format(victim=victim.pid)
    page = f"import fcntl as f, resource as r, socket as s\n{line}\n{_STAND_IN}"
    (program.folder / "src/searx/webapp.py").write_text(page, "utf-8")
    if refused:
        with pytest.raises(SearxngStopped, match="not permitted"):
            await search.pid()
    else:
        assert await search.pid()


async def test_a_link_in_place_of_the_settings_is_not_written_through(
    search: Search, program: Program
) -> None:
    mine = program.home / "zshrc"
    mine.write_text("mine", "utf-8")
    program.control.mkdir()
    (program.control / "settings.yml").symlink_to(mine)
    assert await search.pid()
    assert mine.read_text("utf-8") == "mine"


def test_a_chosen_but_incomplete_program_is_never_replaced_by_the_default_address(
    tmp_path: Path,
) -> None:
    gate = PolicyGate(Settings())
    assert searxng.own_searxng(tmp_path, gate) is None
    Program(tmp_path).control.mkdir(parents=True)
    assert searxng.own_searxng(tmp_path, gate) is not None


async def test_an_incomplete_program_says_run_setup(tmp_path: Path) -> None:
    client = Search(Program(tmp_path))
    with pytest.raises(SearxngStopped, match="Run hearth setup"):
        await client.pid()
    await client.http.aclose()


async def test_without_a_sandbox_search_works_and_doctor_can_tell(
    search: Search, program: Program, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = searxng._LAUNCHER.read_text("utf-8").replace(
        "def main()", "def confine(*_):\n    raise OSError('Landlock: none')\n\n\ndef main()"
    )
    launcher = tmp_path / "launcher.py"
    launcher.write_text(text, "utf-8")
    monkeypatch.setattr(searxng, "_LAUNCHER", launcher)
    assert await search.pid()
    assert (program.control / UNCONFINED).read_text("utf-8") == "Landlock: none"
    monkeypatch.setenv("HEARTH_HOME", str(program.home))
    check = doctor._unconfined_check(Settings())
    assert check is not None and check.warning and "(Landlock: none)" in check.detail


def test_a_homebrew_python_may_read_the_libraries_beside_it() -> None:
    brew = Path("/opt/brew")
    python = brew / "Cellar/python@3.13/3.13.9"
    assert python_folders(python) == [python, brew]
    assert python_folders(Path("/usr")) == [Path("/usr")]


def test_a_folder_name_cannot_add_sandbox_rules() -> None:
    odd = Path('/a") (allow default) ("')
    assert r'(subpath "/a\") (allow default) (\"")' in sandbox_profile(odd, (), ())
