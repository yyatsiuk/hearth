"""Does the installed hearth read a page with the library inside it, and like Python?

usage: installed_check.py            a build for this system: Rust must read the page
       installed_check.py --without  a build without the library: Python must read it
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime

from hearth.engine import core
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource

URL = "https://site.example/story"
TEXT = "The harbour bridge opened to walkers again after a winter of repairs. " * 6
PAGE = f"""<html><head><title> Harbour  bridge </title></head>\
<body><nav><a href="/a">Home</a></nav>\
<main><h1>Harbour bridge</h1>\
<p>{TEXT}</p>
<table><tr><th>Part</th><th>Cost</th></tr>\
<tr><td>Deck</td><td>1,200 €</td></tr>\
<tr><td>Rail</td><td>340 €</td></tr></table>
<p>Read <a href="/plan?a=1&amp;b=2">the plan</a> or <b>call</b>: naïve café, 北京, 🙂.</p>\
</main></body></html>"""


def read(mode: core.Mode) -> tuple[Document, str | None, dict[str, int]]:
    core.reset_counts()
    reason = core.use(mode)
    headers = {"Content-Type": "text/html; charset=utf-8"}
    raw = RawResource(
        url=URL,
        final_url=URL,
        status=200,
        headers=headers,
        body=PAGE.encode(),
        fetched_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )
    return read_plain(raw, ScrapeOptions()), reason, core.counts()


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="LOG %(levelname)s %(name)s: %(message)s")
    rust, reason, counts = read("rust")
    python, _, _ = read("python")
    sys.stdout.write(
        f"Python {sys.version.split()[0]} on {sys.platform}; counts {counts}; reason {reason}; "
        f"same as Python's read: {rust == python}\n"
    )
    expected = {} if "--without" in sys.argv else {"read": 1}
    return 0 if counts == expected and python.markdown and rust == python else 1


if __name__ == "__main__":
    raise SystemExit(main())
