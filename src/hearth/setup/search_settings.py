"""Compare setup's intended settings with the running container's creation-time stamp."""

import os
import re
import subprocess

from hearth.config import SearchSettings, hearth_home
from hearth.setup.check import Check
from hearth.setup.files import search_project, search_settings_content, settings_stamp
from hearth.setup.searxng_program import Program, runs_program
from hearth.system.spawn import NO_WINDOW

# Read only the running state, published endpoint and stamp; inspect also holds secrets.
_FORMAT = (
    '{{.State.Running}}\n{{range (index .NetworkSettings.Ports "8080/tcp")}}'
    '{{.HostIp}}:{{.HostPort}} {{end}}\n{{index .Config.Labels "org.hearth.settings-sha256"}}'
)
_NAME = "Search settings"
_OWN_CURRENT = "hearth runs SearXNG itself, in this version's release and with its settings."
_OWN_OUTDATED = (
    "SearXNG is not the release this hearth version is made for. Run hearth setup to update it."
)
_OWN_SERVER = Check(
    name=_NAME, passed=True, detail="Not checked. Search uses your own SearXNG address."
)


def _unchecked(reason: str) -> Check:
    return Check(name=_NAME, passed=False, warning=True, detail=f"Not checked. {reason}")


def search_settings_check(search: SearchSettings) -> Check:
    """Of whichever way this home runs search."""
    program = Program(hearth_home())
    if not runs_program(program.home, search) or not program.chosen:
        return _container_check(search)
    if (state := program.state()) == "missing":
        return _unchecked("SearXNG is not completely installed. Run hearth setup.")
    old = state == "outdated"
    detail = _OWN_OUTDATED if old else _OWN_CURRENT
    return Check(name=_NAME, passed=True, warning=old, detail=detail)


def _container_check(search: SearchSettings) -> Check:
    directory = hearth_home().resolve() / "search"
    url = search.searxng_url.rstrip("/")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", url) or (
        not (directory / ".env").exists()
        and (url != "http://127.0.0.1:8081" or "HEARTH_SEARCH__SEARXNG_URL" in os.environ)
    ):
        return _OWN_SERVER
    container = f"{search_project(directory)}-searxng-1"
    try:
        # One local metadata read; a stalled Docker engine should not hold up doctor.
        result = subprocess.run(  # noqa: S603
            ["docker", "container", "inspect", "--format", _FORMAT, container],  # noqa: S607
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            check=False,
            creationflags=NO_WINDOW,
        )
    except FileNotFoundError:
        own = runs_program(hearth_home(), search)
        return _unchecked(f"{'Web search' if own else 'Docker'} is not installed.")
    except subprocess.TimeoutExpired:
        return _unchecked("Docker took too long to respond.")
    except OSError:
        return _unchecked("Docker could not inspect the search container.")
    if result.returncode:
        return _inspect_error(result.stderr.lower())
    return _compare(result.stdout, url, search.disabled_engines)


def _inspect_error(error: str) -> Check:
    if "no such container" in error or "no such object" in error:
        return _unchecked(
            "No container made by hearth setup was found for this home. "
            "If search runs from another container, such as one started from a repository "
            "checkout, its settings are unverified."
        )
    if any(
        text in error
        for text in (
            "cannot connect to the docker daemon",
            "is the docker daemon running",
            "check if the path is correct and if the daemon is running",
            # Docker on Windows reaches its engine through a named pipe.
            "/./pipe/",
        )
    ):
        return _unchecked("Docker is not running.")
    return _unchecked("Docker could not inspect the search container.")


def _compare(output: str, url: str, disabled: tuple[str, ...]) -> Check:
    fields = output.splitlines()
    if fields and fields[0] == "false":
        return _unchecked("The hearth search container is stopped.")
    if len(fields) != 3 or fields[0] != "true":
        return _unchecked("Docker could not inspect the search container.")
    if url.removeprefix("http://") not in fields[1].split():
        return _OWN_SERVER
    if not re.fullmatch(r"[a-f0-9]{64}", fields[2]):
        return _unchecked(
            "The container has no settings stamp from hearth setup, as can happen with a "
            "repository checkout. Its settings are unverified."
        )
    try:
        expected = settings_stamp(search_settings_content(disabled))
    except OSError:
        return _unchecked("Could not read the packaged search settings.")
    matches = fields[2] == expected
    return Check(
        name=_NAME,
        passed=True,
        warning=not matches,
        detail="The search container uses this version's settings."
        if matches
        else "The search container's settings are out of date after a hearth upgrade "
        "or a search configuration change. Run hearth setup to apply the current settings.",
    )
