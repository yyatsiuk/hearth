"""A charge stated for the asked population without a sum (docs/DESIGN.md section 10).

"What is the Luna ferry boarding fee for students?" kept the sentence "The standard boarding
fee is $20 per passenger" and dropped "The boarding fee for students is waived with a school
ID", because only a currency sum counted as an amount: the student condition vanished from 60
of 60 combinations of five wordings, two layouts, two orders and three budgets (audit
2026-12-20). A reply that shows the general price and hides the exemption answers another
question.

A clause states the asked charge without a sum when one clause holds all of:
- the requested population (the words after "for": "students"), not left out by the clause
  ("non-students", "other than students", "students excluded"),
- a "for ..." phrase that holds that population, when the clause names a beneficiary at all,
- the requested obligation (the word before the fee noun: "boarding"; when the question has
  none, any word for a charge), and every charge word in the clause belongs to it ("boarding
  fee", not "bag fee"),
- a word that sets the charge to nothing ("waived", "free", "zero", "no fee"), not negated, and
  not an adjective for a thing ("free Wi-Fi", "free coffee"; "free boarding" is the charge), and
- no other unit than the one the question names ("per trip").
Parking that is free, free shipping, a perk the fee includes, another population's waiver and
"not waived" fail one each. A question that names no population has nothing to preserve and
admits no clause.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise

from hearth.text.words import STOP

_CODES = "USD|EUR|GBP|CAD|AUD|NZD|CHF|JPY|CNY|INR|KRW|BRL|MXN|SEK|NOK|DKK|PLN|SGD|HKD|ZAR|AED"
# Sums written with a symbol or a code beyond $, €, £ and ¥: "₹150", "USD 15", "15 CAD", "Rs. 150".
_OTHER_SUM = re.compile(
    rf"[₹₩₽₺₪₫₱฿₦₴]\s*\d|\b(?:{_CODES}|Rs\.?)\s*\d|(?<![\w.,])\d[\d,]*(?:\.\d+)?\s*(?:{_CODES})\b"
)
_FEE_NOUN = re.compile(r"\b(?:fees?|prices?|pricing|costs?)\b", re.I)
# Where a population phrase ends: the place, the time or the proof that follows it.
_PLACES = "on|in|at|during|from|with|per|when|if|to|aboard|using|via"
_END_OF_POPULATION = re.compile(rf"\b(?:{_PLACES}|and|or)\b|[?.,;:]", re.I)
# A beneficiary in a clause keeps "staff and students" whole: "and" does not end it.
_END_OF_BENEFICIARY = re.compile(rf"\b(?:{_PLACES})\b|[?.,;:]", re.I)
_WHO = re.compile(r"\b(?:for|of|by|among)\s+(?P<who>[^?.;]+)", re.I)
_FOR = re.compile(r"\bfor\s+(?P<who>[^?.;,]+)", re.I)
_UNIT = re.compile(r"\b(?:per|each|every)\s+(?:an?\s+|the\s+)?(?P<unit>[a-z]+)\b", re.I)
_TOKEN = re.compile(r"[a-z0-9]+")
_WORD = re.compile(r"[a-z0-9]+", re.I)
# Words that qualify nothing about a charge when they stand before the fee noun.
_FILLER = STOP | {
    *("does", "do", "did", "much", "total", "base", "basic", "standard", "regular", "general"),
    *("current", "latest", "actual", "full", "exact", "your", "my", "our", "their", "its"),
    *("any", "all", "one", "this", "these", "those"),
}
# A word for a charge, for a question that names no obligation ("the fee for students").
_CHARGE = frozenset({"fee", "fare", "price", "pricing", "cost", "charge", "admission", "ticket"})
_IRREGULAR = {"children": "child", "people": "person", "men": "man", "women": "woman"}
# A predicate, not a noun: "is waived" sets the charge, "a fee waiver may apply to some" does not.
_NO_SUM = re.compile(
    r"\b(?:waiv(?:e|es|ed|ing)|free|zero|gratis|complimentary|exempt(?:ed)?|nothing"
    r"|no (?:fees?|charges?|costs?)|without (?:a )?(?:fee|charge))\b",
    re.I,
)
# "no" negates only the word it stands directly before ("no waiver"), not "no school ID needed".
_NEGATION = re.compile(r"\b(?:not|never|cannot)\b|n't\b|\bno\s*$", re.I)
# A clause ends at a sentence, a row or a contrast; "but" starts the other population's clause.
_CLAUSE = re.compile(
    r"[;.!?\n]+|,?\s*\b(?:but|whereas|although|though|except|however|while)\b", re.I
)
# Adjectives that set a charge to nothing when nothing follows ("is free", "free with a school
# ID") and name a perk when a noun does ("free coffee"); "free boarding" names the charge.
_ADJECTIVE = re.compile(r"free|gratis|complimentary|zero", re.I)
_NEXT_WORD = re.compile(r"[ \t]+([a-z0-9]+)", re.I)
# What may follow a predicative "free": the preposition or conjunction that opens the next phrase.
_OPENS_A_PHRASE = STOP | {
    *("per", "if", "during", "after", "before", "unless", "once", "until", "upon", "within"),
    *("while", "than", "under", "over", "through", "every", "each", "but"),
}
# Words that lead into a fee noun without naming another obligation ("no fee", "zero fee").
_LEADS_IN = frozenset({"no", "nothing", "zero", "free", "waived", "exempt"})
# A mention of the population the sentence leaves out: "non-students", "not for students",
# "other than staff and students", "excluding students", "students excluded".
_LEFT_ADJACENT = re.compile(
    r"\b(?:non[-\s]*|not(?:\s+for|\s+including)?\s+(?:the\s+|all\s+)?)$", re.I
)
_LEFT_NEAR = re.compile(
    r"\b(?:other than|exclud(?:e|es|ing)|apart from|aside from|besides|barring)\s+"
    r"(?:\w+[\s,]+){0,2}$",
    re.I,
)
_LEFT_OUT_AFTER = re.compile(
    r"^[\s,(-]*(?:(?:is|are|were)\s+)?(?:excluded|excepted|ineligible"
    r"|not\s+(?:eligible|included|covered))\b",
    re.I,
)


def other_currency(text: str) -> bool:
    """Whether `text` writes a sum in a currency `values` has no symbol for ("USD 15")."""
    return _OTHER_SUM.search(text) is not None


def _stem(word: str) -> str:
    word = _IRREGULAR.get(word, word)
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return word[:5]


_CHARGE_STEMS = frozenset(map(_stem, _CHARGE))


def _stems(text: str) -> frozenset[str]:
    return frozenset(_stem(t) for t in _TOKEN.findall(text.lower()))


@dataclass(frozen=True, slots=True)
class Asked:
    """What a question's fee is asked for: who pays, what for and per what."""

    population: frozenset[str]
    obligation: str  # the stem of the word before the fee noun; "" when there is none
    unit: str = ""


@lru_cache(maxsize=64)
def asked(question: str) -> Asked | None:
    """The requested population, obligation and unit; None when no population is asked for."""
    noun = _FEE_NOUN.search(question)
    if noun is None:
        return None
    who = _WHO.search(question, noun.end())
    if who is None:
        return None
    phrase = _END_OF_POPULATION.split(who["who"], maxsplit=1)[0]
    population = frozenset(_stem(t) for t in _TOKEN.findall(phrase.lower()) if t not in _FILLER)
    if not population:
        return None
    before = _TOKEN.findall(question[: noun.start()].lower())
    modifier = before[-1] if before and before[-1] not in _FILLER else ""
    unit = _UNIT.search(question)
    return Asked(
        population, _stem(modifier) if modifier else "", _stem(unit["unit"]) if unit else ""
    )


def _without_left_out(clause: str, wanted: Asked) -> str:
    """`clause` with each mention of the asked population that the sentence leaves out blanked."""

    def blank(word: re.Match[str]) -> str:
        before, after = clause[: word.start()], clause[word.end() :]
        left_out = _stem(word[0].lower()) in wanted.population and bool(
            _LEFT_ADJACENT.search(before)
            or _LEFT_NEAR.search(before)
            or _LEFT_OUT_AFTER.match(after)
        )
        return " " * len(word[0]) if left_out else word[0]

    return _WORD.sub(blank, clause)


def _in_scope(clause: str, wanted: Asked) -> bool:
    stems = _stems(clause)
    if not wanted.population <= stems:
        return False
    if wanted.obligation:
        if wanted.obligation not in stems:
            return False
    elif not stems & _CHARGE_STEMS:
        return False
    units = {_stem(m["unit"]) for m in _UNIT.finditer(clause)}
    return not (wanted.unit and units and wanted.unit not in units)


def _names_the_population(clause: str, wanted: Asked) -> bool:
    """A "for ..." phrase says who the charge is for; if the clause has one, it must be theirs.

    "Admission to the Luna museum is free for children under 12" is the children's waiver, even
    though the asked "population" (the museum) is in the clause. A clause with no "for" phrase
    ("Students pay no fee to board") is left to the population check.
    """
    phrases = [_END_OF_BENEFICIARY.split(m["who"], maxsplit=1)[0] for m in _FOR.finditer(clause)]
    return not phrases or any(wanted.population <= _stems(p) for p in phrases)


def _charges_are_the_asked_ones(clause: str, wanted: Asked) -> bool:
    """Every charge word in the clause is the asked obligation's: "boarding fee", not "bag fee".

    A charge word with no word before it, or one that is itself the obligation ("admission"),
    has nothing to disagree with.
    """
    if not wanted.obligation:
        return True
    ours = {wanted.obligation, *wanted.population}
    words = _TOKEN.findall(clause.lower())
    return all(
        _stem(word) not in _CHARGE_STEMS
        or _stem(word) == wanted.obligation
        or before in _FILLER
        or before in _LEADS_IN
        or _stem(before) in ours
        for before, word in pairwise(words)
    )


def _sets_the_charge(clause: str, hit: re.Match[str], wanted: Asked) -> bool:
    """Whether the no-sum word `hit` ends the charge, not a thing named after it."""
    if not _ADJECTIVE.fullmatch(hit[0]):
        return True
    following = _NEXT_WORD.match(clause, hit.end())
    if following is None:  # the clause, a cell or a punctuation mark ends it
        return True
    word = following[1].lower()
    return word in _OPENS_A_PHRASE or _stem(word) in _CHARGE_STEMS | {wanted.obligation}


def _sets_nothing(clause: str, wanted: Asked) -> bool:
    return any(
        not _NEGATION.search(clause[: m.start()]) and _sets_the_charge(clause, m, wanted)
        for m in _NO_SUM.finditer(clause)
    )


def _states(clause: str, wanted: Asked) -> bool:
    kept = _without_left_out(clause, wanted)
    return (
        _in_scope(kept, wanted)
        and _names_the_population(kept, wanted)
        and _charges_are_the_asked_ones(kept, wanted)
        and _sets_nothing(kept, wanted)
    )


def states_charge(question: str, text: str) -> bool:
    """Whether a clause of `text` sets the charge the question asks about to nothing."""
    wanted = asked(question)
    if wanted is None:
        return False
    return any(_states(clause, wanted) for clause in _CLAUSE.split(text) if clause.strip())
