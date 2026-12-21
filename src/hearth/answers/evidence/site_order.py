"""Order a site-restricted evidence search before assigning the page reads."""

from urllib.parse import urlsplit

from hearth.answers.evidence.bodies import read_priority
from hearth.models import SearchResult
from hearth.search.parsing import site_content_words
from hearth.search.result_copies import collapse


def prefer_detail(
    rows: tuple[SearchResult, ...], question: str, pages: int
) -> tuple[SearchResult, ...]:
    """Keep the leading hit but spend one generic navigation slot on a detail page.

    A travel homepage took the last read ahead of the child fare rule. A match on
    the site's name alone says little. Require several topical words in a later
    snippet, the same host and publisher priority, and no change to copy selection.
    """
    if not 1 < pages < len(rows) or len(collapse(rows)) != len(rows):
        return rows
    terms = site_content_words(question)
    for i, row in enumerate(rows[1:pages], 1):
        host = urlsplit(row.url).hostname
        if not host or not row.snippet:
            continue
        topical = terms - site_content_words(host)
        if len(topical) < 3 or topical & site_content_words(f"{row.title} {row.snippet} {row.url}"):
            continue
        priority = read_priority(row.url, row.title, question)
        for j, detail in enumerate(rows[pages:], pages):
            if (
                urlsplit(detail.url).hostname == host
                and len(topical & site_content_words(detail.snippet)) >= 3
                and read_priority(detail.url, detail.title, question) == priority
            ):
                ordered = list(rows)
                ordered[i], ordered[j] = detail, row
                return tuple(ordered)
    return rows
