"""A job board's front page whose list is not in the text read names the call that reads it.

An employer's job-boards.greenhouse.io page says "N jobs" and draws only the first group of
its list; a question for "Software Engineer" was told the text read does not contain the word
(2026-11-26). `offers` with kind `job` and an employer reads such a board through its own
feed (`hearth.jobs.sources`): Greenhouse, Lever and SmartRecruiters in full, paged. Ashby is
left out: a large Ashby feed passes the reader's cap and cannot be read whole.
"""

import re
from urllib.parse import urlsplit

from hearth.models import Document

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
    """One line for a board's front page that lists more than it shows; the daemon adds the
    call that reads it all for each caller (`with_pointer`), so the cached reading holds none."""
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
    return f"This board lists {total:,} jobs and the text read holds {shown:,} of them."


_COUNTED = re.compile(r"This board lists \d[\d,]* jobs and the text read holds \d[\d,]* of them\.")


def with_pointer(document: Document, *, tool: bool) -> Document:
    """The board line naming the call that reads the whole board: the `offers` tool for a
    session that lists it (tool), the `hearth offers job` command otherwise."""
    counted = _COUNTED.match(document.markdown)
    token = _TOKEN.match(urlsplit(document.final_url).path)
    if not counted or not token or document.markdown[counted.end() :][:1] not in {"", "\n"}:
        return document
    employer = token[1]
    command = f'`hearth offers job "<role>" --employer {employer}`'
    pointer = (
        f"`offers` with kind `job` and employer `{employer}` reads the whole board "
        f"(CLI: {command})."
        if tool
        else f"{command} reads the whole board."
    )
    markdown = f"{counted[0]} {pointer}{document.markdown[counted.end() :]}"
    stats = document.stats.model_copy(update={"chars": len(markdown)})
    return document.model_copy(update={"markdown": markdown, "stats": stats})
