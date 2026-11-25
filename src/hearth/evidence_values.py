"""Compare explicitly labelled values for a single attribute of the question.

These are citations, not a vote for truth. Do not infer a unit, a date from a news
dateline, or a district from mere proximity to a city.
"""

import calendar
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date

from hearth.result_copies import page_key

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
        return Target(_RELEASE, _DATE, dated=True)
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


def _publisher(host: str) -> str:
    parts = host.split(".")
    count = (
        3
        if len(parts) >= 3
        and parts[-2] in {"co", "com", "ac", "gov", "org"}
        and len(parts[-1]) == 2
        else 2
    )
    return ".".join(parts[-count:])


def independent(claims: Iterable[Citation]) -> dict[str, list[Citation]]:
    """Collapse a publisher and verbatim wire passages around the same value."""
    groups: dict[str, list[Citation]] = defaultdict(list)
    hosts: dict[str, set[str]] = defaultdict(set)
    phrases: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for claim in claims:
        publisher = _publisher(claim.host)
        tokens = re.findall(r"\w+", claim.context.casefold())
        quotes = {tuple(tokens[i : i + 10]) for i in range(len(tokens) - 9)}
        if publisher not in hosts[claim.value] and not phrases[claim.value].intersection(quotes):
            groups[claim.value].append(claim)
        hosts[claim.value].add(publisher)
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


def difference(claims: Iterable[Citation], question: str) -> str:
    cited = list(claims)
    grouped = independent(cited)
    if (
        len(grouped) < 2
        or len({_publisher(c.host) for group in grouped.values() for c in group}) < 2
    ):
        return _inconsistent_weight(cited, question)
    parts = []
    label_page = any(c.snippet for group in grouped.values() for c in group)
    for value, group in sorted(grouped.items(), key=lambda item: -len(item[1]))[:3]:
        refs = ", ".join(c.reference(label_page=label_page) for c in group)
        official = next((c.host for c in group if re.search(r"\.gov(?:\.[a-z]{2})?$", c.host)), "")
        named = next(
            (c.host for c in group if _publisher(c.host) in question.casefold().split()), ""
        )
        origin = (
            f", government source {official}"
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
        "Sources differ — "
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
