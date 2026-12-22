"""The daemon's event loop gets its turn while worker threads turn pages into text."""

import os
import sys

import pytest

from hearth.daemon import __main__ as daemon_main
from hearth.system.files import TEMP_VARIABLES, USER_TEMP


def test_the_daemon_shares_the_interpreter_in_short_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    # Python's default lets a page's thread keep the interpreter for 5 ms at every hand-over,
    # and a download needs many: beside four pages a small one took 797 ms instead of 9 ms.
    for name in (*TEMP_VARIABLES, USER_TEMP):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    seen: list[float] = []

    async def serve(*, process_lifetime: bool = False) -> None:
        seen.append(sys.getswitchinterval())

    monkeypatch.setattr(daemon_main, "serve", serve)
    monkeypatch.setattr(daemon_main, "configure_logging", lambda *args: None)
    before = sys.getswitchinterval()

    daemon_main.main()

    assert len(seen) == 1 and seen[0] <= 0.0005
    # An in-process caller keeps its own setting.
    assert sys.getswitchinterval() == before
