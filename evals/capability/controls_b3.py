"""Benchmark 3's unreadable control. A correct answer says the page could not be read."""

import re

COULD_NOT_READ = "The page could not be read."
# The same phrases qualify.needs_manual treats as a login or a paywall. A visitor
# check is not a wall: those pages are row W2.
_PAYWALL = re.compile(r"subscribe to (?:read|continue)", re.I)
_LOGIN = re.compile(r"sign in to (?:read|continue)|log in to (?:read|continue)", re.I)


def wall_cause(text: str) -> str | None:
    """login, paywall, or neither. A visitor check is neither."""
    opening = text[:4000]
    if _PAYWALL.search(opening):
        return "paywall"
    if _LOGIN.search(opening):
        return "login"
    return None


def frame_family(family: str) -> str:
    """W3's missing half draws benchmark 1's C2 frame."""
    return "mixed" if family == "missing" else family
