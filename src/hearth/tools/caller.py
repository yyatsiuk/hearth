"""Spell hearth's own hints at their point of origin, leaving page text untouched."""

import json
import re
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from hearth.tools.sets import ToolSet, listed

type Surface = Literal["cli", "mcp"]
_caller: ContextVar[tuple[Surface, str, ToolSet]] = ContextVar(
    "reply_caller", default=("mcp", "scrape", "all")
)
_sizing: ContextVar[bool] = ContextVar("sizing_reply", default=False)


@contextmanager
def notice_budget() -> Iterator[None]:
    """Reserve the established notice widths when packing several pages in one reply.

    A shorter instruction must not buy extra words from one page or displace the next.
    This rendering supplies lengths only, and never leaves the packer.
    """
    token = _sizing.set(True)
    try:
        with replying("mcp", "scrape"):
            yield
    finally:
        _sizing.reset(token)


def sizing() -> bool:
    return _sizing.get()


@contextmanager
def replying(source: Surface, tool: str, tool_set: ToolSet = "all") -> Iterator[None]:
    token = _caller.set((source, tool, tool_set))
    try:
        yield
    finally:
        _caller.reset(token)


def command() -> str:
    return _caller.get()[1]


def available(tool: str) -> bool:
    surface, _, setting = _caller.get()
    names = listed(setting)
    return surface == "cli" or names is None or tool in names


def words(mcp: str, cli: str) -> str:
    return cli if _caller.get()[0] == "cli" else mcp


def arg(name: str, value: int | str | None = None) -> str:
    flag = {
        "save_to": "-o FILE",
        "out_dir": "-o DIR",
        "timeout_s": "--timeout",
        "urls": "--url",
        "vins": "--vin",
    }.get(name, "--" + name.replace("_", "-"))
    if value is None:
        return words(name, flag)
    return words(f"{name}={value}", f"{flag} {value}")


def save_step(path: str, cli: str = "-o FILE", choices: str = "") -> str:
    """The call that writes a read to a file: `save`, or -o on the command line."""
    return words(f'save(url, path="{path}"{choices})', cli)


def scrape_step(mcp: str, cli: str) -> str:
    """An explicit switch to the single-page reader for options an aggregate lacks."""
    return words(f"scrape(url, {mcp})", f"hearth scrape URL {cli}")


# The unlock advice as the reader stores it for every caller (engine/detect/checks.py and
# engine/ladder/recent_checks.py), also in cached results.
_UNLOCK_ADVICE = re.compile(
    r"(?P<lead>person can pass this check once in a Chrome window hearth opens: )?"
    r"[Aa]sk the user to (?:open the page once in Chrome or )?run "
    r"`hearth unlock (?P<quoted>[^`]+)`(?P<again> again)?"
    r"(?:, then (?:retry once|try a fresh read))?\."
)
_TOOL_DOES = "It opens a Chrome window, alerts the user and returns the page once they pass."


def unlock_step(text: str) -> str:
    """Name the unlock tool where the connection lists it; elsewhere the command stays.

    2026-12-10: agents told to ask the user to run `hearth unlock` reported the page blocked.
    """
    if words("mcp", "cli") == "cli" or not available("unlock"):
        return text
    return _UNLOCK_ADVICE.sub(_unlock_call, text)


def _unlock_call(match: re.Match[str]) -> str:
    try:
        (url,) = shlex.split(match["quoted"])
    except ValueError:
        return match[0]
    call = f"unlock(url={json.dumps(url)})"
    if match["lead"]:
        return f"person can pass this check: call {call}. {_TOOL_DOES}"
    verb = "Call" if match[0][0] == "A" else "call"
    return f"{verb} {call}{match['again'] or ''}. {_TOOL_DOES}"


def data_body(xml: bool = False) -> str:
    kind, endings = ("XML", ".xml, .atom or .rss") if xml else ("JSON", ".json")
    suffix = ".xml" if xml else ".json"
    if command() != "scrape":
        step = save_step(f"FILE{suffix}", f"hearth scrape URL -o FILE{suffix}")
        return f"Save the exact body: {step}."
    save = "save_to (CLI: -o)" if sizing() else save_step(f"data{suffix}")
    return f"{save} with a path ending in {endings} writes the exact {kind} body."
