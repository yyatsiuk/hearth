"""Words a question names literally: found where the page has them, or stated absent.

A question of one or two words, a quoted phrase, or a name, code or number inside a longer
question is something the caller expects to see. Ranked passages could not say whether
such a word was on the page: "Wicked" on a 201,848-character Fandango listing came back as
"Nothing matched" with a map of headings, and "Submitted on" on an arXiv page the same way
(2026-11-26). The reply now says which of these words the text read does not contain.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from hearth.match_text import compatible
from hearth.passage_blocks import Block
from hearth.passage_table_headers import NUMBER_CELL, cells
from hearth.search.words import formula_spelling, has_unspaced

_QUOTED = re.compile(r'"([^"\n]+)"|\u201c([^\u201d\n]+)\u201d')
_TOKEN = re.compile(r"[^\W_]+(?:[-./'\u2019][^\W_]+)*")
_IDENTIFIER = re.compile(
    r"--\w+(?:-\w+)*|\.[A-Za-z]\w*|[A-Za-z]\w*\+\+|[A-Za-z][^\W_]*(?:(?:\.|_+)[^\W_]+)+"
)
_ASKED_TOKEN = re.compile(r"(?:--|\.)?[^\W_]+(?:(?:[-./'\u2019]|_+)[^\W_]+)*(?:\+\+)?")
_VERSION = re.compile(r"v?(\d+(?:\.\d+)+(?:-[a-z\d]+(?:[.-][a-z\d]+)*)?)", re.I)
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "is", "are", "was", "were", "be", "does", "do", "did",
     "how", "what", "which", "when", "where", "who", "why", "at", "on", "in", "and", "or",
     "by", "to", "with", "from", "as", "per", "vs", "versus", "it", "its", "this", "that",
     "there", "can", "could", "should", "would", "will", "my", "your", "me", "i", "s",
     "show", "list", "find", "get", "give", "tell")
)  # fmt: skip
_LINK_TARGET = re.compile(r"\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")
_ESCAPE = re.compile(r"\\([^\w\s]|_)")
_WORDS = re.compile(r"[^\W_]+")
_SEPARATED = re.compile(r"\d{1,3}(?:,\d{3})+")
_MAX_SHOWN = 6
_SHORT_WORDS = 2
_LITERAL_BLOCKS = 40


@dataclass(frozen=True, slots=True)
class Asked:
    """The literal terms of a question and whether they are all it asks."""

    terms: tuple[str, ...]
    whole: bool  # a question of one or two words: nothing else to look for


def text_read(markdown: str) -> str:
    """The page's words as a reader sees them: link labels kept, their addresses dropped."""
    return compatible(_ESCAPE.sub(r"\1", _LINK_TARGET.sub("]", markdown)))


def _content(words: Sequence[str]) -> list[str]:
    return [w for w in words if w.casefold() not in _STOP]


def distinctive(word: str) -> bool:
    # A code or number ("N-400", "1726"), a ticker or acronym ("MRVL"), or a name
    # ("Seattle", "MongoDB"): words a page either prints or does not.
    letters = [c for c in word if c.isalpha()]
    if any(c.isdigit() for c in word):
        return len(word) >= 3
    if len(letters) >= 2 and all(c.isupper() for c in letters):
        return True
    return len(word) >= 3 and word[0].isupper() and any(c.islower() for c in word[1:])


def _asked_words(query: str) -> list[str]:
    if not has_unspaced(query):
        return _ASKED_TOKEN.findall(query)
    # Python's word class splits vowel signs off their letters. Find the spans with
    # those signs counted as letters, then take the original spelling for the notice.
    letters = "".join(
        "x" if unicodedata.category(c).startswith("M") and has_unspaced(c) else c for c in query
    )
    return [query[m.start() : m.end()] for m in _ASKED_TOKEN.finditer(letters)]


def asked_terms(query: str) -> Asked:
    quoted = tuple(p for m in _QUOTED.finditer(query) if (p := (m[1] or m[2]).strip()))
    words = _content(_asked_words(_QUOTED.sub(" ", query)))
    if not quoted and 0 < len(words) <= _SHORT_WORDS:
        return Asked(tuple(dict.fromkeys(words)), True)
    keys = [w for w in words if distinctive(w) or _technical_pattern(w)]
    return Asked(tuple(dict.fromkeys((*quoted, *keys))), False)


def named_words(query: str) -> frozenset[str]:
    """The question's words written as names, codes or numbers, folded to lower case."""
    tokens = _TOKEN.findall(_QUOTED.sub(" ", query))
    # A short number after a name is part of it: "Town 7", "Terminal 3".
    found = [
        w
        for i, w in enumerate(tokens)
        if distinctive(w) or (w.isdecimal() and i and distinctive(tokens[i - 1]))
    ]
    return frozenset(part for w in found for part in _WORDS.findall(w.casefold()))


def _words(text: str) -> str:
    # Punctuation is not part of a phrase: "type 'datetime' is" prints "type datetime is".
    # "&" is "and" ("R&B", "R and B"); a number's separators are not words ("1,726").
    text = formula_spelling(text)
    plain = _SEPARATED.sub(lambda m: m[0].replace(",", ""), text.casefold().replace("&", " and "))
    return " " + " ".join(_WORDS.findall(plain)) + " "


# The ordinary short and long forms of a word a page may print instead of the asked one.
# A closed list: a statement that a word is absent must be true as a reader takes it
# (dmv.ca.gov writes "Nov.", urgentcarelocations.org "Sun"; 2026-11-26).
_SHORT_FORMS: dict[str, tuple[str, ...]] = {
    "monday": ("mon",),
    "tuesday": ("tue", "tues"),
    "wednesday": ("wed",),
    "thursday": ("thu", "thur", "thurs"),
    "friday": ("fri",),
    "saturday": ("sat",),
    "sunday": ("sun",),
    "january": ("jan",),
    "february": ("feb",),
    "march": ("mar",),
    "april": ("apr",),
    "june": ("jun",),
    "july": ("jul",),
    "august": ("aug",),
    "september": ("sep", "sept"),
    "october": ("oct",),
    "november": ("nov",),
    "december": ("dec",),
}
_LONG_FORMS = {short: long for long, shorts in _SHORT_FORMS.items() for short in shorts}


def _word_forms(word: str) -> tuple[str, ...]:
    forms = [
        word,
        *_SHORT_FORMS.get(word, ()),
        *((_LONG_FORMS[word],) if word in _LONG_FORMS else ()),
    ]
    if word.isalpha() and len(word) > 3:
        forms.append(word[:-1] if word.endswith("s") else word + "s")
    return tuple(dict.fromkeys(forms))


def _technical_pattern(term: str) -> re.Pattern[str] | None:
    if version := _VERSION.fullmatch(term):
        # A release family starts at the first component: 1.20 includes v1.20.3-rc.1.
        return re.compile(r"(?<![\w.])v?" + re.escape(version[1]) + r"(?!\w)", re.I)
    if not _IDENTIFIER.fullmatch(term) or re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]", term):
        return None  # Ordinary initialisms such as U.S. keep their punctuation-free forms.
    # Signs belong to an identifier: "--flag-name" and "C+++" are different names.
    boundary = r"\w"
    if term.startswith("--"):
        boundary = r"[\w-]"
    elif term.endswith("++"):
        boundary = r"[\w+]"
    elif "." in term:
        # Adjacent dotted components name another identifier; sentence-ending dots do not.
        return re.compile(r"(?<![\w.])" + re.escape(term) + r"(?!\w|\.\w)", re.I)
    return re.compile(rf"(?<!{boundary}){re.escape(term)}(?!{boundary})", re.I)


def _found_form(read: str, text: str, term: str) -> str | None:
    """Use printed punctuation for code; ordinary words can have short and plural forms."""
    term = compatible(term)
    if has_unspaced(term):
        # Mixed dates and vowel marks belong to the printed run, too.
        return term if _pattern(term).search(read) else None
    if pattern := _technical_pattern(term):
        return term if pattern.search(read) else None
    words = _words(term).split()
    if not words:
        return None
    if " " + " ".join(words) + " " in text:
        return term
    if len(words) == 1:
        for form in _word_forms(words[0])[1:]:
            if f" {form} " in text:
                return form
    return None


def _pattern(term: str) -> re.Pattern[str]:
    term = compatible(term)
    if has_unspaced(term):
        return re.compile(re.escape(term), re.I)
    if technical := _technical_pattern(term):
        return technical

    # A typed chemical index can be printed below the line, including in a figure caption.
    def word_pattern(word: str) -> str:
        return re.sub(
            r"(?<=[A-Za-z])[0-9]+",
            lambda m: "".join(f"[{d}{'₀₁₂₃₄₅₆₇₈₉'[int(d)]}]" for d in m[0]),
            re.escape(formula_spelling(word)),
        )

    parts = (word_pattern(p) for p in _WORDS.findall(term))
    return re.compile(r"(?<![^\W_])" + r"[\W_]+".join(parts) + r"(?![^\W_])", re.I)


def terms_pattern(terms: Sequence[str]) -> re.Pattern[str] | None:
    """Any of the terms, as `absent_terms` and `literal_blocks` match them."""
    return re.compile("|".join(_pattern(t).pattern for t in terms), re.I) if terms else None


def absent_terms(markdown: str, asked: Asked) -> tuple[str, ...]:
    if not asked.terms:
        return ()
    read = text_read(markdown)
    text = _words(read)
    # "time" on a page that gives "7:00pm" is answered, not absent.
    stated = {kind for kind, seen in _VALUE_SEEN.items() if seen.search(read)}
    return tuple(
        t
        for t in asked.terms
        if _found_form(read, text, t) is None
        and not any(_VALUE_ASKS[kind].fullmatch(t) for kind in stated)
    )


def heading_matches(page: Sequence[Block], query: str, asked: Asked) -> bool:
    """A heading that holds most of the question's named terms, or its ordinary words."""
    terms = (
        asked.terms
        if len(asked.terms) >= 2
        else tuple(dict.fromkeys(_content(_asked_words(query))))
    )
    titles = {h.title for block in page for h in block.path if not h.table and not h.caption}
    for title in titles:
        read = text_read(title)
        text = _words(read)
        if 2 * sum(_found_form(read, text, term) is not None for term in terms) > len(terms):
            return True
    return False


QUANTITY_FIELD = re.compile(
    r"\bhow (?:much|many) ([\w -]+?) (?:is|are|do|does|did|can|will|would)\b", re.I
)
_VALUE_ASKS = {
    "a price": re.compile(r"\b(?:prices?|costs?|fees?|cheapest|how much)\b", re.I),
    "a clock time": re.compile(r"\b(?:times?|doors|kick-?off|starts? at|showtimes?)\b", re.I),
}
_VALUE_SEEN = {
    "a price": re.compile(r"[$€£]\s?\d|\bfree\b|\d\s*(?:dollars?|usd|euros?|eur)\b", re.I),
    "a clock time": re.compile(
        r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b", re.I
    ),
}


def absent_values(markdown: str, query: str) -> tuple[str, ...]:
    """Kinds of value the question asks for that the text read never states.

    msg.com's Jingle Ball page states its date and no time or price; asked for "show time
    doors price", the reply showed "Mobile Tickets" and said nothing of the rest
    (2026-11-26). A table of plain numbers under a title that names prices or money states
    prices without a currency sign (`priced_numbers`).
    """
    text = text_read(markdown)
    # "How much copper wire does it have?" asks for an amount of wire. Only a
    # monetary field or another explicit price question warrants a missing-price notice.
    query = compatible(query)
    price_query = query
    if (field := QUANTITY_FIELD.search(query)) and not re.search(
        r"\b(?:money|cash)\b", field[1], re.I
    ):
        price_query = query[: field.start()] + field[1] + query[field.end() :]
    return tuple(
        kind
        for kind, asks in _VALUE_ASKS.items()
        if asks.search(price_query if kind == "a price" else query)
        and not _VALUE_SEEN[kind].search(text)
        and not (kind == "a price" and priced_numbers(text))
    )


# A title, column or heading line that says its numbers are prices or money.
_PRICE_TITLE = re.compile(
    r"\b(?:prices?|costs?|fees?|fares?|dollars?|cents?|usd|euros?|eur|gbp|yen)\b|[$€£¥]", re.I
)
_DECIMAL = re.compile(r"(?<![\w.,/:-])\d[\d,]*\.\d+(?![\w/:]|\.\d)")
_TABLE_RULE = re.compile(r"\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*")
_YEAR_CELL = re.compile(r"(?:19|20)\d{2}")
_NUMBER_LINES = 3  # consecutive lines holding a plain number: a table, not a stray figure
_TITLE_LINES = 3  # lines above them that can name what the numbers are
_ROW_CHARS = 200


def _plain_number(line: str) -> bool:
    if len(line) > _ROW_CHARS or line.startswith("#"):
        return False
    if line.startswith("|"):
        values = cells(line)[1:]
        return any(NUMBER_CELL.fullmatch(v) and not _YEAR_CELL.fullmatch(v) for v in values)
    return bool(_DECIMAL.search(line))


def priced_numbers(text: str) -> bool:
    """A run of lines holding plain numbers under a title, column or heading naming prices.

    EIA's weekly gasoline table prints "11/23 3.642" under "Weekly U.S. Regular All
    Formulations Retail Gasoline Prices (Dollars per Gallon)"; the reply said the page did
    not contain a price (2026-11-30).
    """
    lines = [
        s for line in text.splitlines() if (s := line.strip()) and not _TABLE_RULE.fullmatch(s)
    ]
    run, heading = 0, ""
    for i, line in enumerate(lines):
        heading = line if line.startswith("#") else heading
        run = run + 1 if _plain_number(line) else 0
        start = i - run + 1
        titles = (*lines[max(0, start - _TITLE_LINES) : start], heading)
        if run == _NUMBER_LINES and any(_PRICE_TITLE.search(s) for s in titles):
            return True
    return False


def other_forms(markdown: str, asked: Asked) -> tuple[str, ...]:
    """Forms the page prints for asked words it does not print as asked ("Sun", "Nov")."""
    read = text_read(markdown)
    text = _words(read)
    found = (_found_form(read, text, t) for t in asked.terms)
    return tuple(f for t, f in zip(asked.terms, found, strict=True) if f and f != compatible(t))


def absent_line(
    absent: Sequence[str], asked: Asked, query: str, words: int, values: Sequence[str] = ()
) -> str:
    """One plain line naming what the text read does not contain."""
    # A short question none of whose words is there is named as it was asked.
    named = [query.strip()] if asked.whole and set(absent) == set(asked.terms) else absent
    shown = ", ".join(f'"{t}"' for t in named[:_MAX_SHOWN])
    more = f" and {len(named) - _MAX_SHOWN} more" if len(named) > _MAX_SHOWN else ""
    parts = [f"{shown}{more}"] if named else []
    if values:
        parts.append(" or ".join(values))
    return f"the text read ({words:,} words) does not contain {' and '.join(parts)}."


def literal_blocks(page: Sequence[Block], terms: Sequence[str]) -> tuple[int, ...]:
    """Blocks whose text holds a literal term, captions and link labels included.

    A term only in headings is left to the page map, which lists them; a heading is not
    a reason to show the furniture below it.
    """
    pattern = terms_pattern(terms)
    if pattern is None:
        return ()
    found = (i for i, block in enumerate(page) if pattern.search(text_read(block.text)))
    return tuple(found)[:_LITERAL_BLOCKS]
