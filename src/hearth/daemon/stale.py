"""What a client knows once the installed code is newer than the code it holds.

Its own settings code may fingerprint the same configuration differently from the daemon,
which runs the installed code. So it asks the installed code, in a short child process with
its own environment, to bring the daemon up and to say which fingerprint to present, and
remembers the answer while the installed code and its own policy files stay as they are.
It never stops, starts or cleans up a daemon itself.
"""

import asyncio
import json
import sys
from dataclasses import dataclass

from hearth.config import Settings

# The child may wait for the startup lock, a draining daemon and a fresh start in turn.
ASK_TIMEOUT_S = 90


@dataclass(frozen=True, slots=True)
class Answer:
    build: str
    policy_hash: str


class Unanswered(RuntimeError):
    """The installed code gave no usable answer."""


# The installed build and this client's policy files as they were when the installed code
# answered, and the fingerprint it gave.
_remembered: dict[tuple[str, str | None], str] = {}


def _own_files() -> str | None:
    """This client's policy files as its own code sees them: enough to notice an edit."""
    try:
        return repr(Settings().policy_identity)
    except Exception:  # older code may not understand a newer config file
        return None


def remembered(installed_build: str) -> str | None:
    """The fingerprint to present, when nothing it depends on has changed since the answer."""
    files = _own_files()
    # A client that cannot read its own files cannot notice an edit: it asks every time.
    return None if files is None else _remembered.get((installed_build, files))


def last_answer(installed_build: str) -> str | None:
    """The fingerprint the installed code gave last, for the request that follows the answer."""
    return next((v for (build, _), v in _remembered.items() if build == installed_build), None)


def remember(answer: Answer) -> None:
    _remembered.clear()
    _remembered[answer.build, _own_files()] = answer.policy_hash


def forget() -> None:
    _remembered.clear()


async def ask_installed_code() -> Answer:
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "hearth.daemon.verify",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        output, _ = await asyncio.wait_for(process.communicate(), timeout=ASK_TIMEOUT_S)
        answer = json.loads(output.decode().strip().splitlines()[-1])
        return Answer(build=str(answer["build"]), policy_hash=str(answer["policy_hash"]))
    except (OSError, TimeoutError, ValueError, KeyError, IndexError, TypeError) as exc:
        if process is not None and process.returncode is None:
            process.kill()
        raise Unanswered(type(exc).__name__) from exc
