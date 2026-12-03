"""Typed terms from one explicitly scoped US manufacturer promotion."""

import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from hearth.offers.cars.contracts import Claim, Ref
from hearth.offers.cars.guides._evidence import claim

type OfferKind = Literal["finance", "lease", "cash"]
_NUMBER = r"(\d{1,8}(?:,\d{3})*(?:\.\d{1,2})?)(?![\d,.]\d)"
_BOUND = (
    r"(?:(?:up to|as low as|as much as|as little as|starting (?:at|from)|at least|from|"
    r"approximately|about)\s+)?"
)
_MONEY = _BOUND + r"\$\s*" + _NUMBER
_APR = re.compile(
    r"(?<![\d.])" + _BOUND + _NUMBER + r"\s*%\s*(?:annual percentage rate|APR)\b",
    re.I,
)
# Reject intervals that could leave just their last number next to the offer label.
_RANGE_END = r"\s*(?:[-\u2013—]|to|through|or|and)\s*"
_RANGE = re.compile(
    rf"(?:\$[\d,.]+|[\d.]+\s*%)\s*(?:APR\s*)?{_RANGE_END}\$?\d"
    rf"|\b[\d,.]+{_RANGE_END}(?:\$[\d,.]+|[\d.]+\s*%)",
    re.I,
)
_FOREIGN = re.compile(
    r"\b(?:CAD|AUD|NZD|SGD|HKD|EUR|GBP|JPY|CNY|MXN|BRL|CHF|INR|"
    r"(?:Canadian|Australian|Hong Kong|New Zealand|Singapore) dollars?)\b|"
    r"\b(?!US\$)[A-Za-z]{1,3}\$|[€£¥₹]",
    re.I,
)
_PAST = re.compile(
    r"\b(?:previous(?:ly)?|former(?:ly)?|last (?:year|month)|was|old rate|prior offer)\b", re.I
)
_LEASE = re.compile(_MONEY + r"\s*(?:/\s*(?:mo(?:nth)?\b)|per month|a month|monthly)", re.I)
_CASH_LABEL = (
    r"(?:loyalty cash|bonus cash|customer cash|cash (?:incentive|allowance|rebate|bonus)|rebate)"
)
_CASH = re.compile(_MONEY + r"\s+(?:in\s+)?" + _CASH_LABEL + r"\b", re.I)
_CASH_FIRST = re.compile(_CASH_LABEL + r"\s*(?::|of)?\s*" + _MONEY, re.I)
_START = (
    r"\b(?:on or after|starting(?: on)?|effective(?: as of)?|beginning(?: on)?|from|between)\s+"
)
_END = (
    r"\b(?:through|until|ending|ends?|expires?|by|on or before|no later than)"
    r"(?:\s+on)?\s*:?\s+"
)
_DATE = (
    r"(?:[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}))"
)
_DATES = re.compile(rf"(?P<start>{_START})?(?P<end>{_END})?(?P<date>{_DATE})\b", re.I)
# After consuming supported dates, a remaining calendar fragment is an unresolved condition.
_SHORT_DATE = re.compile(
    r"\b(?:\d{1,2}/\d{1,2}|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)\.?\s+\d{1,2})\b",
    re.I,
)
_CREDIT = re.compile(
    r"\b(?:no credit requirements?|excellent credit|"
    r"(?:well[- ]qualified|credit[- ]qualified|qualified)"
    r" (?:buyers|customers|applicants|lessees)|(?:approved|qualifying) credit)\b",
    re.I,
)
_STATES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|"
    "Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|"
    "Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|"
    "New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
    "West Virginia|Wisconsin|Wyoming|District of Columbia"
)
_ELIGIBILITY = re.compile(
    r"\b(?:current (?:Subaru|Tesla) owners|(?:active[- ]duty|retired) military(?: personnel)?"
    r"|recent college graduates|new (?:and untitled|inventory) vehicles"
    r"|(?:cannot|may not) be combined with (?:any )?other offers"
    r"|subject to credit approval"
    rf"|(?:available only in|only available in|residents of) (?:{_STATES})"
    rf"(?:(?:, | and | or )(?:{_STATES}))*)\b",
    re.I,
)
_TERM = re.compile(
    r"\b(?:(up to|as long as|maximum(?: of)?)\s+)?"
    r"(?:(\d{1,3})\s*(?:to|[-\u2013—])\s*)?(\d{1,3})[- ]+months?\b",
    re.I,
)
_DOWN = re.compile(
    r"(?:(min(?:imum)?\.?|at least)\s+(?:of\s+)?)?"
    + _NUMBER
    + r"\s*%\s*(?:minimum\s+)?down(?: payment)?\b",
    re.I,
)
_DOWN_FIRST = re.compile(
    r"\b(minimum|min\.?|at least)?\s*down payment\s*(?:of|:|is)?\s*" + _NUMBER + r"\s*%",
    re.I,
)
_SIGNING = re.compile(_MONEY + r"\s+(?:total\s+)?due at (?:lease )?signing", re.I)
_CASH_DOWN = re.compile(_MONEY + r"\s+down(?: payment)?\b", re.I)


def _number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def anchors(text: str) -> Iterator[tuple[OfferKind, re.Match[str]]]:
    for kind, pattern in _ANCHORS:
        for match in pattern.finditer(text):
            yield kind, match


_ANCHORS: tuple[tuple[OfferKind, re.Pattern[str]], ...] = (
    ("finance", _APR),
    ("lease", _LEASE),
    ("cash", _CASH),
    ("cash", _CASH_FIRST),
)


def _date(raw: str) -> date | None:
    raw = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", raw, flags=re.I)
    raw = raw.replace(",", "").replace(".", "")
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _dates(text: str, ref: Ref, today: date) -> list[Claim] | None:
    facts: list[Claim] = []
    last_end = 0
    for match in _DATES.finditer(text):
        when = _date(match["date"])
        connector = text[last_end : match.start()].strip().lower()
        is_end = bool(match["end"]) or (
            bool(facts) and connector in {"-", "\u2013", "—", "to", "and"}
        )
        # An unlabeled date could be a deadline or start. Neither can safely be assumed.
        if when is None or (not is_end and not match["start"]):
            return None
        if (is_end and today > when) or (not is_end and today < when):
            return None
        field = "expires_on" if is_end else "effective_from"
        if not is_end and re.search(
            r"\border(?:s|ed)?\b[^.!?]{0,75}$", text[: match.start()], re.I
        ):
            field = "orders_from"
        facts.append(claim(ref, field, when.isoformat(), qualifier=match[0]))
        last_end = match.end()
    # Do not silently drop a stated deadline written in an unsupported format.
    remaining = _DATES.sub(" ", text)
    if _SHORT_DATE.search(remaining) or re.search(
        r"\b(?:expires?|ends? on|effective (?:on|from)|valid (?:until|through|from)|"
        r"(?:orders?|delivery) (?:by|after|before)|on or after)\b",
        remaining,
        re.I,
    ):
        return None
    return facts


def _payment_terms(text: str, ref: Ref) -> Iterator[Claim]:
    for term in _TERM.finditer(text):
        if term[2]:
            yield claim(ref, "min_term_months", int(term[2]), "months", term[0])
        field = "max_term_months" if term[1] or term[2] else "term_months"
        yield claim(ref, field, int(term[3]), "months", term[0])
    for pattern in (_DOWN, _DOWN_FIRST):
        for match in pattern.finditer(text):
            minimum = match[1] or "minimum" in match[0].lower()
            yield claim(
                ref,
                "min_down_pct" if minimum else "down_pct",
                _number(match[2]),
                "percent",
                match[0],
            )
    for field, pattern in (("due_at_signing_usd", _SIGNING), ("down_payment_usd", _CASH_DOWN)):
        for match in pattern.finditer(text):
            yield claim(ref, field, _number(match[1]), "USD", match[0])


_RESTRICTION = re.compile(
    r"\b(?:only|exclusively|requires?|must|unless|limited to|members?|residents?|credit|qualif\w*"
    r"|military|graduates?|owners?|buyers?|eligib\w*|restric\w*|available (?:to|for))\b",
    re.I,
)
_CONNECTORS = re.compile(
    r"\b(?:a|an|and|applicants?|appl(?:y|ies)|are|available|be|buyers?|customers|exclusively"
    r"|financing|for|if|in|is|must|new|of|offer|on|only|or|orders|placed|purchase|qualifying"
    r"|qualify|required|requires|subject|terms|the|these|this|to|valid|vehicles?|with)\b"
)


def _unsupported_requirement(text: str, facts: list[Claim], subject: str) -> bool:
    # Keep arbitrary publisher prose out of evidence. Abstain on unparsed eligibility conditions.
    matches = [str(c.qualifier or c.value) for c in facts]
    if subject:
        matches.append(subject)
    # On equal spans, mask the parsed term before an overlapping vehicle name.
    for snippet in sorted(dict.fromkeys(matches), key=len, reverse=True):
        text = re.sub(re.escape(snippet), "~", text, flags=re.I)
    text = re.sub(r"\bZIP(?: code)?\s*:?\s*\d{5}\b", "~", text, flags=re.I)
    for clause in re.split(r"[;.!?]", text.casefold()):
        if _RESTRICTION.search(clause) and (
            "~" not in clause or re.search("[a-z]", _CONNECTORS.sub("", clause))
        ):
            return True
    return False


def terms(text: str, ref: Ref, today: date, *, subject: str = "") -> list[Claim] | None:
    facts = _dates(text, ref, today)
    if facts is None or _RANGE.search(text) or _FOREIGN.search(text) or _PAST.search(text):
        return None
    for kind, match in anchors(text):
        amount = _number(match[1])
        if kind == "finance":
            facts.append(claim(ref, "apr_pct", amount, "percent", match[0]))
        else:
            field = "lease_monthly_usd" if kind == "lease" else "cash_incentive_usd"
            facts.append(claim(ref, field, amount, "USD", match[0]))
    facts.extend(_payment_terms(text, ref))
    for field, pattern in (("credit_tier", _CREDIT), ("eligibility", _ELIGIBILITY)):
        facts.extend(claim(ref, field, m[0]) for m in pattern.finditer(text))
    return None if _unsupported_requirement(text, facts, subject) else facts
