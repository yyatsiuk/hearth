"""Compare explicitly labelled values for a single attribute of the question.

These are citations, not a vote for truth. Do not infer a unit, a date from a news
dateline, or a district from mere proximity to a city.
"""

import calendar
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal

from hearth.answers.evidence.official import publisher
from hearth.answers.evidence.qualified_amounts import other_currency, states_charge
from hearth.answers.evidence.query import words
from hearth.answers.evidence.release_dates import (
    Release,
    dated_passages,
    requested_release,
    same_release,
    unambiguous,
)
from hearth.answers.evidence.subjects import Witness, by_subject
from hearth.answers.passages.tables import Question as TableQuestion
from hearth.search.result_copies import page_key
from hearth.text.markdown_cells import cells

_UNITS = {
    "kg": r"kg|kilograms?",
    "lb": r"lbs?|pounds?",
    "km": r"km|kilomet(?:er|re)s?",
    "m": r"m|met(?:er|re)s?",
    "cm": r"cm|centimet(?:er|re)s?",
    "ft": r"ft|feet",
}
_MEASURE = re.compile(r"\b(weight|mass|height|length|width|depth|distance|diameter)\b", re.I)
_RELEASE = re.compile(r"\b(?:release(?:d)?|publish(?:ed)?|publication|launch(?:ed)?)\b", re.I)
_PLACE = re.compile(r"\b(?:which|what)\s+(?:\w+\s+)?(district|county|province|subdivision)\b", re.I)
_MONTHS = {name[:3].lower(): number for number, name in enumerate(calendar.month_name) if name}
_MONTH = "(?:" + "|".join([*calendar.month_name[1:], *calendar.month_abbr[1:]]) + ")"
_DATE = re.compile(
    rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|{_MONTH}\.?\s+\d{{1,2}},?\s+\d{{4}}|"
    rf"\d{{1,2}}[- ]{_MONTH}\.?[- ]\d{{4}})\b",
    re.I,
)
_CAPITALS = r"\b[A-Z][\w\u2019'-]{0,40}(?: +[A-Z][\w\u2019'-]{0,40}){0,3}"
_NUMBER = r"(?<![\w.,\u2013\u2212-])\d{1,15}(?:,\d{3}){0,4}(?:\.\d{1,8})?"
_MODEL = re.compile(r"\b([a-z][a-z0-9]{0,15})-\d{1,5}[a-z]?\b", re.I)
_MULTI = re.compile(r"\b(?:compare|list all|respectively|how do|how does)\b", re.I)


def _iso(text: str) -> str:
    if not text[:4].isdigit():
        a, b, y = re.split(r"[- ,\.]+", text)
        month, day = (b, a) if a.isdigit() else (a, b)
        text = f"{y}-{_MONTHS.get(month[:3].lower(), 0):02}-{int(day):02}"
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


_DIVIDEND = re.compile(r"\bdividends?\b", re.I)
_RATE = re.compile(
    r"\b(?:policy (?:interest )?rate|key (?:interest )?rate|"
    r"(?:target (?:for the )?)?overnight (?:interest )?rate|interest rate)\b",
    re.I,
)
_BAG = re.compile(r"\b(?:first|1st) (?:checked )?bags?\b", re.I)
_PRICE = re.compile(r"\b(?:pric(?:e[sd]?|ing)|costs?)\b", re.I)
_CURRENCY = re.compile(rf"(?P<currency>[$€£¥])\s*(?P<number>{_NUMBER})")
_PERCENT = re.compile(rf"(?P<number>{_NUMBER})\s*(?:%|percent\b)", re.I)
_LOCAL_DATE = re.compile(
    r"^\s*(?:#+\s+)?[*_]*(?:as of|effective(?: from)?|updated)\s*[:*_]*\s*", re.I
)
_NUMERIC_DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}\b")
_NON_QUARTERLY = re.compile(r"\b(?:annual(?:ized)?|monthly|special)\s+$", re.I)
_BAG_COST = re.compile(
    r"\s*(?:fees?\s*)?(?:(?:costs?|is|was|at|(?:starts?|starting|begins?) at)\s+|[:=]\s*)?",
    re.I,
)
_BAG_SCOPE = re.compile(r"\b(?:transatlantic|international)\b", re.I)
_DOMESTIC = re.compile(r"\b(?:domestic|within)\b", re.I)
_BAG_SEASON = re.compile(r"\s*(?:each way\s*)?(?:during\s+)?(off[- ]peak|peak)\b", re.I)
_SEASON = re.compile(r"\b(?:off[- ]peak|peak)\b", re.I)
_BILLING = re.compile(r"\b(?:annual(?:ly)?|yearly|month(?:ly|-to-month))\b", re.I)
_SEAT = re.compile(r"(?:per |/\s*)(?:user|person|seat|member)\b", re.I)
_AFTER_LABEL = r"\s*(?:(?:of|is|was|to|at) +|[:=]\s*)?"
_STORE_COUNT = re.compile(r"\b(?:stores? open|store counts?|number of stores)\b", re.I)
_STORE_SCOPE = re.compile(r"\b(?:company[- ]operated|licensed)\b", re.I)
_STORE_SCALE = re.compile(r"\b(?:figures|counts|numbers)\s+in\s+(thousands|millions)\b", re.I)
_HOLDING_COHORT = re.compile(r"\btop\s+(\d{1,3})\s+(?=holdings?\b)", re.I)

type Amount = Literal["bag", "money", "rate", "quantity"]
_FEE = re.compile(r"\b(?:fees?|prices?|pricing|costs?)\b", re.I)
_RATE_REQUEST = re.compile(r"\b(?:rates?|target range)\b", re.I)
# A price index, its level or its inflation is a percentage or an index value, not a sum:
# "latest PCE price index year over year" kept only blocks with a dollar figure (2026-11-26).
_PRICE_INDEX = re.compile(r"\b(?:price|cost)[- ](?:index|indices|indexes|level|inflation)\b", re.I)
_EXPLANATION = re.compile(r"^\s*(?:why|what (?:causes|happens)|how (?:do|does|can|to))\b", re.I)
_BAG_AMOUNT = re.compile(
    _BAG.pattern
    + r"(?:(?!\b(?:second|2nd|third|3rd|included|free|savings?)\b)[^.|!\n;?$€£¥]){0,72}"
    + _CURRENCY.pattern,
    re.I,
)
_MEASURED = re.compile(
    rf"{_NUMBER}\s*(?:dollars?|euros?|pounds?|kg|[KMGT]i?B|[kMGT]?Wh|"
    r"hours?|minutes?|seconds?|days?|requests?|units?)\b",
    re.I,
)
_DOLLARS = re.compile(rf"{_NUMBER}\s*(?:USD|EUR|GBP|dollars?|euros?)\b", re.I)
_RATE_COLUMN = re.compile(
    r"\brates?\b|\btarget\b|%|\bpercent\b|^\d+\s*(?:[- ]\s*)?(?:days?|mo(?:nths?)?|yrs?|years?)$",
    re.I,
)
_RATE_CELL = re.compile(r"[\u2212-]?\d+(?:\.\d+)?")


def amount_request(question: str) -> Amount | None:
    if _EXPLANATION.match(question):
        return None
    if _BAG.search(question) and _FEE.search(question):
        return "bag"
    if _FEE.search(_PRICE_INDEX.sub(" ", question)) or re.search(
        r"\bVAT (?:registration )?thresholds?\b", question, re.I
    ):
        return "money"
    if _RATE_REQUEST.search(question) and not re.search(r"\brate limit", question, re.I):
        return "rate"
    return "quantity" if re.search(r"\bhow much\b", question, re.I) else None


def has_amount(kind: Amount, text: str, question: str = "") -> bool:
    """Whether `text` states the requested amount: a sum, or for a fee asked for one population
    the clause that sets it to nothing for that population (qualified_amounts.py)."""
    # Search-result titles and heading paths can contain an amount that the passage never states.
    body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    body = re.sub(r"\[([^\[\]]*)\]\([^()\s]*\)", r"\1", body).replace("*", "")
    if kind == "bag":
        return bool(_BAG_AMOUNT.search(body)) or any(
            row.startswith("|")
            and (parts := cells(row))
            and _BAG.search(parts[0])
            and any(_CURRENCY.search(cell) for cell in parts[1:])
            for row in body.splitlines()
        )
    if kind == "rate":
        return bool(re.search(r"\d\s*(?:%|percent\b)", body, re.I) or _table_rate(body))
    if _CURRENCY.search(body) or _DOLLARS.search(body) or other_currency(body):
        return True
    if kind == "money" and states_charge(question, body):
        return True
    return kind == "quantity" and bool(_MEASURED.search(body) or _PERCENT.search(body))


def _table_rate(text: str) -> bool:
    columns: tuple[int, ...] = ()
    for line in text.splitlines():
        if not line.startswith("|"):
            columns = ()
            continue
        row = cells(line)
        if not columns:
            columns = tuple(i for i, label in enumerate(row) if _RATE_COLUMN.search(label))
        elif any(i < len(row) and _RATE_CELL.fullmatch(row[i]) for i in columns):
            return True
    return False


def _number(number: str) -> str:
    integer, _, fraction = number.replace(",", "").partition(".")
    fraction = fraction.rstrip("0")
    return f"{int(integer):,}" + (f".{fraction}" if fraction else "")


def _money(match: re.Match[str]) -> str:
    whole, _, fraction = _number(match["number"]).partition(".")
    suffix = f".{fraction.ljust(2, '0')}" if fraction else ""
    return f"{match['currency']}{whole}{suffix}"


@dataclass(frozen=True, slots=True)
class FigureValue:
    field: str
    value: str
    when: str


@dataclass(frozen=True, slots=True)
class Figure:
    kind: Literal["rate", "dividend", "price", "bag", "holdings", "stores"]
    question: str
    period: str = ""
    billing: str = ""

    def row_query(self) -> str:
        # A cohort size is not the name of its last row in a numbered holdings table.
        if self.kind == "holdings" and _HOLDING_COHORT.search(self.question):
            # "Holdings" names the column, even if a company happens to have it in its name.
            return re.sub(
                r"\bholdings?\b", " ", _HOLDING_COHORT.sub("top ", self.question), flags=re.I
            )
        return self.question

    @property
    def cohort(self) -> int:
        match = _HOLDING_COHORT.search(self.question) if self.kind == "holdings" else None
        return int(match[1]) if match else 0

    def values(self, text: str, stated: str = "") -> tuple[FigureValue, ...]:
        if not re.search(r"\d", text) or not self.in_scope(text):
            return ()
        plain = text.replace("**", "").replace(r"\*", "")
        values = self._records(plain, stated)
        return tuple(dict.fromkeys(v for v in values if self._period_matches(v.when)))

    def in_scope(self, text: str) -> bool:
        if (count := self.cohort) and _outside_cohort(text, count):
            return False
        if self.kind != "bag" or not _DOMESTIC.search(self.question):
            return True
        for line in reversed(text.splitlines()):
            if line.startswith("#"):
                if _DOMESTIC.search(line):
                    return True
                if _BAG_SCOPE.search(line):
                    return False
        return True

    def _period_matches(self, when: str) -> bool:
        if not self.period or not when:
            return True
        if re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", when):
            return self.period.startswith(when) or when.startswith(self.period)
        return True

    def _records(self, text: str, when: str) -> Iterator[FigureValue]:
        if self.kind == "price":
            yield from self._price_cards(text, when)
        headers: tuple[str, ...] = ()
        source_date = when
        store_scope = _store_scope(self.question) if self.kind == "stores" else ""
        table_scope = ""
        scale = 1
        for line in text.splitlines():
            if line.startswith("#"):
                when = source_date
                table_scope = ""
                scale = 1
            if authored := _LOCAL_DATE.search(line):
                when = _date_value(line[authored.end() :]) or when
            if line.startswith("|"):
                row = cells(line)
                if all(re.fullmatch(r"[:\s-]*", cell) for cell in row):
                    continue
                if not headers:
                    headers = row
                elif self.kind != "stores" or not store_scope or table_scope == store_scope:
                    yield from self._row(headers, row, when, scale)
            else:
                headers = ()
                if self.kind == "stores" and (scope := _store_scope(line)):
                    table_scope = scope
                if self.kind == "stores" and (unit := _STORE_SCALE.search(line)):
                    scale = 1_000 if unit[1].lower() == "thousands" else 1_000_000
                for clause in re.split(r"[;!?]|\.(?=\s|$)", line):
                    yield from self._prose(clause, when)

    def _price_cards(self, text: str, when: str) -> Iterator[FigureValue]:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for i, name in enumerate(lines[:-2]):
            if not re.fullmatch(r"[\w][\w +&/-]{1,44}", name) or not _named(name, self.question):
                continue
            for j in range(i + 1, min(i + 4, len(lines) - 1)):
                if not _CURRENCY.match(lines[j]):
                    continue
                unit = lines[j + 1]
                if _SEAT.search(unit):
                    costs = list(_CURRENCY.finditer(lines[j]))
                    # A concatenated regular and discounted price needs the explicit
                    # promotion text before the first amount can be compared.
                    if len(costs) == 2 and re.search(r"\b\d+% off\b", lines[j - 1], re.I):
                        costs = costs[:1]
                    if len(costs) == 1:
                        yield from self._prices(name, unit, costs[0][0], when)
                break

    def _row(
        self, headers: tuple[str, ...], row: tuple[str, ...], when: str, scale: int
    ) -> Iterator[FigureValue]:
        if len(headers) != len(row) or not row:
            return
        label = row[0]
        columns = tuple(zip(headers, row, strict=True))
        if self.kind == "rate":
            yield from _rate_row(label, columns[1:], when)
        elif self.kind == "bag":
            for heading, cell in columns[1:]:
                if season := _SEASON.search(heading):
                    yield from _bag_cell(cell, season[0], when)
        elif self.kind == "price" and _named(label, self.question):
            for heading, cell in columns[1:]:
                if _PRICE.search(heading):
                    yield from self._prices(label, heading, cell, when)
        elif self.kind == "holdings":
            yield from _holding_row(columns, when)
        elif self.kind == "stores":
            name = TableQuestion.parse(label).phrase
            if name.strip() and name in TableQuestion.parse(self.question).phrase:
                yield from _store_row(name.strip(), columns[1:], when, scale)

    def _prices(self, name: str, label: str, cell: str, when: str) -> Iterator[FigureValue]:
        periods = [m[0].lower() for m in _BILLING.finditer(label)]
        costs = list(_CURRENCY.finditer(cell))
        if len(periods) == len(costs) and _SEAT.search(label):
            for period, cost in zip(periods, costs, strict=True):
                cadence = _billing(period)
                if not self.billing or self.billing == cadence:
                    yield FigureValue(f"{name} ({cadence})", _money(cost), when)

    def _prose(self, clause: str, when: str) -> Iterator[FigureValue]:
        if self.kind == "bag":
            for match in _BAG.finditer(clause):
                tail = clause[match.end() :]
                label = _BAG_COST.match(tail)
                assert label is not None
                value = _CURRENCY.match(tail, label.end())
                if not value:
                    continue
                # In prose require each seasonal qualifier beside the corresponding amount.
                for cost in _CURRENCY.finditer(tail, value.start()):
                    if season := _BAG_SEASON.match(tail, cost.end()):
                        yield FigureValue(season[1].lower().replace(" ", "-"), _money(cost), when)
        elif self.kind in {"dividend", "rate"}:
            yield from self._labelled(clause, when)

    def _labelled(self, clause: str, when: str) -> Iterator[FigureValue]:
        anchor = _DIVIDEND if self.kind == "dividend" else _RATE
        pattern = _CURRENCY if self.kind == "dividend" else _PERCENT
        for match in anchor.finditer(clause):
            if self.kind == "dividend" and _NON_QUARTERLY.search(clause[: match.start()]):
                continue
            tail = clause[match.end() :]
            # A change in basis points or the previous rate is distinct from the new rate.
            label = re.match(r"(?:[^,;\n]{0,75}?\bto\s+|" + _AFTER_LABEL + ")", tail, re.I)
            if label and (value := pattern.match(tail, label.end())):
                if self.kind == "dividend" and not re.search(
                    r"\bper (?:common |ordinary )?share\b",
                    tail[value.end() : value.end() + 35],
                    re.I,
                ):
                    continue
                number = (
                    _money(value) if self.kind == "dividend" else _number(value["number"]) + "%"
                )
                yield FigureValue(self.kind, number, when)


def _date_value(text: str) -> str:
    if value := _DATE.match(text):
        return _iso(value[0])
    if value := _NUMERIC_DATE.match(text):
        try:
            return datetime.strptime(value[0], "%m/%d/%Y").date().isoformat()
        except ValueError:
            return ""
    return ""


def figure_date_caption(text: str) -> bool:
    return bool((label := _LOCAL_DATE.match(text)) and _date_value(text[label.end() :]))


def _outside_cohort(text: str, count: int) -> bool:
    rows = [cells(line) for line in text.splitlines() if line.startswith("|")]
    if len(rows) < 3 or not rows[0] or words(rows[0][0]) not in {"rank", "no"}:
        return False
    ranks = [row[0] for row in rows[2:] if row and row[0].isascii() and row[0].isdecimal()]
    return bool(ranks and all(len(rank) > 3 or int(rank) > count for rank in ranks))


def _store_scope(text: str) -> str:
    scopes = {match[0].casefold().replace(" ", "-") for match in _STORE_SCOPE.finditer(text)}
    return next(iter(scopes)) if len(scopes) == 1 else ""


def _store_row(
    name: str, columns: tuple[tuple[str, str], ...], when: str, scale: int
) -> Iterator[FigureValue]:
    for heading, cell in columns:
        if _STORE_COUNT.search(heading) and re.fullmatch(r"\d{1,15}(?:,\d{3}){0,4}", cell.strip()):
            published = _DATE.search(heading.replace("<br>", " "))
            day = _iso(published[0]) if published else when
            yield FigureValue(name, f"{int(cell.replace(',', '')) * scale:,}", day)


def _rate_row(label: str, columns: tuple[tuple[str, str], ...], when: str) -> Iterator[FigureValue]:
    when = _date_value(label.strip()) or when
    for heading, cell in columns:
        if re.search(r"\b(?:target|(?:interest )?rate)\b.*%", heading, re.I) and (
            value := re.fullmatch(_NUMBER, cell.strip())
        ):
            yield FigureValue("rate", _number(value[0]) + "%", when)


def _holding_row(columns: tuple[tuple[str, str], ...], when: str) -> Iterator[FigureValue]:
    ticker = next((c for h, c in columns if words(h) in {"ticker", "symbol"}), "")
    ticker = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", ticker)
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,7}", ticker):
        return
    for heading, cell in columns:
        if re.search(r"\bweight\b|% of fund", heading, re.I) and (
            value := _PERCENT.fullmatch(cell.strip())
        ):
            yield FigureValue(ticker, _number(value["number"]) + "%", when)


def _bag_cell(cell: str, season: str, when: str) -> Iterator[FigureValue]:
    for match in _BAG.finditer(cell):
        after = _BAG_COST.match(cell[match.end() :])
        assert after is not None
        if value := _CURRENCY.match(cell, match.end() + after.end()):
            yield FigureValue(season.lower().replace(" ", "-"), _money(value), when)


def _named(label: str, question: str) -> bool:
    return bool(label and f" {words(label)} " in f" {words(question)} ")


def _billing(value: str) -> str:
    return "monthly" if value.startswith("month") else "annual"


def figure_target(question: str) -> Figure | None:
    period = _iso(m[0]) if (m := _DATE.search(question)) else ""
    if _DIVIDEND.search(question) and re.search(
        r"\b(?:per share|quarterly|dividend amount)\b", question, re.I
    ):
        return Figure("dividend", question, period)
    if (rate := _RATE.search(question)) or _BAG.search(question):
        return Figure("rate" if rate else "bag", question, period)
    if _PRICE.search(question) and (
        _SEAT.search(question) or re.search(r"\bbill(?:ed|ing)\b", question, re.I)
    ):
        # "Per month" is the quoted unit and does not itself specify the billing cadence.
        billing = _BILLING.search(question)
        return Figure("price", question, period, _billing(billing[0].lower()) if billing else "")
    if re.search(r"\bholdings?\b", question, re.I) and re.search(
        r"\b(?:weight|percentage|top)\b", question, re.I
    ):
        return Figure("holdings", question, period)
    if _STORE_COUNT.search(question):
        years = set(re.findall(r"\b(?:19|20)\d{2}\b", question))
        year = next(iter(years)) if len(years) == 1 else ""
        return Figure("stores", question, period or year)
    return None


def _model_scope(text: str, model: str) -> str:
    """Drop sibling-model specifications from matching, preserving the text for display."""
    if not model:
        return text
    family = model.partition("-")[0]
    tagged = re.compile(r"\b(" + re.escape(family) + r"-\d{1,5}[a-z]?)\b", re.I)
    kept = []
    heading_matches = True
    for line in text.splitlines():
        parts = tagged.split(line)
        if line.startswith("#") and len(parts) > 1:
            heading_matches = any(tag.lower() == model for tag in parts[1::2])
        if heading_matches and all(tag.lower() == model for tag in parts[1::2]):
            kept.append(line)
            continue
        if heading_matches:
            kept.append(parts[0])
        kept.extend(
            part for tag, part in zip(parts[1::2], parts[2::2], strict=True) if tag.lower() == model
        )
    return "\n".join(kept)


@dataclass(frozen=True)
class Target:
    anchor: re.Pattern[str]
    value: re.Pattern[str]
    unit: str = ""
    dated: bool = False
    trailing: re.Pattern[str] | None = None
    model: str = ""
    release_question: str = ""
    release: str = ""

    def claims(self, text: str) -> dict[str, str]:
        found: dict[str, str] = {}
        label = ""
        for raw in _model_scope(text[:32_000], self.model).splitlines():
            line = re.sub(r"\b(max|min)\.(?=\s)", r"\1", raw.replace("*", ""), flags=re.I).strip(
                " |"
            )
            if not line:
                continue
            if self.dated:
                if label:
                    line = label + " " + line
                label = (
                    raw.strip()
                    if re.fullmatch(r"(?:release|publication) date[: ]*", raw.strip(), re.I)
                    else ""
                )
                line = re.sub(r"\b(release date|publication date)\. ", r"\1: ", line, flags=re.I)
            for m in self.value.finditer(line):
                # Restrict the label to the same clause. A neighbouring table row or
                # an earlier "empty weight" must not explain this number.
                before = re.split(r"[;!?]|\.(?:\s|$)", line[max(0, m.start() - 90) : m.start()])
                # Also accept "take-off weight near the 1,240 kg (2,734 lb) maximum".
                trailing_label = (
                    self.trailing
                    and self.trailing.match(line[m.end() :])
                    and re.search(
                        r"\bweight\s+(?:(?:near|of|at)\s+)?(?:the\s+)?$", before[-1], re.I
                    )
                )
                if not (self.anchor.search(before[-1]) or trailing_label):
                    continue
                if self.dated:
                    value = _iso(m[0])
                elif self.unit:
                    value = m["number"]
                    value = value.replace(",", "")
                    integer, dot, fraction = value.partition(".")
                    fraction = fraction.rstrip("0")
                    value = f"{int(integer):,}{dot if fraction else ''}{fraction} {self.unit}"
                else:
                    value = m["name"]
                    if re.search(r"['\u2019]s\b", value, re.I):
                        continue
                if value and value not in found:
                    found[value] = line[max(0, m.start() - 110) : m.end() + 110]
        return found


def target(question: str) -> Target | None:
    if _MULTI.search(question):
        return None
    measure = _MEASURE.search(question)
    if measure:
        for unit, names in _UNITS.items():
            if re.search(
                rf"\b(?:in|to)\s+(?:{names})\b|\((?:{names})\)|\b(?:{names})\s*\??$", question, re.I
            ):
                qualifier = ""
                if re.search(r"\bmax(?:imum)?\b", question, re.I):
                    qualifier = r"\bmax(?:imum)?\.?[\w -]{0,24}"
                elif re.search(r"\bmin(?:imum)?\b", question, re.I):
                    qualifier = r"\bmin(?:imum)?\.?[\w -]{0,24}"
                anchor = re.compile(
                    qualifier
                    + measure[0]
                    + r"\b(?![^;]{0,40}\b(?:empty|normal|minimum|maximum) weight\b)",
                    re.I,
                )
                value = re.compile(rf"(?P<number>{_NUMBER})\s*(?:{names})\b", re.I)
                trailing = None
                if qualifier and measure[0].lower() == "weight":
                    bound = "maximum" if "max" in qualifier else "minimum"
                    trailing = re.compile(
                        r"(?:\s*\([\d,. ]+(?:lb|lbs|kg)\))?\s+" + bound + r"\b", re.I
                    )
                models = {m[0].lower() for m in _MODEL.finditer(question)}
                if len(models) > 1:
                    return None
                return Target(anchor, value, unit, trailing=trailing, model=next(iter(models), ""))
    if _RELEASE.search(question) and re.search(r"\b(?:when|day|date)\b", question, re.I):
        return Target(
            _RELEASE,
            _DATE,
            dated=True,
            release=requested_release(question),
            release_question=question,
        )
    if place := _PLACE.search(question):
        return Target(
            re.compile(r"\b(?:in|within|of)\s+(?:the\s+)?$", re.I),
            re.compile(rf"(?P<name>{_CAPITALS})\s+(?i:{place[1]})\b"),
        )
    return None


@dataclass(frozen=True)
class Citation:
    index: int
    host: str
    value: str
    context: str
    snippet: bool = False
    release: Release | None = None

    def reference(self, *, label_page: bool = False) -> str:
        medium = " search snippet" if self.snippet else " page passage" if label_page else ""
        return f"[{self.index + 1}]{medium}"


def citations(
    attr: Target, index: int, url: str, text: str, *, snippet: bool = False
) -> list[Citation]:
    host = page_key(url)[0].removeprefix("www.")
    if not host:
        return []
    return [
        Citation(index, host, value, quote, snippet) for value, quote in attr.claims(text).items()
    ]


def quoted_citations(
    attr: Target, index: int, url: str, text: str, title: str, *, snippet: bool = False
) -> list[Citation]:
    if not attr.release:
        return citations(attr, index, url, text, snippet=snippet)
    return [
        replace(claim, release=scope)
        for scope, passage in dated_passages(
            text[:32_000], attr.release_question, attr.release, title
        )
        for claim in citations(attr, index, url, passage, snippet=snippet)
    ]


def independent(claims: Iterable[Citation], works: Mapping[int, int]) -> dict[str, list[Citation]]:
    """Count each work, publisher and verbatim wire passage once for a value."""
    groups: dict[str, list[Citation]] = defaultdict(list)
    editions: dict[str, set[int]] = defaultdict(set)
    hosts: dict[str, set[str]] = defaultdict(set)
    phrases: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for claim in claims:
        domain = publisher(claim.host)
        tokens = re.findall(r"\w+", claim.context.casefold())
        quotes = {tuple(tokens[i : i + 10]) for i in range(len(tokens) - 9)}
        work = works.get(claim.index, claim.index)
        if (
            work not in editions[claim.value]
            and domain not in hosts[claim.value]
            and not phrases[claim.value].intersection(quotes)
        ):
            groups[claim.value].append(claim)
        editions[claim.value].add(work)
        hosts[claim.value].add(domain)
        phrases[claim.value].update(quotes)
    return groups


_WHOLE = r"(?:\d{1,3}(?:,\d{3}){1,3}|\d{1,11})"
_LB_KG_PAIR = re.compile(
    rf"(?<![\w.,+\u2013\u2212-])({_WHOLE})\s*(?:lbs?|pounds?)\s*\(\s*({_WHOLE})\s*kg\)", re.I
)
_KG_PER_LB = 0.45359237


def _pound_values(
    claims: Iterable[Citation], anchor: re.Pattern[str] | None = None
) -> Iterator[tuple[Citation, int]]:
    for claim in claims:
        if not claim.value.endswith(" kg"):
            continue
        for pair in _LB_KG_PAIR.finditer(claim.context):
            before = claim.context[: pair.start()].rstrip(" :|=-")
            # For a single-source check, the requested label must introduce this exact pair.
            if anchor and not any(m.end() == len(before) for m in anchor.finditer(before)):
                continue
            if f"{int(pair[2].replace(',', '')):,} kg" == claim.value:
                yield claim, int(pair[1].replace(",", ""))


def _inconsistent_weight(claims: list[Citation], question: str) -> str:
    if not claims or not claims[0].value.endswith(" kg") or not (attr := target(question)):
        return ""
    for claim, pounds in _pound_values(claims, attr.anchor):
        converted = round(pounds * _KG_PER_LB)
        # Allow for rounding either displayed number to a whole unit.
        if abs(converted - int(claim.value.split()[0].replace(",", ""))) > 1:
            return (
                f"Unit check for {claim.reference()}: {pounds:,} lb converts to "
                f"about {converted:,} kg. The source prints {claim.value}."
            )
    return ""


def difference(
    claims: Iterable[Citation],
    question: str,
    *,
    witnesses: Mapping[int, Witness] | None = None,
) -> str:
    """`witnesses`: each cited source's title, page date and whether it is the body's own."""
    cited = list(claims)
    known = witnesses or {}
    split = by_subject(cited, question, known)
    target_field = target(question)
    release = target_field.release if target_field else ""
    lines: list[str] = []
    for subject, claims_for_subject in (split if split is not None else {"": cited}).items():
        group = unambiguous(claims_for_subject) if release else claims_for_subject
        compared = same_release(group, release)
        if release == "latest" and re.search(r"\bversion\b", question, re.I):
            # Different current versions answer the version question, not the date of one edition.
            compared.append(
                [
                    replace(c, value="version " + c.release.version)
                    for c in group
                    if c.release and c.release.current and c.release.version
                ]
            )
        lines.extend(line for g in compared if (line := _differ(g, question, known, subject)))
    return " ".join(lines) or _inconsistent_weight(cited, question)


def _differ(
    cited: list[Citation], question: str, known: Mapping[int, Witness], subject: str = ""
) -> str:
    works = {i: w.work for i, w in known.items() if w.work is not None}
    grouped = independent(cited, works)
    if (
        len(grouped) < 2
        or len({works.get(c.index, c.index) for group in grouped.values() for c in group}) < 2
        or len({publisher(c.host) for group in grouped.values() for c in group}) < 2
    ):
        return ""
    attr = target(question)
    # A date value carries its own year; a page date beside it reads as a second value.
    dated = bool(attr and attr.dated)
    parts = []
    label_page = any(c.snippet for group in grouped.values() for c in group)

    def own(c: Citation) -> bool:
        return c.index in known and known[c.index].own

    def ref(c: Citation) -> str:
        day = "" if dated or c.index not in known else known[c.index].date
        return c.reference(label_page=label_page) + (f" {day}" if day else "")

    # The publishing body's value first, then the value most independent sources state.
    ranked = sorted(grouped.items(), key=lambda item: (not any(map(own, item[1])), -len(item[1])))
    for value, group in ranked[:3]:
        refs = ", ".join(ref(c) for c in group)
        mine = next((c.host for c in group if own(c)), "")
        official = next((c.host for c in group if re.search(r"\.gov(?:\.[a-z]{2})?$", c.host)), "")
        named = next(
            (c.host for c in group if publisher(c.host) in question.casefold().split()), ""
        )
        origin = (
            f", publisher's own page {mine}"
            if mine
            else f", government source {official}"
            if official
            else f", named site {named}"
            if named
            else ""
        )
        parts.append(
            f"{value} ({len(group)} source{'s' if len(group) != 1 else ''} {refs}" + origin + ")"
        )
    conversion = _paired_weight(cited) if all(v.endswith(" kg") for v in grouped) else ""
    return (
        f"Sources differ{f' about {subject}' if subject else ''} — "
        + ", ".join(parts)
        + (" and other values" if len(grouped) > 3 else "")
        + "."
        + conversion
    )


def _paired_weight(claims: list[Citation]) -> str:
    # Two reported metric values sometimes translate the very same parenthesized
    # imperial figure. Show the check without declaring either document authoritative.
    pounds: dict[int, Citation] = {}
    for claim, lb in _pound_values(claims):
        pounds.setdefault(lb, claim)
    if len(pounds) != 1:
        return ""
    lb, claim = next(iter(pounds.items()))
    kg = f"{lb * _KG_PER_LB:,.0f} kg"
    return f" {claim.reference()} {lb:,} lb ≈ {kg}." if any(c.value == kg for c in claims) else ""
