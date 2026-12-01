"""The data files a page links, named when a question matches none of its text.

A statistics page can hold its numbers only in a chart, so a question for one month's value
matches nothing in the text read, while the page links a CSV download that holds it
(ONS time series, 2026-11-30). The reply then names those links, and only links the page
has: an address is never built from a pattern.
"""

import re

_LINK = re.compile(r"(?<!!)\[([^\]\n]*)\]\(\s*<?(https?://[^\s)>]+)")
_FILE = re.compile(r"csv|xlsx?", re.I)
_DATA = re.compile(r"csv|xlsx?|download", re.I)
MAX_DOWNLOADS = 3


def data_downloads(markdown: str) -> tuple[tuple[str, str], ...]:
    """Up to three (label, address) pairs whose label or address says csv, xlsx or download."""
    found: dict[str, str] = {}
    for label, address in _LINK.findall(markdown):
        if address not in found and _DATA.search(label + " " + address):
            # The line sits outside the untrusted block: keep only a short label.
            found[address] = " ".join(label.split())[:30]
    # A link that names a file type outranks one that only says "download"; page order within.
    ranked = sorted(found.items(), key=lambda item: not _FILE.search(item[0] + " " + item[1]))
    return tuple((label, address) for address, label in ranked[:MAX_DOWNLOADS])


def downloads_line(markdown: str) -> str:
    """One line naming the page's own data downloads; empty when it links none."""
    links = data_downloads(markdown)
    if not links:
        return ""
    named = "; ".join(f"{label or 'download'}: {address}" for label, address in links)
    return f"The page links data downloads ({named}); scrape one to read its values."
