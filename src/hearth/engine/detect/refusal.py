"""A page that only refuses, sent as if it were the page asked for (HTTP 200).

A title or a heading that names the refusal is not enough: a manual page about "403 Forbidden"
and a forum question titled "Access denied" carry it too. The page must also say nothing else:
each of its sentences speaks to this visitor about the refusal, says whom to tell, or is a
reference number.
"""

import re

from hearth.engine.content import content_units

# The refusal as a whole title or heading.
DENIED = re.compile(
    r"(?:error\s*)?(?:http\s*)?(?:403\W*)?(?:(?:access\s+(?:to\s+this\s+(?:page|site|website)\s+)?"
    r"(?:is\s+|has\s+been\s+)?(?:denied|blocked|restricted)|forbidden"
    r"|request\s+(?:blocked|denied|rejected)"
    r"|(?:sorry,?\s+)?you\s+have\s+been\s+blocked)\W*)+",
    re.I,
)
# A sentence that speaks about this visitor's request has both of these. A question, the
# visitor's own "I" and the words of an explanation are somebody writing about refusals.
_VISITOR = re.compile(
    r"\b(?:you|your|this\s+(?:page|site|website|server|resource|url|address|request))\b", re.I
)
_REFUSED = re.compile(
    r"\b(?:access|denied|blocked|forbidden|refused|rejected|restricted|permission"
    r"|not\s+(?:allowed|authori[sz]ed|permitted))\b",
    re.I,
)
_ABOUT_REFUSALS = re.compile(
    r"\?|\bI\b|\b(?:[Mm]y|[Mm]eans?|[Ii]ndicates?|[Oo]ccurs?|[Hh]appens?|[Uu]sually"
    r"|[Tt]ypically|[Ss]tatus\s+code|[Ww]hen)\b"
)
# What else a refusal page holds: whom to tell, a way out, a reference, a server's name.
_BESIDE = re.compile(
    r"(?:please\s+)?(?:contact|e-?mail|reach\s+out\s+to)\b.*"
    r"\b(?:administrator|admin|support|webmaster|owner|help\s?desk|us|team)\b.*"
    r"|if\s+you\s+(?:believe|think|feel)\b.*\b(?:error|mistake|wrong)\b.*"
    r"|(?:(?:go|return)\s+)?(?:back\s+)?(?:to\s+)?(?:the\s+)?"
    r"(?:home(?:\s?page)?|previous\s+page|back)\.?"
    r"|(?:server\s+)?error\.?"
    r"|(?:your\s+)?(?:reference|ref|request|incident|support|event|error|ray|trace|correlation"
    r"|client|ip|http)(?:[\s-]+(?:id|code|number|no|address|reference))*"
    r"\s*(?:[#:]|is\b|no\.)?\s*[\w.:/#-]*\d[\w.:/#-]*"
    r"|\S*[\d/#]\S*|nginx|apache|openresty|cloudflare|varnish|\W+",
    re.I,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# The size `held_back` and `thin_content` name: a longer page says something else too.
_ALMOST_EMPTY = 50


def only_refuses(title: str, names: list[str], text: str) -> str | None:
    """The refusal a page names when it holds nothing else, or None.

    `names` are the parts of the title, so a site's name beside the refusal is not content.
    """
    if content_units(text) >= _ALMOST_EMPTY:
        return None
    lines = [bare for line in text.splitlines() if (bare := line.strip().lstrip("#").strip())]
    if not lines:
        return None
    named = next(
        (n.strip() for n in (title, *names, lines[0]) if DENIED.fullmatch(n.strip())), None
    )
    if named is None:
        return None
    titles = {name.strip().casefold() for name in (title, *names)}
    sentences = (
        s for line in lines if line.casefold() not in titles for s in _SENTENCE_END.split(line)
    )
    return named if all(_of_a_refusal(sentence) for sentence in sentences) else None


def _of_a_refusal(sentence: str) -> bool:
    if DENIED.fullmatch(sentence) or _BESIDE.fullmatch(sentence):
        return True
    return (
        _VISITOR.search(sentence) is not None
        and _REFUSED.search(sentence) is not None
        and _ABOUT_REFUSALS.search(sentence) is None
    )
