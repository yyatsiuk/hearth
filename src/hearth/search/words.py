"""The words of a query, a title, a snippet or an address, in any script. Pure functions.

`tokens` reads every script. A word is letters, digits and their marks, joined by the marks
the first, ASCII-only pattern kept inside a word ("c++", "node.js", "asyncio_run"). Scripts
written without spaces between words (Han, Kana, Thai, Lao, Khmer, Myanmar) give overlapping
character pairs, as CJK analyzers in search engines do, since a word boundary cannot be
found without a dictionary. Latin, Greek and Cyrillic letters lose their accents, so a title
written without them still matches ("Crème" is "creme", "ΜΟΥΣΑΚΆΣ" is "μουσακασ").

On text that is all ASCII, `tokens` returns exactly what the ASCII pattern returned
(`ascii_tokens`): an English query sees no change.
"""

import re
import unicodedata

STOP = frozenset(
    ("a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it",
     "of", "on", "or", "that", "the", "to", "vs", "what", "when", "why", "with", "using", "use")
)  # fmt: skip
_ASCII = re.compile(r"[a-z0-9][a-z0-9.+#_-]*")
# Han (with its extensions and compatibility block), Hiragana, Katakana, Thai, Lao, Myanmar
# and Khmer: scripts that do not put spaces between words.
_UNSPACED = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf"
    "\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f"
)
# Python's \w leaves out the vowel signs of Hebrew, Arabic and the Indic scripts; without
# them a Hindi word falls apart into single letters.
_MARKS = "\u0591-\u05c7\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0900-\u0963\u0966-\u0dff"
_WORD = re.compile(rf"([{_UNSPACED}]+)|([^\W_{_UNSPACED}](?:[^\W{_UNSPACED}]|[{_MARKS}.+#-])*)")
_UNSPACED_TOKEN = re.compile(rf"[{_UNSPACED}]+")
# A character class for word boundaries in other scripts: a word character or such a mark.
WORD_OR_MARK = rf"[\w{_MARKS}]"
_SCRIPT_WORD = re.compile(rf"([{_UNSPACED}]+)|([^\W_{_UNSPACED}](?:[^\W_{_UNSPACED}]|[{_MARKS}])*)")
_PLAIN_WORD = re.compile(r"[^\W_]+")
# Letters with no decomposition that pages and addresses still write without the mark.
_BARE = {"ł": "l", "đ": "d", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe", "\u0131": "i", "þ": "th",
         "ð": "d", "ħ": "h"}  # fmt: skip


def _fold_table() -> dict[int, str | None]:
    """Accented Latin, Greek and Cyrillic letters to their base letter; stray accents dropped."""
    table: dict[int, str | None] = dict.fromkeys(range(0x300, 0x370))
    for point in range(0xC0, 0x530):
        parts = unicodedata.normalize("NFD", chr(point))
        if len(parts) > 1 and all(unicodedata.combining(c) for c in parts[1:]):
            table[point] = parts[0]
    table.update({ord(letter): base for letter, base in _BARE.items()})
    return table


_FOLD = _fold_table()


_SUBSCRIPT_DIGITS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_FORMULA_INDEX = re.compile(r"(?<=[A-Za-z])[₀-₉]+")


def formula_spelling(text: str) -> str:
    """Match a typed formula like H2O to H₂O while keeping 10⁷ distinct from 107."""
    if text.isascii():
        return text
    return _FORMULA_INDEX.sub(lambda m: m[0].translate(_SUBSCRIPT_DIGITS), text)


def fold(text: str) -> str:
    """Case, compatibility forms and the accents of Latin, Greek and Cyrillic removed."""
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFKC", text).casefold().translate(_FOLD)


def ascii_tokens(text: str) -> list[str]:
    """The ASCII pattern the learned ranker was trained with; other scripts give nothing."""
    # "c++", "node.js" and "asyncio_run" are one word each; a full stop or dash that ends
    # a word is punctuation ("budget." must match "budget").
    words = (t.rstrip(".-_") for t in _ASCII.findall(text.lower()))
    return [t for t in words if t not in STOP and len(t) > 1]


def tokens(text: str) -> list[str]:
    if text.isascii():
        return ascii_tokens(text)
    words: list[str] = []
    for run, word in _WORD.findall(fold(text)):
        if run:
            # One character alone is a word in these scripts ("法", law).
            words.extend([run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)])
        elif (word := word.rstrip(".-_")) not in STOP and len(word) > 1:
            words.append(word)
    return words


def script_words(text: str, *, pairs: bool = False) -> list[str]:
    """Runs of letters and digits with their marks, as `[^\\W_]+` finds them in ASCII.

    `[^\\W_]+` cuts a Hindi word at each vowel sign and keeps a whole Chinese sentence as one
    word. Here a word keeps its marks, and a run of a script without spaces is one word, or
    with `pairs` its overlapping character pairs. Text without such scripts or marks gives
    exactly what `[^\\W_]+` gives.
    """
    if text.isascii():
        return _PLAIN_WORD.findall(text)
    found: list[str] = []
    for run, word in _SCRIPT_WORD.findall(text):
        if run and pairs and len(run) > 1:
            found.extend(run[i : i + 2] for i in range(len(run) - 1))
        else:
            found.append(run or word)
    return found


def unspaced(token: str) -> bool:
    """A character pair (or single character) of a script without spaces between words."""
    return _UNSPACED_TOKEN.fullmatch(token) is not None


def has_unspaced(text: str) -> bool:
    """Whether text includes a character from one of the unspaced script ranges."""
    return _UNSPACED_TOKEN.search(text) is not None


def ascii_words(text: str) -> bool:
    """Every letter and digit is ASCII: the ASCII pattern reads each word of it whole."""
    return all(c.isascii() for c in text if c.isalnum())
