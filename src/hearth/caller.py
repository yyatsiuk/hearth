"""Spell hearth's own hints at their point of origin, leaving page text untouched."""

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


def scrape_step(mcp: str, cli: str) -> str:
    """An explicit switch to the single-page reader for options an aggregate lacks."""
    return words(f"scrape(url, {mcp})", f"hearth scrape URL {cli}")


def data_body(xml: bool = False) -> str:
    kind, endings = ("XML", ".xml, .atom or .rss") if xml else ("JSON", ".json")
    save = "save_to (CLI: -o)" if sizing() else arg("save_to")
    if command() != "scrape":
        suffix = ".xml" if xml else ".json"
        return (
            "Save the exact body: "
            + scrape_step(f'save_to="FILE{suffix}"', f"-o FILE{suffix}")
            + "."
        )
    return f"{save} with a path ending in {endings} writes the exact {kind} body."
