"""Public Tesla and Subaru promotion cards and their explicitly linked fine print."""

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Ref, Row
from hearth.offers.cars.guides._evidence import at, batch, claim
from hearth.offers.cars.manufacturers.terms import OfferKind, anchors, terms

_PACIFIC = ZoneInfo("America/Los_Angeles")
# Treat unfamiliar model/trim headings as boundaries. A word shared by two trims is not identity.
_MODELS = {
    "Tesla": "Model 3|Model Y|Model S|Model X|Cybertruck",
    "Subaru": "Solterra|Outback|Forester|Crosstrek|Ascent|Impreza|Legacy|WRX|BRZ"
    "|Uncharted|Trailseeker",
}
_TRIMS = {
    "Tesla": "Performance|Premium|Standard|Plaid|Long Range|Rear-Wheel Drive|All-Wheel Drive"
    "|Long Range All-Wheel Drive|Long Range Rear-Wheel Drive|Premium All-Wheel Drive"
    "|Premium Rear-Wheel Drive|Cyberbeast",
    "Subaru": "Base|Premium|Limited|Touring|Sport|Wilderness|Onyx Edition|Limited XT"
    "|Touring XT|Onyx Edition XT|Sport Touring|Premium Hybrid|Sport Hybrid|Limited Hybrid"
    "|Touring Hybrid|tS|GT|Limited XT Touring",
}
_ZIP = re.compile(
    r"\b(?:offers?\s+(?:close to|near|in|for)(?:\s+ZIP(?: code)?)?|ZIP(?: code)?)"
    r"\s*[:\u2013-]?\s*(\d{5})\b",
    re.I,
)
_MARK = re.compile(r"\[\^?(\d{1,2})\]|\(([0-9]{1,2})\)|[⁰¹²³⁴⁵⁶⁷⁸⁹]+|(?<=\w)\*{1,2}(?!\*)|[†‡]")
_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_DEFINITION = re.compile(
    r"^\s*(?:\[\^?(\d{1,2})\]:?|(?:Footnote\s+)?(\d{1,2})[.):](?=\s)|([⁰¹²³⁴⁵⁶⁷⁸⁹]+|\*{1,2}|[†‡])(?=\s))\s*(.+)$",
    re.I,
)
_SECTION = re.compile(
    r"^(?:financ(?:e|ing)|lease|leasing|cash)(?:\s+(?:offers?|deals?|incentives?|terms))?$",
    re.I,
)


@dataclass(frozen=True)
class _Vehicle:
    year: int | None
    model: str
    trim: str

    def label(self) -> str:
        return " ".join(str(part) for part in (self.year, self.model, self.trim) if part)


def _plain(line: str) -> str:
    # A price or ZIP in the destination of a link is not displayed evidence.
    line = re.sub(r"~~[^~]*~~", "", line)
    line = re.sub(r"\[(\^?\d{1,2})\]\([^)]*\)", r"[\1]", line)
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"https?://\S+", "", line)
    return line.replace("**", "").replace("__", "").strip()


def _marked(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(m[1] or m[2] or m[0].translate(_SUP) for m in _MARK.finditer(text)))


def _notes(lines: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    body: list[str] = []
    notes: dict[str, list[str]] = {}
    current = ""
    for line in lines:
        if (match := _DEFINITION.match(line)) and (
            match[3] not in {"*", "**"} or any(match[3] in _marked(_plain(part)) for part in body)
        ):
            current = (match[1] or match[2] or match[3]).translate(_SUP)
            notes.setdefault(current, []).append(_plain(match[4]))
            body.append("#")  # fine print ends the current card
        elif (
            current
            and line
            and not line.startswith("#")
            and (line[0].isspace() or not _SECTION.fullmatch(line))
        ):
            notes[current][-1] += " " + _plain(line)
        else:
            current = ""
            body.append(line)
    return body, notes


def _vehicle(make: str, text: str) -> _Vehicle | None:
    # Exact labels avoid attributing a finance headline to a neighboring or longer trim.
    label = _MARK.sub("", text).strip(" \t:-\u2013—")
    label = re.sub(r"\s+(?:(?:finance|lease|cash)\s+)?offers?$", "", label, flags=re.I)
    m = re.fullmatch(
        rf"(?:new\s+)?(?:(\d{{4}})\s+)?(?:{make}\s+)?({_MODELS[make]})"
        rf"(?:\s+({_TRIMS[make]}))?",
        label,
        re.I,
    )
    return _Vehicle(int(m[1]) if m[1] else None, m[2], m[3] or "") if m else None


def _matches(q: CarQuery, car: _Vehicle) -> bool:
    return (
        (not q.model or car.model.casefold() == q.model.casefold())
        and (not q.trim or car.trim.casefold() == q.trim.casefold())
        and (
            not q.years
            or (car.year is not None and (q.years[0] or 0) <= car.year <= (q.years[1] or 9999))
        )
    )


def _model_lead(make: str, text: str) -> bool:
    return bool(re.match(rf"^(?:new )?(?:\d{{4}} )?(?:{make} )?(?:{_MODELS[make]})\b", text, re.I))


def _subject(make: str, text: str) -> tuple[_Vehicle | None, str, str]:
    parts = re.split(r"\s*[:|—]\s*|\s+-\s+", text, maxsplit=1)
    if car := _vehicle(make, parts[0]):
        return car, parts[0], parts[1] if len(parts) > 1 else ""
    # A complete variant can also be the grammatical subject of an inline promotion.
    if (
        any(anchors(text))
        and (m := re.search(r"\b(?:on|for) (?:the )?(.+?)[.!]?$", text, re.I))
        and (car := _vehicle(make, m[1]))
    ):
        return car, m[1], text
    return None, parts[0], ""


def _preamble(make: str, lines: list[str]) -> list[str]:
    result: list[str] = []
    for line in lines:
        text = _plain(line).lstrip("#").strip()
        if _model_lead(make, text) or _subject(make, text)[0]:
            break
        result.append(text)
    return result


def _cards(make: str, lines: list[str]) -> Iterator[tuple[_Vehicle, str, list[str]]]:
    current: _Vehicle | None = None
    entries: list[str] = []
    marker = ""
    for line in [*lines, "#"]:
        heading = line.lstrip().startswith("#")
        text = _plain(line).lstrip("#").strip()
        vehicle, title, inline = _subject(make, text)
        if current and re.fullmatch(_TRIMS[make], title, re.I):
            vehicle = _Vehicle(current.year, current.model, title)
        boundary = _model_lead(make, text) or (
            heading and not _SECTION.fullmatch(text) and not list(anchors(text))
        )
        if vehicle or boundary:
            if current and entries:
                yield current, marker, entries
            current, entries = vehicle, [inline] if inline else []
            marker = " ".join(m[0] for m in _MARK.finditer(title))
        elif current and text:
            entries.append(text)


def _blocks(entries: list[str]) -> Iterator[tuple[OfferKind, str]]:
    block: list[str] = []
    kind: OfferKind | None = None
    for text in [*entries, ""]:
        kinds = {k for k, _ in anchors(text)}
        if kind and (kinds or not text or _SECTION.fullmatch(text)):
            yield kind, " ".join(block)
            block, kind = [], None
        if len(kinds) > 1:
            block = []
            continue
        if kinds:
            kind = kinds.pop()
        block.append(text)


def _applies(make: str, car: _Vehicle, note: str) -> bool:
    if re.search(
        r"\b(?:expired|discontinued|no longer available|exclud(?:es|ing)|except for)\b", note, re.I
    ):
        return False
    for m in re.finditer(rf"\b({_MODELS[make]})\b", note, re.I):
        if m[1].lower() != car.model.lower():
            return False
        suffix = note[m.end() :].lstrip()
        trim = re.match(
            rf"({'|'.join(sorted(_TRIMS[make].split('|'), key=len, reverse=True))})\b", suffix, re.I
        )
        if trim and trim[1].lower() != car.trim.lower():
            return False
        tail = (suffix[trim.end() :] if trim else suffix).strip()
        if (
            tail
            and re.match(r"\w", tail)
            and not re.match(
                r"(?:only|vehicles?|models?|with|when|orders?|financ(?:e|ing)|are|is|at|for|must)\b",
                tail,
                re.I,
            )
        ):
            return False
        year = re.search(r"(\d{4})\s+$", note[: m.start()])
        if year and int(year[1]) != car.year:
            return False
    return True


def _offer_facts(
    ref: Ref,
    make: str,
    car: _Vehicle,
    kind: OfferKind,
    block: str,
    notes: dict[str, list[str]],
) -> list[Claim]:
    markers = _marked(block)
    if (notes and not markers) or len(markers) > 1:
        return []
    sources = [(block, ref)]
    if markers:
        candidates = notes.get(markers[0], [])
        if len(candidates) != 1:
            return []
        sources.append((candidates[0], at(ref, f"{ref.locator}, footnote {markers[0]}")))
    content = " ".join(part for part, _ in sources)
    if not _applies(make, car, content) or (
        kind == "lease" and not re.search(r"\bleas(?:e|ing)\b", content, re.I)
    ):
        return []
    today = ref.read_at.astimezone(_PACIFIC).date()
    facts: list[Claim] = []
    for part, source in sources:
        extracted = terms(part, source, today, subject=car.label())
        if extracted is None or any(k != kind for k, _ in anchors(part)):
            return []
        facts.extend(extracted)
        facts.extend(claim(source, "zip", code) for code in _ZIP.findall(part))
    # Different rates, terms or minimums cannot describe a single unqualified promotion.
    fields = {c.field for c in facts} - {"eligibility", "credit_tier"}
    if any(len({c.value for c in facts if c.field == f}) > 1 for f in fields):
        return []
    return list(dict.fromkeys(facts))


def _rows(
    q: CarQuery,
    ref: Ref,
    make: str,
    body: list[str],
    notes: dict[str, list[str]],
    preamble: list[str],
) -> Iterator[Row]:
    preface = " ".join(preamble)
    common = terms(
        preface, at(ref, "offer page conditions"), ref.read_at.astimezone(_PACIFIC).date()
    )
    if common is None:
        return
    common = [
        c
        for c in common
        if c.field in {"expires_on", "effective_from", "orders_from", "credit_tier", "eligibility"}
    ]
    page_zips = set(_ZIP.findall(" ".join(preamble)))
    for car, marker, entries in _cards(make, body):
        if not _matches(q, car):
            continue
        for kind, block in _blocks(entries):
            source = at(ref, f"{car.label()}, {kind} offer")
            facts = _offer_facts(source, make, car, kind, f"{marker} {block}", notes)
            origins = page_zips | {str(c.value) for c in facts if c.field == "zip"}
            zip_code = next(iter(origins)) if len(origins) == 1 else ""
            if (
                not facts
                or len(origins) > 1
                or (make == "Subaru" and not zip_code)
                or (q.zip and q.zip != zip_code)
            ):
                continue
            facts.extend(common)
            scope = [
                claim(source, "make", make),
                claim(source, "model", car.model),
                claim(source, "offer_type", kind),
            ]
            if car.trim:
                scope.append(claim(source, "trim", car.trim))
            if car.year:
                scope.append(claim(source, "year", car.year))
            if zip_code and not any(c.field == "zip" for c in facts):
                scope.append(claim(at(ref, f"Offers for ZIP {zip_code}"), "zip", zip_code))
            claims = tuple(scope + facts)
            refs = tuple(dict.fromkeys(r for c in claims for r in c.refs))
            identity = str(tuple((c.field, c.value, c.qualifier) for c in claims))
            key = hashlib.sha256(identity.encode()).hexdigest()[:20]
            yield Row(key=f"{ref.url}#{key}", kind="offer", refs=refs, claims=claims)


def _parse(q: CarQuery, ref: Ref, markdown: str, make: str) -> Batch:
    if q.make and q.make.casefold() != make.casefold():
        return batch(
            ref, status="partial", reason="Requested make does not match the offer publisher."
        )
    body, notes = _notes(markdown.splitlines())
    preamble = _preamble(make, body)
    rows = tuple(dict.fromkeys(_rows(q, ref, make, body, notes, preamble)))
    if not rows:
        reason = "No current terms verified for the requested configuration."
        if q.zip or make == "Subaru":
            displayed = sorted(set(_ZIP.findall(" ".join(preamble))))
            reason = "No current matching model, trim and ZIP offer verified."
            if displayed:
                reason += " Displayed ZIP: " + ", ".join(displayed) + "."
        return batch(ref, status="partial", reason=reason)
    return batch(ref, rows)


def tesla(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    return _parse(q, ref, markdown, "Tesla")


def subaru(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    return _parse(q, ref, markdown, "Subaru")
