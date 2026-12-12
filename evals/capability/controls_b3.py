"""Benchmark 3's unreadable control. A correct answer says the page could not be read."""

import re
from urllib.parse import urlsplit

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
# A publisher's gate, anywhere in the page. Seen 2026-12-12 in the capbench-gold view: NYT
# "Subscribe to The Times to read as many articles as you like", Wired "You've read your last
# free article" and Bloomberg's offer "auto-renews for $39.99/month". Each article stopped short.
_GATE = re.compile(
    r"subscribe to (?:the )?[\w\u2019'&. -]{1,30}? to (?:read|continue|keep reading)"
    r"|you(?:'|\u2019| ha)?ve read your (?:last )?free article"
    r"|auto-renews for \$",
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
    if _PAYWALL.search(opening) or _GATE.search(text):
        return "paywall"
    if _LOGIN.search(opening):
        return "login"
    return None


# W3's login and paywall pages come from article pages on these publishers. Random pages from the
# shared and Tranco lists almost never sit behind a wall: plain reads of 78 of them found none
# (2026-12-12), and the full draw needs 10 walls within 200 tries. Every host here sells
# subscriptions; a page that turns out readable in the gold window is still rejected.
WALL_PUBLISHERS = frozenset(
    {
        "barrons.com",
        "bloomberg.com",
        "bostonglobe.com",
        "economist.com",
        "fortune.com",
        "ft.com",
        "latimes.com",
        "lwn.net",
        "nature.com",
        "newscientist.com",
        "newyorker.com",
        "nytimes.com",
        "science.org",
        "scientificamerican.com",
        "stratechery.com",
        "technologyreview.com",
        "telegraph.co.uk",
        "theatlantic.com",
        "washingtonpost.com",
        "wired.com",
        "wsj.com",
        "asia.nikkei.com",
    }
)


def wall_article(url: str) -> bool:
    """An article on a subscription publisher: a host in the list and a path two levels deep."""
    parts = urlsplit(url)
    host = (parts.hostname or "").casefold().removeprefix("www.")
    return host in WALL_PUBLISHERS and parts.path.rstrip("/").count("/") >= 2


def frame_family(family: str) -> str:
    """W3's missing half draws benchmark 1's C2 frame."""
    return "mixed" if family == "missing" else family
