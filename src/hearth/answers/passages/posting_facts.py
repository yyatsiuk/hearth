"""A job posting's own facts, the first thing a focused reply answers from.

The reader writes a posting's facts first (engine/extract/posting/facts.py). A question for its
pay, dates or place is answered from them, then from the posting's own matching passages,
never from the jobs a page lists below it: builtin.com said "Nothing matched the query"
for "pay salary range" while its head block read "250K-280K Annually" (2026-11-26).
"""

import re

_START = "**Job posting"
_END = re.compile(r"\*Posting facts from this page's own [^*\n]+\.\*")
_FACTS_CHARS = 8000
_ASKED = {
    "pay": re.compile(
        r"\b(?:pay|paid|salary|salaries|compensation|wages?|range|hourly|how much|rate|"
        r"earn(?:s|ings)?|grade)\b",
        re.I,
    ),
    "dates": re.compile(
        r"\b(?:posted|post date|closing|closes?|deadline|still open|open until|expired?|"
        r"valid through|when)\b",
        re.I,
    ),
    "place": re.compile(r"\b(?:where|place|location|located|remote|city|office|onsite)\b", re.I),
}
_HOLDS = {
    "pay": re.compile(r"^- \*\*Pay", re.M),
    "dates": re.compile(r"^- \*\*(?:Posted|Open|Valid through|Status)\*\*", re.M),
    "place": re.compile(r"^- \*\*(?:Place|Remote|Remote job|Telework eligible)\*\*", re.M),
}
_OTHER_JOBS = re.compile(
    r"^#{1,6} .*\b(?:similar|related|recommended|more|other)\b.{0,30}\b(?:jobs?|roles|"
    r"positions|openings|companies)\b",
    re.I | re.M,
)


def posting_facts(markdown: str) -> tuple[str, str] | None:
    """The reader's posting facts at the start of a page and the page after them."""
    if not markdown.startswith(_START):
        return None
    end = _END.search(markdown, 0, _FACTS_CHARS)
    if end is None:
        return None
    return markdown[: end.end()], markdown[end.end() :].lstrip("\n")


def answers(block: str, query: str) -> bool:
    """Whether the question asks for pay, dates or place and the block states it."""
    asked = [kind for kind, rule in _ASKED.items() if rule.search(query)]
    return bool(asked) and any(_HOLDS[kind].search(block) for kind in asked)


def own_part(rest: str) -> str:
    """The page before its first section about other jobs."""
    found = _OTHER_JOBS.search(rest)
    return rest[: found.start()].rstrip() if found else rest


# The reader's own first line about what the page is (engine/document/empty_app.py,
# engine/extract/posting/board_line.py) stays at the head of a focused reply.
_NOTICE = re.compile(
    r"^(?:This page is a (?:search|booking|map) app: |This board lists \d[\d,]* jobs )[^\n]+"
)


def leading_notice(markdown: str) -> str:
    found = _NOTICE.match(markdown)
    return found[0] if found else ""
