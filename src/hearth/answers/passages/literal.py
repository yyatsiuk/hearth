"""Words a question names literally: found where the page has them, or stated absent.

A question of one or two words, a quoted phrase, or a name, code or number inside a longer
question is something the caller expects to see. Ranked passages could not say whether
such a word was on the page: a film title on a 201,848-character listing came back as
"Nothing matched" with a map of headings, and "Submitted on" on an arXiv page the same way
(2026-11-26). The reply now says which of these words the text read does not contain.
"""

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.product_facts import product_facts
from hearth.answers.passages.spelling import (
    GROUPED_AMOUNT_WITH_UNIT,
    NUMBER_GROUPS,
    amount_pattern,
    bounded,
    german_form,
    grouped_digits,
    has_attached_number,
    number_pattern,
    printed_subscript,
    separate_scripts,
    substring_word,
)
from hearth.answers.passages.table_headers import NUMBER_CELL
from hearth.engine.extract.product.text_price import shows_price
from hearth.reply_memo import per_reply
from hearth.text.markdown_cells import cells
from hearth.text.match_text import LINK_TARGET, compatible
from hearth.text.words import WORD_OR_MARK

QUOTED = re.compile(r'"([^"\n]+)"|\u201c([^\u201d\n]+)\u201d')
_TOKEN = re.compile(r"[^\W_]+(?:[-./'\u2019][^\W_]+)*")
_IDENTIFIER = re.compile(
    r"--\w+(?:-\w+)*|\.[A-Za-z]\w*|[A-Za-z]\w*\+\+|[^\W\d_][^\W_]*(?:(?:\.|_+)[^\W_]+)+"
)
_ASKED_TOKEN = re.compile(
    NUMBER_GROUPS + r"|(?:--|\.)?[^\W_]+(?:(?:[-./'\u2019]|_+)[^\W_]+)*(?:\+\+)?"
)
_TOKEN_WITH_UNIT = re.compile(GROUPED_AMOUNT_WITH_UNIT.pattern + r"[^\W_]*|" + _ASKED_TOKEN.pattern)
_VERSION = re.compile(r"v?(\d+(?:\.\d+)+(?:-[a-z\d]+(?:[.-][a-z\d]+)*)?)", re.I)
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "is", "are", "was", "were", "be", "does", "do", "did",
     "how", "what", "which", "when", "where", "who", "why", "at", "on", "in", "and", "or",
     "by", "to", "with", "from", "as", "per", "vs", "versus", "it", "its", "this", "that",
     "there", "can", "could", "should", "would", "will", "my", "your", "me", "i", "s",
     "show", "list", "find", "get", "give", "tell")
)  # fmt: skip
_ESCAPE = re.compile(r"\\([^\w\s]|_)")
_WORDS = re.compile(r"[^\W_]+")
_MAX_SHOWN = 6
_SHORT_WORDS = 2
_LITERAL_BLOCKS = 40
# A PDF may print the whole entry as one heading with a dot leader and a value,
# then start its next entry immediately. Here the heading is itself the passage.
_LEADER_VALUE = re.compile(r"\.{3,}\s*\d")


@dataclass(frozen=True, slots=True)
class _PageText:
    markdown: str
    read: str
    words: str


@dataclass(frozen=True, slots=True)
class Asked:
    """The literal terms of a question and whether they are all it asks."""

    terms: tuple[str, ...]
    whole: bool  # a question of one or two words: nothing else to look for
    compounds: tuple[str, ...] = ()  # printed alternatives, for ranking after a named section

    _page: _PageText | None = field(default=None, init=False, compare=False, repr=False)

    def page_text(self, markdown: str) -> _PageText:
        # Asked belongs to this selection. A later page or a replaced question starts fresh.
        if self._page is not None and self._page.markdown is markdown:
            return self._page
        read = _page_read(markdown)
        page = _PageText(markdown, read, _words(read))
        object.__setattr__(self, "_page", page)
        return page


def text_read(markdown: str) -> str:
    """The page's words as a reader sees them: link labels kept, their addresses dropped."""
    return _ESCAPE.sub(r"\1", LINK_TARGET.sub("]", compatible(markdown)))


@per_reply
def _page_read(markdown: str) -> str:
    """`text_read` of a whole page: the one reading long enough to be worth keeping."""
    return text_read(markdown)


def _content(words: Sequence[str]) -> list[str]:
    return [w for w in words if w.casefold() not in _STOP]


def content_words(query: str) -> list[str]:
    """The words of a question that say what it asks for."""
    return _content(asked_words(query))


def distinctive(word: str) -> bool:
    # A code or number ("N-400", "4732"), a ticker or acronym ("JQVN"), or a name
    # ("Fenquay", "VindleDB"): words a page either prints or does not.
    letters = [c for c in word if c.isalpha()]
    if any(c.isdigit() for c in word):
        return len(word) >= 3
    if len(letters) >= 2 and all(c.isupper() for c in letters):
        return True
    return len(word) >= 3 and word[0].isupper() and any(c.islower() for c in word[1:])


def asked_words(query: str, *, attached: bool = True) -> list[str]:
    if query.isascii():
        return _ASKED_TOKEN.findall(query)
    # Python's word class splits vowel signs off their letters. Find the spans with
    # those signs counted as letters, then take the original spelling for the notice.
    letters = "".join("x" if unicodedata.category(c).startswith("M") else c for c in query)
    pattern = _TOKEN_WITH_UNIT if attached else _ASKED_TOKEN
    return [query[m.start() : m.end()] for m in pattern.finditer(letters)]


def asked_terms(query: str, *, attached: bool = True) -> Asked:
    quoted = tuple(p for m in QUOTED.finditer(query) if (p := (m[1] or m[2]).strip()))
    words = _content(asked_words(QUOTED.sub(" ", query), attached=attached))
    if not quoted and 0 < len(words) <= _SHORT_WORDS:
        return Asked(tuple(dict.fromkeys(words)), True)
    # Case cannot mark a name in Japanese, and ordinary words in a non-English
    # query need the same missing-term check. Keep the caller's original spelling.
    international = any(not c.isascii() and c.isalpha() for c in query)
    keys = [w for w in words if international or distinctive(w) or _technical_pattern(w)]
    return Asked(tuple(dict.fromkeys((*quoted, *keys))), False)


def named_words(query: str) -> frozenset[str]:
    """The question's words written as names, codes or numbers, folded to lower case."""
    tokens = _TOKEN.findall(grouped_digits(QUOTED.sub(" ", query)))
    # A short number after a name is part of it: "Town 7", "Terminal 3".
    found = [
        w
        for i, w in enumerate(tokens)
        if distinctive(w) or (w.isdecimal() and i and distinctive(tokens[i - 1]))
    ]
    return frozenset(part for w in found for part in _WORDS.findall(w.casefold()))


@per_reply
def _words(text: str) -> str:
    # Punctuation is not part of a phrase: "type 'datetime' is" prints "type datetime is".
    # "&" is "and" ("R&B", "R and B"); a number's separators are not words ("1,726").
    plain = grouped_digits(separate_scripts(text.casefold().replace("&", " and ")))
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
        return re.compile(bounded("v?" + re.escape(version[1]), left=r"[\w.]"), re.I)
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
        return re.compile(bounded(re.escape(term), left=r"[\w.]", right=r"\w|\.\w"), re.I)
    return re.compile(bounded(re.escape(term), left=boundary, right=boundary), re.I)


def _found_form(read: str, text: str, term: str, markdown: str = "") -> str | None:
    """Use printed punctuation for code; ordinary words can have short and plural forms."""
    term = compatible(term)
    if literal := _literal_pattern(term):
        source = grouped_digits(separate_scripts(read)) if number_pattern(term) else read
        return term if literal.search(source) else printed_subscript(term, source, markdown)
    words = _words(term).split()
    if not words:
        return None
    if " " + " ".join(words) + " " in text:
        return term
    if len(words) == 1:
        for form in _word_forms(words[0])[1:]:
            if f" {form} " in text:
                return form
        return german_form(term, read)
    return None


def _literal_pattern(term: str) -> re.Pattern[str] | None:
    if substring_word(term):
        return re.compile(amount_pattern(term) or re.escape(term), re.I)
    if any(unicodedata.category(c).startswith("M") for c in term):
        return re.compile(bounded(re.escape(term), left=WORD_OR_MARK, right=WORD_OR_MARK), re.I)
    number = number_pattern(term)
    technical = _technical_pattern(term)
    if technical and number:
        # A dotted group can also name a release family ("v1.699.1").
        return re.compile(technical.pattern + "|" + number, re.I)
    return re.compile(number) if number else technical


def _pattern(term: str) -> re.Pattern[str]:
    term = compatible(term)
    if literal := _literal_pattern(term):
        return literal
    parts = (re.escape(p) for p in _WORDS.findall(term))
    return re.compile(bounded(r"[\W_]+".join(parts), left=r"[^\W_]", right=r"[^\W_]"), re.I)


def terms_pattern(terms: Sequence[str]) -> re.Pattern[str] | None:
    """Any of the terms, as `absent_terms` and `literal_blocks` match them."""
    return re.compile("|".join(_pattern(t).pattern for t in terms), re.I) if terms else None


def terms_matcher(
    terms: Sequence[str], *, group_numbers: bool = False
) -> Callable[[str], bool] | None:
    pattern = terms_pattern(terms)
    if pattern is None:
        return None
    numeric = tuple(t for t in terms if number_pattern(t))
    numbers = pattern if numeric == tuple(terms) else terms_pattern(numeric)
    other = terms_pattern(tuple(t for t in terms if t not in numeric)) if numeric else pattern

    def holds(read: str) -> bool:
        if numbers and has_attached_number(read):
            # Group the complete amount, while keeping the original spelling of mixed literals.
            return bool(
                numbers.search(grouped_digits(separate_scripts(read)))
                or (other and other.search(read))
            )
        return (
            pattern.search(grouped_digits(read) if group_numbers or numeric else read) is not None
        )

    return holds


@per_reply
def absent_terms(markdown: str, asked: Asked) -> tuple[str, ...]:
    if not asked.terms:
        return ()
    page = asked.page_text(markdown)
    # "time" on a page that gives "7:00pm" is answered, not absent.
    stated = {
        kind
        for kind, pattern in _VALUE_ASKS.items()
        if any(pattern.fullmatch(term) for term in asked.terms)
        and _stated_value(kind, markdown, page.read)
    }
    return tuple(
        t
        for t in asked.terms
        if _found_form(page.read, page.words, t, markdown) is None
        and not any(_VALUE_ASKS[kind].fullmatch(t) for kind in stated)
    )


def heading_matches(page: Sequence[Block], query: str, asked: Asked) -> bool:
    """A heading that holds most of the question's named terms, or its ordinary words."""
    terms = (
        asked.terms if len(asked.terms) >= 2 else tuple(dict.fromkeys(_content(asked_words(query))))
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
    "a clock time": re.compile(
        r"\b(?:(?<!lead )times?|doors|kick-?off|starts? at|showtimes?)\b", re.I
    ),
}
_VALUE_SEEN = {
    "a price": re.compile(r"[$€£]\s?\d|\bfree\b|\d\s*(?:dollars?|usd|euros?|eur)\b", re.I),
    "a clock time": re.compile(
        r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\b\d{1,2}:\d{2}\b", re.I
    ),
}


def _priced_product(markdown: str) -> bool:
    facts = product_facts(markdown)
    # A price may be a range, an unfamiliar currency, or an amount without a currency.
    # A denial in the price field and numbers in another offer field are not amounts.
    return facts is not None and any(
        label in {"Price", "Displayed price", "Declared price"}
        and any(c.isdecimal() for c in value.partition(" · **")[0].partition(" (as of ")[0])
        for label, value in facts.fields
    )


def _stated_value(kind: str, markdown: str, read: str) -> bool:
    return bool(_VALUE_SEEN[kind].search(read)) or (
        kind == "a price" and (_priced_product(markdown) or shows_price(read))
    )


def absent_values(markdown: str, query: str) -> tuple[str, ...]:
    """Kinds of value the question asks for that the text read never states.

    A concert listing stated its date without a time or price. For "show time doors
    price", the reply showed "Mobile Tickets" and said nothing of the rest
    (2026-11-26). A table of plain numbers under a title that names prices or money states
    prices without a currency sign (`priced_numbers`).
    """
    # "How much copper wire does it have?" asks for an amount of wire. Only a
    # monetary field or another explicit price question warrants a missing-price notice.
    query = compatible(query)
    price_query = query
    if (field := QUANTITY_FIELD.search(query)) and not re.search(
        r"\b(?:money|cash)\b", field[1], re.I
    ):
        price_query = query[: field.start()] + field[1] + query[field.end() :]
    wanted = [
        kind
        for kind, asks in _VALUE_ASKS.items()
        if asks.search(price_query if kind == "a price" else query)
    ]
    if not wanted:
        return ()
    text = text_read(markdown)
    return tuple(
        kind
        for kind in wanted
        if not _stated_value(kind, markdown, text)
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


@per_reply
def other_forms(markdown: str, asked: Asked) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Forms the page prints for asked words it does not print as asked ("Sun", "Nov")."""
    if not asked.terms:
        return (), ()
    page = asked.page_text(markdown)
    ordinary: list[str] = []
    compounds: list[str] = []
    for term in asked.terms:
        form = _found_form(page.read, page.words, term, markdown)
        if form and form != compatible(term):
            forms = ordinary if form.casefold() in _word_forms(term.casefold()) else compounds
            forms.append(form)
    return tuple(ordinary), tuple(compounds)


def absent_line(
    absent: Sequence[str],
    asked: Asked,
    query: str,
    words: int,
    values: Sequence[str],
    markdown: str,
) -> str:
    """One plain line naming what the text read does not contain."""
    if absent:
        # A longer identifier can contain the typed string without matching the term.
        read = asked.page_text(markdown).read.casefold()
        absent = [term for term in absent if compatible(term).casefold() not in read]
    if not absent and not values:
        return ""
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
    matches = terms_matcher(terms)
    if matches is None:
        return ()

    found = (
        i
        for i, block in enumerate(page)
        if matches(text_read(block.text))
        or (
            not block.text
            and block.path
            and _LEADER_VALUE.search(block.path[-1].title)
            and matches(text_read(block.path[-1].title))
        )
    )
    return tuple(found)[:_LITERAL_BLOCKS]
