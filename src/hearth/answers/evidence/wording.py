"""Separate a requested citation or answer format from the subject sent to the engines."""

import re
from dataclasses import dataclass

from hearth.answers.evidence.bodies import likely_own_body
from hearth.engine.content import has_cjk
from hearth.models import SearchResult
from hearth.search.result_copies import page_key
from hearth.text.match_text import compatible

# Only match at a clause boundary, skipping quoted examples and meaningful parentheticals.
_FIELDS = r"(?:source|citation|reference|wording|link)s?"
_DIRECTIVE = (
    r"(?:please\s+)?(?:cit(?:a|e|ez)\b|"
    r"(?:give|provide|supply|include|use)\s+(?:(?:the|a|an|its|their|separate|official|"
    r"primary|original|Japanese|English)\s+|(?!and\b)[\w.-]+\s+){0,5}" + _FIELDS + r"\b|"
    r"(?:answer|reply|respond)\s+in\b|(?:responda|responde)\s+en\b|"
    r"répond(?:ez|s)\s+en\b)"
)
_CLAUSE = re.compile(
    r'(?P<quote>`[^`]*`|"[^"]*"|“[^”]*”)|'
    r"\((?P<paren>[^()\n]*)\)|"
    r"(?P<boundary>(?:[?!。\uff1f\uff01;]|\.(?=\s)|,|\n|,?\s+(?:and|y|et)\s+)\s*)(?P<tail>"
    + _DIRECTIVE
    + r"(?:[^.?!。\uff1f\uff01;\n]|\.(?=\w))*\.?)",
    re.I,
)
_DELIVERY = re.compile(_DIRECTIVE, re.I)
_LEADING = re.compile(
    r"^(?P<source>from (?:the )?(?:official |primary )?(?:sources?|announcements?|"
    r"documentation|websites?)(?: (?:on|from|at) [^,;]+)?)[,;]\s*",
    re.I,
)
# Preserve a second factual request even when it follows a delivery directive.
_NEXT = re.compile(
    r"[, ]+\b(?:and|then|et|y|luego|puis)\s+(?!(?:its|the) (?:source|citation|reference|link)\b)"
    r"(?=(?:how|when|where|who|what|which|why|list|"
    r"find|identify|explain|compare|describe|include|give|state|show|name|"
    r"cu[aá]ndo|cu[aá]l|qu[eé]|combien|quand|quel(?:le)?|the|its)\b)",
    re.I,
)
_DELIVERY_WORDS = frozenset({
    "a", "an", "and", "announcement", "announcements", "at", "cita", "citation",
    "citations", "cite", "citez", "de", "del", "des", "documentation", "du", "each", "el",
    "english", "et", "event", "for", "from", "fuente", "fuentes", "give", "include", "its",
    "japanese", "la", "le", "les", "link", "links", "of", "official", "officiel",
    "officielle", "oficial", "oficiales", "on", "original", "please", "primary", "provide",
    "reference", "references", "separate", "source", "sources", "supply", "the", "their",
    "un", "una", "une", "use", "website", "websites", "wording", "y",
})  # fmt: skip


def _publisher(clause: str) -> str:
    if re.match(r"(?:please\s+)?(?:answer|reply|respond|responda|responde|répond)", clause, re.I):
        return ""
    return " ".join(
        w for w in re.findall(r"[\w-]+(?:\.[\w-]+)*", clause) if w.casefold() not in _DELIVERY_WORDS
    )


@dataclass(frozen=True)
class Wording:
    query: str
    preference: str = ""

    def prefers(self, result: SearchResult) -> bool:
        if likely_own_body(result.url, result.title, self.preference):
            return True
        # EU institutions use europa.eu subdomains. An arbitrary .eu site is not an EU body.
        if re.search(
            r"\b(?:EU|UE|European Union|Uni[oó]n Europea|Union européenne)\b", self.preference, re.I
        ):
            domain = page_key(result.url)[0]
            return domain == "europa.eu" or domain.endswith(".europa.eu")
        return False


def wording(question: str) -> Wording:
    instructions: list[str] = []
    query = question
    if lead := _LEADING.match(query):
        query = query[lead.end() :]
        instructions.append(_publisher(lead["source"]))

    def strip(m: re.Match[str]) -> str:
        clause = m["paren"] or m["tail"]
        if not clause or not _DELIVERY.match(clause):
            return m[0]
        # A bare mention of a source can itself be factual ("source code", "source of X").
        if re.search(r"\bsource (?:code|of)\b|(?:^|\s)[a-z]+:\S", clause, re.I):
            return m[0]
        rest = _NEXT.search(clause)
        # "and its source" is still delivery. An ambiguous coordination is left in the query.
        if rest:
            instructions.append(_publisher(clause[: rest.start()]))
            return (m["boundary"] or " ") + clause[rest.end() :]
        if re.search(r"\b(?:and|then|et|y)\s+[a-z]", clause, re.I) and not re.search(
            r"\band (?:its|the) (?:source|citation|reference|link)\b", clause, re.I
        ):
            return m[0]
        instructions.append(_publisher(clause))
        if m["paren"] or re.fullmatch(r",?\s+(?:and|y|et)\s+", m["boundary"], re.I):
            return ""
        return m["boundary"].rstrip(" ,;\n")

    clean = _CLAUSE.sub(strip, query).strip()
    if not clean or not instructions:
        return Wording(question)
    clean = re.sub(r"[ \t]+([,;])", r"\1", re.sub(r"[ \t]{2,}", " ", clean))
    return Wording(clean, " ".join(filter(None, instructions)))


_NOTICE_QUOTES = str.maketrans(dict.fromkeys("「」『』“”", '"'))
_BRACKET_REQUEST = re.compile(r"\[(" + _DIRECTIVE + r"[^\]\n]*)\]", re.I)
# Drop the question ending, retaining any field/unit before it and the sentence marker.
_QUESTION_END = re.compile(
    r"(?:(?:是)?(?:多少|什么|什麼)|(?:は?(?:どこ|いつ|いくら))?ですか|(?:いくつ)?ありますか|ますか|"
    r"\s+(?:(?:얼마|언제|어디|무엇|누구)(?:인가요|입니까)|어떻게 하나요|어디에 있나요))\??$"
)


def script_notice_subject(question: str) -> str:
    """The subject a displayed passage can name, before applying the focused-read matcher."""
    if not has_cjk(question):
        return ""
    plain = compatible(question).translate(_NOTICE_QUOTES)
    subject = wording(_BRACKET_REQUEST.sub(r"(\1)", plain)).query
    if not has_cjk(subject):
        return ""
    # In 気象庁の「猛暑日」 the agency attributes the quoted term, which stays literal.
    subject = re.sub(r'^\w+(?:庁|省|局)の(?=")', "", subject)
    return _QUESTION_END.sub("?", subject)
