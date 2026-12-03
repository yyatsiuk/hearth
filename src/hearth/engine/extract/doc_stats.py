"""Counts for Markdown returned by a reader."""

import re

from hearth.engine.content import content_units
from hearth.models import DocStats


def stats(markdown: str, links: tuple[str, ...] = ()) -> DocStats:
    return DocStats(
        words=content_units(markdown),
        chars=len(markdown),
        links=len(links),
        headings=len(re.findall(r"^#{1,6} ", markdown, re.M)),
        code_blocks=len(re.findall(r"^`{3,}[^`\n]*$", markdown, re.M)) // 2,
        tables=len(re.findall(r"^\|(?:\s*:?-+:?\s*\|)+\s*$", markdown, re.M)),
    )
