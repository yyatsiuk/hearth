"""Starting prices on Honda's public Civic Sedan model page."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import dropwhile

from hearth.offers.cars.contracts import Batch, CarQuery, Ref, Row
from hearth.offers.cars.guides._evidence import at, batch, claim

_MODEL_YEAR = re.compile(
    r"^(?:(?:the|all[- ]new|new|Honda)\s+)*(19\d{2}|20\d{2})(?:\s+|(?=Civic\s+Sedan\b))",
    re.I,
)
_SEDAN = re.compile(r"(?:Honda\s+)?Civic\s+Sedan\b", re.I)
_MONEY = r"\$\s*(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?)"
_LABEL = r"(?P<label>(?:starting\s+|base\s+)?MSRP)"
_SEP = r"[\s*:†‡\u2013\u2014-]*"
_PRICES = (
    re.compile(rf"{_LABEL}{_SEP}{_MONEY}{_SEP}", re.I),
    re.compile(rf"{_MONEY}{_SEP}{_LABEL}{_SEP}", re.I),
)
# Names in arbitrary headings and cells can identify a person; admit only known trims.
_TRIM = re.compile(r"(?:LX|EX(?:-L)?|Sport(?: Touring|-L)?(?: Hybrid)?|Touring(?: Hybrid)?)", re.I)
_FEE_NOUN = re.compile(
    r"\b(?:destination|handling|delivery|freight|fees?|tax(?:es)?|registration|licens[ei])", re.I
)
_FEE_BASIS = re.compile(r"\b(?:exclud\w*|includ\w*|inclusion|plus|additional|extra)\b", re.I)
_GLOBAL_FEE = re.compile(
    r"^\W*(?P<all>all\s+)?(?:starting\s+)?MSRPs?\s+(?:exclud|includ|does|do|plus)", re.I
)

_TRIM_SECTION = re.compile(
    r"(?:compare (?:all )?)?trims?(?: levels?| (?:&|and) (?:specs|pricing))?", re.I
)
_NOTES = re.compile(r"(?:disclaimers?|pricing notes?|MSRP disclosures?|legal)", re.I)

_MARKER = re.compile(r"[†‡*]+")
_NON_MSRP = re.compile(r"\b(?:lease|lessee|leasing|APR|finance|payment|rebate)\b", re.I)

# Limit fee output to pricing language, including an explicitly dollar-denominated amount.
_FEE_TERMS = re.compile(
    r"(?:all|starting|base|MSRPs?|prices?|the|a|an|and|or|of|for|in|is|are|not|does|do|"
    r"excludes?|excluding|excluded|includes?|including|included|plus|additional|extra|"
    r"destination|freight|handling|delivery|processing|shipping|charges?|fees?|"
    r"tax(?:es)?|title|registration|licens(?:e|ing)|documentation|dealer|options?|"
    r"accessories|equipment|installed|premium|colors?|paint)\b|"
    r"\$\s*(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,6})(?:\.\d{2})?|[\s,&()\-]+",
    re.I,
)

type _Line = tuple[int, str]


@dataclass(frozen=True)
class _Price:
    trim: str
    amount: Decimal
    label: str
    marks: tuple[str, ...]
    line: int
    fees: tuple[_Line, ...]


def _plain(line: str) -> str:
    # Only the rendered link label is evidence for a price or model.
    line = re.sub(r"^\s*\[\[Image: [^\]\n]+\]\]\([^\n)]*\)\s*", "", line)
    line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"(\*\*|__)(\S(?:.*?\S)?)\1", r"\2", line)
    line = line.replace(r"\&", "&").replace(r"\*", "*")
    return " ".join(line.split()).strip()


def _model_sections(markdown: str) -> Iterator[tuple[int, list[_Line]]]:
    year = None
    blocked_depth = None
    section: list[_Line] = []
    for number, raw in enumerate(markdown.splitlines(), 1):
        line = _plain(raw)
        text = line.lstrip("# ")
        depth = len(line) - len(line.lstrip("#"))
        if blocked_depth is not None and (not depth or depth > blocked_depth):
            continue
        blocked_depth = None
        match = _MODEL_YEAR.match(text)
        if match and (not depth or _SEDAN.match(text, match.end())):
            if year is not None and section:
                yield year, section
            model = _SEDAN.match(text, match.end())
            year = int(match[1]) if model else None
            tail = text[model.end() :].strip() if model else ""
            section = [(number, tail)] if tail else []
        elif year is not None and line:
            # Unknown sections may be accessories, another model, or related listings.
            # Keep their boundary so that two adjacent price fragments never bridge them.
            if depth and not (
                _TRIM_SECTION.fullmatch(text) or _NOTES.fullmatch(text) or _trim_start(line)
            ):
                blocked_depth = depth
                section.append((number, "#"))
            else:
                section.append((number, line))
    if year is not None and section:
        yield year, section


def _price(text: str) -> tuple[Decimal, str, tuple[str, ...]] | None:
    for pattern in _PRICES:
        if m := pattern.fullmatch(text):
            return Decimal(m["amount"].replace(",", "")), m["label"], tuple(_MARKER.findall(text))
    return None


def _fee(line: str) -> str | None:
    note = line.lstrip("*†‡ ")
    # Drop a separate contact instruction. Reject any unknown words *inside* the fee
    # clause rather than dropping a condition that might change inclusion.
    accepted = []
    for part in re.split(r"(?<=[.;])(?=\s|$)", note):
        clause = re.split(
            r"\s+(?:[-|]\s+)?(?=contact|call|email|ask)\b", part.strip(), maxsplit=1, flags=re.I
        )[0].rstrip(" ,")
        if not clause or not (_FEE_NOUN.search(clause) and _FEE_BASIS.search(clause)):
            break
        if _FEE_TERMS.sub("", clause.rstrip(".;")) or _NON_MSRP.search(clause):
            break
        accepted.append(clause)
    return " ".join(accepted) or None


def _trim_start(line: str) -> tuple[str, str] | None:
    text = line.lstrip("# ").removeprefix("- ")
    label = re.match(r"trim\s*:\s*", text, re.I)
    text = text[label.end() :] if label else text
    price = re.search(r"\$|\b(?:starting\s+|base\s+)?MSRP\b", text, re.I)
    trim = (text[: price.start()] if price else text).rstrip(" \u2013\u2014-·:|")
    if _TRIM.fullmatch(trim):
        return trim, text[price.start() :] if price else ""
    return None


def _model_fees(lines: Sequence[_Line]) -> Iterator[tuple[str, _Line]]:
    in_notes = False
    for pos, line in lines:
        if line.startswith("#"):
            in_notes = bool(_NOTES.fullmatch(line.lstrip("# ")))
        match = _GLOBAL_FEE.match(line)
        # A singular fee statement next to a trim applies to that card alone.
        marker = _MARKER.match(line)
        if match and (match["all"] or in_notes or marker) and (fee := _fee(line)):
            symbol = marker[0] if marker and not match["all"] else ""
            yield symbol, (pos, fee)


def _card_prices(lines: Sequence[_Line]) -> Iterator[_Price]:
    for i, (number, line) in enumerate(lines):
        if not (start := _trim_start(line)):
            continue
        trim, inline = start
        nearby = [(number, inline)] if inline else []
        fees: list[_Line] = []
        for pos, other in lines[i + 1 : i + 8]:
            if other.startswith(("#", "|")) or _trim_start(other):
                break
            if not _MARKER.match(other) and (fee := _fee(other)):
                fees.append((pos, fee))
            nearby.append((pos, other))
        # Only skip explicitly labelled lease illustrations before the price. Never
        # jump past an unknown card name, an accessory description or a feature.
        candidates = list(
            dropwhile(lambda item: "$" in item[1] and _NON_MSRP.search(item[1]) is not None, nearby)
        )
        if not candidates:
            continue
        pos, first = candidates[0]
        found = _price(first)
        if not found and len(candidates) > 1:
            found = _price(first + " " + candidates[1][1])
        if found:
            yield _Price(trim, *found, pos, tuple(fees))


def _table_prices(lines: Sequence[_Line]) -> Iterator[_Price]:
    columns: list[str] = []
    for number, line in lines:
        if not line.startswith("|"):
            columns = []
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        lowered = [cell.casefold() for cell in cells]
        if "trim" in lowered:
            columns = lowered
            continue
        if not columns or len(columns) != len(cells):
            continue
        trim = cells[columns.index("trim")]
        if not _TRIM.fullmatch(trim):
            continue
        fees = tuple(
            (number, fee)
            for header, cell in zip(columns, cells, strict=True)
            if _FEE_NOUN.search(header) and not _NON_MSRP.search(header) and (fee := _fee(cell))
        )
        for header, cell in zip(columns, cells, strict=True):
            if re.fullmatch(_LABEL + _SEP, header, re.I) and (found := _price(f"{header} {cell}")):
                yield _Price(trim, *found, number, fees)


def _row(ref: Ref, year: int, price: _Price, notes: tuple[tuple[str, _Line], ...]) -> Row:
    variant = f"{year} Civic Sedan {price.trim}"
    price_ref = at(ref, f"{variant}, {price.label}, line {price.line}")
    fees = (*price.fees, *(note for mark, note in notes if not mark or mark in price.marks))
    return Row(
        key=f"{ref.url}#{year}-{price.trim.lower().replace(' ', '-')}",
        kind="guide",
        refs=(price_ref,),
        claims=(
            claim(price_ref, "year", year),
            claim(price_ref, "make", "Honda"),
            claim(price_ref, "model", "Civic Sedan"),
            claim(price_ref, "trim", price.trim),
            claim(price_ref, "msrp_usd", price.amount, "USD", price.label),
            *(
                claim(at(ref, f"{variant}, fee basis, line {n}"), "fee_basis", fee)
                for n, fee in dict.fromkeys(fees)
            ),
        ),
    )


def honda(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    """Return one published MSRP row per named trim on the supported model page."""
    if (
        q.vin
        or (q.make and q.make.casefold() != "honda")
        or (q.model and q.model.casefold() not in {"civic", "civic sedan"})
    ):
        return batch(ref, status="unsupported", reason="This page covers Civic Sedan model trims.")
    rows: dict[str, Row] = {}
    low, high = q.years or (None, None)
    for year, lines in _model_sections(markdown):
        if (low is not None and year < low) or (high is not None and year > high):
            continue
        notes = tuple(_model_fees(lines))
        for price in (*_card_prices(lines), *_table_prices(lines)):
            if q.trim and q.trim.casefold() != price.trim.casefold():
                continue
            row = _row(ref, year, price, notes)
            if prior := rows.get(row.key):
                row = row.model_copy(
                    update={
                        "refs": tuple(dict.fromkeys((*prior.refs, *row.refs))),
                        "claims": tuple(dict.fromkeys((*prior.claims, *row.claims))),
                    }
                )
            rows[row.key] = row
    consistent = tuple(
        row
        for row in rows.values()
        if len({c.value for c in row.claims if c.field == "msrp_usd"}) == 1
    )
    if len(consistent) != len(rows):
        return batch(
            ref,
            consistent,
            status="partial",
            reason="Conflicting published MSRPs for the same trim; that trim was omitted.",
        )
    if consistent:
        return batch(ref, consistent)
    return batch(ref, status="empty", reason="No matching year and trim with a labelled MSRP.")
