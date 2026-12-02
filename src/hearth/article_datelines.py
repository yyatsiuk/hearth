"""Limit date attribution to the article when a reading also includes other stories."""

import re

_RELATED = (
    r"(?:(?:related|recommended|latest|more|suggested) (?:articles|stories|posts|reading|news)"
    r"|read (?:also|next)|see also)"
)
_ABOUT = r"about this (?:page|article)"
_LINK = r"(?:[-*] )?\[[^\]\n]+\]\([^\n]+\)"
_BOUNDARY = re.compile(
    rf"^(?:(?P<marks>#{{1,6}})[ \t]+(?P<heading>[^\n]+)|(?P<link>{_LINK})"
    rf"|(?P<plain>{_RELATED}|{_ABOUT}))[ \t]*$",
    re.I | re.M,
)


def article_date_text(markdown: str) -> str:
    """A related section or a linked story's card can supply its own Published line.

    Leave it out through the next peer heading. An explicit 'About this page' footer
    belongs to the current article and can supply its dateline after the cards.
    """
    kept: list[str] = []
    start = hidden = 0
    for boundary in _BOUNDARY.finditer(markdown):
        title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
        level = len(boundary["marks"] or "") or 7
        footer = re.fullmatch(_ABOUT, title, re.I)
        if hidden and level > hidden and not footer:
            continue
        if boundary["link"] or re.fullmatch(_LINK, title) or re.fullmatch(_RELATED, title, re.I):
            if not hidden:
                kept.append(markdown[start : boundary.start()])
            hidden = level
        elif hidden:
            start = boundary.start()
            hidden = 0
    if not kept:
        return markdown
    if not hidden:
        kept.append(markdown[start:])
    return "\n".join(kept)
