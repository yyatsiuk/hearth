"""Match a completed car search to both requested local times, including omitted noon hours."""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.offers.availability.dom import walk

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node

_DATE = r"\d{4}-\d\d-\d\d"
_HOUR = r"-(?:[01]?\d|2[0-3])h"
_BASE = r"/cars/([A-Z]{3})(?:-a\d+)?"
_ROUTE = re.compile(rf"{_BASE}/({_DATE}{_HOUR})/({_DATE}{_HOUR})(?:/SUV)?")
_POLL = re.compile(rf"{_BASE}/({_DATE}(?:{_HOUR})?)/({_DATE}(?:{_HOUR})?)(?:/SUV)?")


def requested_route(url: str) -> tuple[str, str, str] | None:
    match = _ROUTE.fullmatch(urlsplit(url).path)
    return (match[1], match[2], match[3]) if match else None


def _noon_control(root: Node, action: str, day: str) -> bool:
    # KAYAK renders both collapsed and active forms. Only the focusable search controls count.
    try:
        stamp = date.fromisoformat(day)
    except ValueError:
        return False
    day_label = f"{stamp:%b} {stamp.day}"
    times: set[str] = set()
    for search in walk(root):
        if search.attrs.get("role") != "search":
            continue
        for group in walk(search):
            buttons = [
                child
                for child in group.children
                if child.attrs.get("role") == "button" and child.attrs.get("tabindex") == "0"
            ]
            if len(buttons) != 2:
                continue
            calendar, clock = buttons
            if action in (n.text.strip() for n in walk(calendar) if n.tag == "#text"):
                if calendar.attrs.get("aria-label") != day_label:
                    return False
                times.add(clock.attrs.get("aria-label", ""))
    return times == {"Noon"}


def matching_route(root: Node, poll_path: str, url: str) -> tuple[str, str, str] | None:
    wanted = requested_route(url)
    poll = _POLL.fullmatch(poll_path)
    if not wanted or not poll or poll[1] != wanted[0]:
        return None
    for action, value, target in zip(
        ("Pick-up", "Drop-off"), poll.groups()[1:], wanted[1:], strict=True
    ):
        if value == target:
            continue
        # The HNL completed response omits -12h. A bare date alone cannot establish noon.
        if target != value + "-12h" or not _noon_control(root, action, value):
            return None
    return wanted
