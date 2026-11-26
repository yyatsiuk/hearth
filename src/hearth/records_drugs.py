"""The drugs a label, shortage or recall question names, and only those.

docs/DESIGN.md section 10, Publisher records named by the question. On 2026-11-26 the label
helper took the word "and" for a drug ("... MDD and boxed warning; escitalopram ...") and
listed a levonorgestrel label as the primary source. A drug is named here only where the
wording places one: right after or before a label, shortage or recall word ("label for X",
"X label", "boxed warning of X", "shortage list X"), in a list joined to such a drug ("of X
and Y"), or as a word with a nonproprietary-name stem (apixaban, sertraline); a capitalised
word beside such a word is its brand ("Eliquis apixaban", "Zoloft (sertraline)"). A word of
the question's grammar or of medicine in general is never a drug, and a drug the question
names only as something taken with the subject ("warn about ibuprofen") is not a subject.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Endings of nonproprietary (USAN/INN) names, long enough to leave ordinary words alone.
_STEMS = (
    "xaban", "gatran", "sartan", "pril", "olol", "alol", "statin", "dipine", "azole", "oxetine",
    "alopram", "traline", "faxine", "triptyline", "pramine", "zepam", "zolam", "apine", "idone",
    "mab", "tinib", "ciclib", "gliflozin", "gliptin", "glutide", "glinide", "formin", "cillin",
    "mycin", "floxacin", "cycline", "cef", "ovir", "navir", "tegravir", "profen", "fenac",
    "coxib", "parin", "grel", "triptan", "setron", "semide", "thiazide", "olone", "asone",
    "terol", "lukast", "dronate", "platin", "taxel", "rubicin", "afil", "azosin", "oprazole",
    "tidine", "barbital", "caine", "lamide", "prazole", "vastatin", "nidazole", "conazole",
    "oxacin", "amivir", "lumab", "zumab", "ximab", "umab", "relin", "tropin", "parib",
)  # fmt: skip
_SUBJECT = (
    r"(?:FDA\s+|drug\s+|current\s+|official\s+|prescribing\s+)*(?:label(?:ing|s)?"
    r"|prescribing information|package insert|boxed warnings?|black[- ]box warnings?"
    r"|medication guide|shortages?(?:\s+list(?:ing)?)?|recalls?)"
)
_WORD = r"[A-Za-z][A-Za-z-]{3,}"
_PLACED = (
    re.compile(_SUBJECT + r"\s+(?:for|of|on|about)\s+(?:the\s+)?(" + _WORD + r")", re.I),
    re.compile(r"\b(" + _WORD + r")(?:['\u2019]s)?\s+" + _SUBJECT + r"\b", re.I),
    # "FDA label Eliquis apixaban", "shortage list amoxicillin": the name right after.
    re.compile(r"\b(?:FDA|drug)\s+(?:label|shortage\s+list)\s+(" + _WORD + r")", re.I),
    re.compile(r"\b(" + _WORD + r")\s+(?:on|in)\s+the\s+" + _SUBJECT + r"\b", re.I),
)
# A second drug joined to a placed one: "of sertraline and escitalopram", "X vs Y".
_JOINED = r"\s*(?:,|\band\b|\bor\b|\bvs\.?|\bversus\b)\s*(?:the\s+)?(" + _WORD + r")"
# A drug taken with the subject, not the subject: "warn about taking it with ibuprofen".
_BESIDE = re.compile(
    r"\b(?:with|about|alongside|plus|than|including|like|such as|warn(?:s|ed|ing|ings)?"
    r"|nsaids?|ssris?|anticoagulants?|antiplatelets?|statins|opioids)\b",
    re.I,
)
_NOT_DRUGS = frozenset(
    """
    about above across after again against also among another apply asked based because
    before being below between both brand compare current daily does dose doses dosing during
    each from generic have into latest list more most much name named newest official only
    other over same should since some such than that their them then there these they this
    those under until usual very what when where which while will with within would your
    adult adults child children patient patients people women pregnancy elderly infants
    starting recommended maximum initial typical standard label labels labeling warning warnings
    boxed black information prescribing package insert medication medications medicine
    medicines drug drugs tablet tablets capsule capsules oral suspension injection solution
    cream product products shortage shortages recall recalls status reason date dates days
    week weeks month months year years last past report reports reported class classes risk
    risks side effects effect interaction interactions contraindications indications fda
    food administration agency united states blood pressure heart diabetes cancer pain
    nsaid nsaids ssri ssris compare show give find tell please check explain summarize
    baby formula water nurses nursing workers staff supply chips eggs fuel housing there
    """.split()  # noqa: SIM905 - a word list reads best as words
)


@dataclass(frozen=True, slots=True)
class Drug:
    """A drug as the question names it: a nonproprietary name, a brand, or both."""

    name: str
    brand: str = ""

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(n for n in (self.name, self.brand) if n)


def _stem(word: str) -> bool:
    lower = word.casefold()
    return len(lower) >= 6 and lower.isalpha() and lower.endswith(_STEMS)


def _drug_word(word: str) -> bool:
    # An acronym of four letters or fewer is a condition or an agency (MDD, GERD, FDA).
    return word.casefold() not in _NOT_DRUGS and not (word.isupper() and len(word) <= 4)


def _clauses(question: str) -> list[str]:
    return [c for c in re.split(r"[;:.?!]|\s-\s", question) if c.strip()]


def _placed(clause: str) -> list[str]:
    found: list[str] = []
    for pattern in _PLACED:
        for match in pattern.finditer(clause):
            if _drug_word(match[1]):
                found.append(match[1])
                rest = clause[match.end() :]
                while joined := re.match(_JOINED, rest, re.I):
                    if not _drug_word(joined[1]):
                        break
                    found.append(joined[1])
                    rest = rest[joined.end() :]
    return found


def _beside(clause: str, word: str) -> bool:
    before = clause[: clause.find(word)].split()[-3:]
    return any(_BESIDE.fullmatch(w.strip(",()")) for w in before)


def _brand(clause: str, generic: str) -> str:
    """A capitalised word right before or after the generic, or in brackets beside it."""
    pattern = (
        r"\b([A-Z][A-Za-z-]{3,})\s*\(?\s*" + re.escape(generic) + r"\b"
        r"|\b" + re.escape(generic) + r"\s*\(?\s*([A-Z][A-Za-z-]{3,})\b"
    )
    for match in re.finditer(pattern, clause):
        brand = match[1] or match[2]
        if brand.casefold() not in _NOT_DRUGS and not _stem(brand):
            return brand
    return ""


def drugs(question: str) -> tuple[Drug, ...]:
    """The drugs the question names as its subject, in order; nothing when unsure."""
    out: list[Drug] = []
    seen: set[str] = set()
    for clause in _clauses(question):
        placed = _placed(clause)
        stems = [w for w in re.findall(r"[A-Za-z]+", clause) if _stem(w)]
        subjects = placed + [w for w in stems if w in placed or not _beside(clause, w)]
        for word in subjects:
            generic = word if _stem(word) or word.islower() else ""
            brand = "" if generic else word
            if generic:
                brand = _brand(clause, word)
            elif paired := [s for s in stems if _brand(clause, s).casefold() == word.casefold()]:
                generic = paired[0]
            drug = Drug(generic.casefold(), brand)
            key = (drug.name or drug.brand.casefold()).casefold()
            if key not in seen and not (drug.brand and drug.brand.casefold() in seen):
                seen.update({key, drug.brand.casefold()} - {""})
                out.append(drug)
    return tuple(out)
