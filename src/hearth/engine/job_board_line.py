"""A job board's front page whose list is not in the text read names the call that reads it.

An employer's job-boards.greenhouse.io page says "N jobs" and draws only the first group of
its list; a question for "Software Engineer" was told the text read does not contain the word
(2026-11-26). `offers` with kind `job` and an employer reads such a board through its own
feed (`hearth.jobs.sources`): Greenhouse, Lever and SmartRecruiters in full, paged. Ashby is
left out: a large Ashby feed passes the reader's cap and cannot be read whole.
"""

import re
from urllib.parse import urlsplit

WARNING = "board_list_not_read"
_BOARDS = frozenset(
    {
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
        "careers.smartrecruiters.com",
        "jobs.smartrecruiters.com",
    }
)
# The call spells the employer as a board token: lower case letters and digits only.
_TOKEN = re.compile(r"^/([a-z0-9]+)/?$")
_STATED = re.compile(
    r"(?<![\d,])(\d{1,3}(?:,\d{3})*)\s+(?:open\s+)?(?:jobs|positions|openings|roles)\b", re.I
)
_OPENING_CHARS = 3000


def board_line(url: str, markdown: str) -> str:
    """One line naming `offers` for a board's front page that lists more than it shows."""
    parts = urlsplit(url)
    token = _TOKEN.match(parts.path)
    if (parts.hostname or "").lower() not in _BOARDS or not token or parts.query:
        return ""
    stated = _STATED.search(markdown[:_OPENING_CHARS])
    if not stated:
        return ""
    total = int(stated[1].replace(",", ""))
    links = re.findall(rf"\]\((https?://[^)\s]*/{token[1]}/[^)\s/][^)\s]*)\)", markdown)
    shown = len(set(links))
    if shown >= total:
        return ""
    employer = token[1]
    return (
        f"This board lists {total:,} jobs and the text read holds {shown:,} of them. `offers` "
        f"with kind `job` and employer `{employer}` reads the whole board (CLI: `hearth offers "
        f'job "<role>" --employer {employer}`).'
    )
