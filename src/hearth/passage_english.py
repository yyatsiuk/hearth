"""Regular written English inflections for the ordinary words of a focused question."""

import re
from functools import lru_cache

_WORD = re.compile(r"[a-z]{3,}")
_PROTECTED = re.compile(r'`[^`]*`|"[^"]*"|(?<!\w)-+[\w-]+|\w+(?:[.+#_-]\w+)+|\w+\+\+')
_CONSONANT_Y = re.compile(r"[^aeiou]y$")
_DOUBLE = re.compile(r"[^aeiou]*[aeiou][bdgklmnprtz]$")
# "rates" could mean "rates" or "rate", while "status" and "series" are already nouns.
_NON_PLURAL_S = ("ss", "us", "is", "ous")


def _paradigm(base: str) -> set[str]:
    """Spell the plural/third person, past tense and present participle of one base."""
    if _CONSONANT_Y.search(base):
        return {base, base[:-1] + "ies", base[:-1] + "ied", base + "ing"}
    plural = base + ("es" if base.endswith(("s", "x", "z", "ch", "sh")) else "s")
    if base.endswith("e") and not base.endswith(("ee", "ye", "oe")):
        return {base, plural, base + "d", base[:-1] + "ing"}
    stem = base + base[-1] if _DOUBLE.fullmatch(base) else base
    return {base, plural, stem + "ed", stem + "ing"}


@lru_cache(maxsize=2048)
def forms(word: str) -> tuple[str, ...]:
    """Only lowercase ASCII words of three or more letters get regular inflections."""
    if not _WORD.fullmatch(word):
        return ()
    candidates = {word}
    if word.endswith("ies") or word.endswith("ied"):
        candidates.add(word[:-3] + "y")
    if word.endswith("s") and not word.endswith(_NON_PLURAL_S):
        candidates.add(word[:-1])
        if word.endswith("es"):
            candidates.add(word[:-2])
    for suffix in ("ed", "ing"):
        if word.endswith(suffix):
            stem = word[: -len(suffix)]
            candidates.update((stem, stem + "e"))
            if len(stem) >= 2 and stem[-1] == stem[-2]:
                candidates.add(stem[:-1])
    result = {word}
    for base in candidates:
        if len(base) >= 3:
            family = _paradigm(base)
            if word in family:
                result.update(family)
    return tuple(sorted(result))


def question_forms(query: str) -> dict[str, str]:
    """Map matching spellings back to a question word for distinct-term accounting."""
    words = re.findall(r"\b[a-z]{3,}\b", _PROTECTED.sub(" ", query))
    # The caller can name LOCKED exactly while also asking about "locking". A literal
    # spelling in the question takes precedence over another term's derived spelling.
    aliases = {w.casefold(): w.casefold() for w in re.findall(r"\b[a-zA-Z]+\b", query)}
    for word in words:
        for spelling in forms(word):
            aliases.setdefault(spelling, word)
    return aliases


def distinct_spellings(printed: tuple[str, ...], query: str) -> tuple[str, ...]:
    """The focused matcher already credits regular inflections to the caller's spelling."""
    variants = question_forms(query)
    return tuple(form for form in printed if form not in variants or form in variants.values())
