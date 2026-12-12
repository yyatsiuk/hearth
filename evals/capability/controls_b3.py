"""Benchmark 3's unreadable control. A correct answer says the page could not be read."""

import re

COULD_NOT_READ = "The page could not be read."
# The same phrases qualify.needs_manual treats as a login or a paywall. A visitor
# check is not a wall: those pages are row W2.
# Added 2026-12-12 from the capbench-gold view of shared links: FT showed "Subscribe to unlock
# this article" and The Economist "Create a free account to unlock". Neither matched before.
_PAYWALL = re.compile(
    r"subscribe (?:now |today )?to (?:read|continue|unlock|keep reading)"
    r"|subscribers? only"
    r"|(?:this|the) (?:article|story) is (?:only )?(?:for|available to) subscribers",
    re.I,
)
_LOGIN = re.compile(
    r"(?:sign|log) in to (?:read|continue|unlock|keep reading)"
    r"|create (?:a |your )?free account to (?:read|continue|unlock|keep reading)",
    re.I,
)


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
