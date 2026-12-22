"""Bound short numeric values to the adjacent Markdown that identifies them."""

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from itertools import pairwise

from hearth.answers.passages.blocks import Block, Heading, assemble, is_list_item
from hearth.answers.passages.labelled import _record, _same_scope
from hearth.reply_memo import per_reply_by_identity
from hearth.text.match_text import compatible

_LABEL = re.compile(r"(?:\*\*([^\n*]{2,95})\*\*:?|([^\n.!?]{2,95}):)")
_BARE_LABEL = re.compile(r"[^\W_][\w /&()'-]{1,72}")
_VALUE = re.compile(r"^(?:[+\u2212-]?\s*[$€£¥]?\s*\d|n/a\b|not available\b)", re.I)
_MEASURE = re.compile(
    r"^(?:[$€£¥]\s*\d|[+\u2212-]?[\d,.]+\s*(?:%|"
    r"(?:thousand|million|billion|trillion|bytes?|[KMGT]i?B|users?|shares?|miles?|km)\b))",
    re.I,
)
_PRICE = re.compile(
    r"^(?:(?:US|CA|AU)?[$€£¥]\s*\d|free (?:forever|for everyone)|contact sales\b)", re.I
)
_UNIT = re.compile(
    r"^(?:per\b|/(?:[ \t]|mo\b|month\b|year\b)|(?:user|seat)\s*/|billed\b|"
    r"\[x\] billed\b|monthly\b|annually\b|yearly\b|free\s+forever\b|"
    r"(?:million|billion|trillion|thousand|percent|USD|EUR|GBP)\b)",
    re.I,
)
_STANDALONE_UNIT = re.compile(
    r"(?:%|ms|s|km/h|m/s|kg|kWh|[KMGT]i?B|bps|[kMg]bps|"
    r"(?:milli|micro)?seconds?|minutes?|hours?|requests/s|kg CO2e)",
    re.I,
)
_RANGE_JOIN = re.compile(r"(?:[-\u2013\u2014▼▲]|to|through)")
_CAPTION = re.compile(r"(?:\*\*|_)?(?:figure|fig\.?|chart|exhibit)\s+\d+[\w.]*\b", re.I)
_DIAGRAM = "Diagram text:"
_PRICING = re.compile(r"\b(?:price[sd]?|pricing|costs?)\b", re.I)
_PLAN = re.compile(r"\b(?:plans?|tiers?|subscriptions?|seat|billed|billing)\b", re.I)
_PLAN_DETAILS = re.compile(
    r"\b(?:features?|limits?|storage|bandwidth|eligibility|cancellation|refunds?)\b", re.I
)
_PRICE_DETAIL = re.compile(r"^(?:total (?:of )?[$€£¥]|\\?\+\s+\w)", re.I)
_BILLING = re.compile(r"(?:month|year|annually|billing|/mo\b|/yr\b|per (?:user|seat))", re.I)
_CARD_LABEL = re.compile(r"(?:(#{1,6}) +)?([A-Z][\w +&/-]{1,44})")
_BADGE = re.compile(r"(?:most )?popular|recommended|best value", re.I)
_PERCENT = re.compile(r"^\d+(?:\.\d+)?%$")


def _plain(block: Block) -> str:
    return block.text.replace("**", "").strip()


def _label(block: Block) -> str:
    if block.kind != "prose" or is_list_item(block.text):
        return ""
    if match := _LABEL.fullmatch(block.text):
        label = match[1] or match[2]
        if re.match(r"(?:\d+[- ](?=[a-z])|[a-z])", label, re.I) and not (
            compatible(label).casefold().startswith(("n/a", "not available")) or _UNIT.match(label)
        ):
            return label
    return ""


def _bare_label(block: Block) -> str:
    text = block.text.strip()
    if (
        block.kind == "prose"
        and block.words <= 7
        and _BARE_LABEL.fullmatch(text)
        and any(c.isalpha() for c in text)
        and not is_list_item(text)
    ):
        return text
    return ""


def _near(page: Sequence[Block], i: int, offset: int) -> str:
    j = i + offset
    if j < len(page) and _same_scope(page[i], page[j]) and len(page[j].text) <= 160:
        return _plain(page[j])
    return ""


def _numeric(page: Sequence[Block], i: int) -> int:
    value = _near(page, i, 1)
    if not value or not _VALUE.match(value):
        return 0
    # Market ranges can put the direction indicator and each endpoint in their own blocks.
    count = 2
    if _RANGE_JOIN.fullmatch(_near(page, i, 2)) and _VALUE.match(_near(page, i, 3)):
        count = 4
    return count + _has_unit(_near(page, i, count))


def _has_unit(line: str) -> bool:
    return bool(_UNIT.match(line) or _STANDALONE_UNIT.fullmatch(line))


def _caption(page: Sequence[Block], i: int) -> int:
    text = page[i].text
    following = _near(page, i, 1)
    if _CAPTION.match(text) and (
        following.startswith(_DIAGRAM)
        or (
            i + 1 < len(page)
            and _same_scope(page[i], page[i + 1])
            and page[i + 1].text.startswith(_DIAGRAM)
        )
    ):
        return 2
    if text.startswith(_DIAGRAM) and _CAPTION.match(following):
        return 2
    return 0


def bindings(page: Sequence[Block]) -> dict[int, tuple[int, ...]]:
    """Keep labels, ranges and figure captions in the same ranked unit. Do not change it."""
    return _bindings(tuple(page))


@per_reply_by_identity
def _bindings(page: tuple[Block, ...]) -> dict[int, tuple[int, ...]]:
    result = {}
    i = 0
    while i + 1 < len(page):
        label = _label(page[i]) or (
            _bare_label(page[i]) if _MEASURE.match(_near(page, i, 1)) else ""
        )
        count = _numeric(page, i) if label else 0
        count = count or _caption(page, i)
        if count:
            result[i] = tuple(range(i, i + count))
        i += count or 1
    return result


def numeric_records(page: Sequence[Block]) -> Iterator[tuple[str, Block]]:
    for i, indices in bindings(page).items():
        if label := _label(page[i]) or _bare_label(page[i]):
            yield label, _record(page[i], [page[j] for j in indices])
    for i, block in enumerate(page):
        if (
            block.kind == "prose"
            and block.path
            and (not i or page[i - 1].path != block.path)
            and len(block.text) <= 100
            and _MEASURE.match(_plain(block))
        ):
            end = i + 1 + _has_unit(_near(page, i, 1))
            yield block.path[-1].title, _record(block, page[i:end])


def _price_lines(page: Sequence[Block], i: int) -> int:
    value = _plain(page[i])
    if _PRICE.match(value):
        end = 1
    elif value in {"$", "€", "£", "¥"} and _VALUE.match(_near(page, i, 1)):
        end = 2
    else:
        return 0
    # Preserve the displayed regular price when a sale price appears alongside it.
    if _near(page, i, end).startswith("~~") and _PRICE.search(
        re.sub(r"^~~(?:Regular price )?", "", _near(page, i, end), flags=re.I)
    ):
        end += 1
    if _UNIT.match(_near(page, i, end)):
        end += 1
    if _PRICE_DETAIL.match(_near(page, i, end)):
        end += 1
    return end


def _heading_cards(page: Sequence[Block]) -> Iterator[tuple[tuple[Heading, ...], str, Block]]:
    for i, block in enumerate(page):
        if not block.path or block.kind != "prose" or (i and page[i - 1].path == block.path):
            continue
        for j in range(i, min(i + 4, len(page))):
            child = page[j]
            if not _same_scope(block, child) or len(child.text) > 230 or is_list_item(child.text):
                break
            if n := _price_lines(page, j):
                yield block.path[:-1], block.path[-1].title, _record(block, page[i : j + n])
                break


def _plain_cards(
    page: Sequence[Block], price_lead: int
) -> Iterator[tuple[tuple[Heading, ...], str, Block]]:
    for i, block in enumerate(page[:-2]):
        label = _CARD_LABEL.fullmatch(_plain(block))
        if (
            block.kind != "prose"
            or not label
            or len(label[2].split()) > 5
            or _BADGE.fullmatch(label[2])
        ):
            continue
        # An explicitly indented heading can be followed by a one-sentence description.
        next_text = _near(page, i, 1)
        at = i + (2 if _BADGE.fullmatch(next_text) or (label[1] and next_text.endswith(".")) else 1)
        while _near(page, i, at - i):
            if n := _price_lines(page, at):
                yield block.path, label[2], _record(block, page[i : at + n])
                break
            if (
                at - i >= price_lead
                or is_list_item(page[at].text)
                or (_BADGE.fullmatch(_plain(page[at])) and at == i + 1)
            ):
                break
            at += 1


def _column_cards(page: Sequence[Block], query: str) -> Iterator[Block]:
    """Keep an original column-major card span together when the names are all requested."""
    words = set(re.findall(r"[^\W_]+", query.casefold()))
    for i, block in enumerate(page):
        if block.kind != "prose" or not _PLAN.search(block.text) or block.words > 5:
            continue
        j = i + 1
        while _CARD_LABEL.fullmatch(_near(page, i, j - i)):
            j += 1
        labels = page[i + 1 : j]
        if not (2 <= len(labels) <= 6):
            continue
        named = [b for b in labels if set(compatible(_plain(b)).casefold().split()) <= words]
        if len(named) < 2 or named != list(labels[: len(named)]):
            continue
        prices = 0
        for k in range(j, min(j + len(labels) * 4, len(page))):
            if not _near(page, i, k - i) or is_list_item(page[k].text):
                break
            if _PRICE.match(_plain(page[k])) and _BILLING.search(page[k].text):
                prices += 1
                if prices == len(named):
                    end = k + 1 + bool(_PRICE_DETAIL.match(_near(page, k, 1)))
                    yield _record(block, page[i:end])
                    break


def plan_cards(
    page: Sequence[Block], query: str, limit: int, *, price_lead: int = 1
) -> tuple[Block, ...]:
    if not (_PRICING.search(query) and _PLAN.search(query)) or _PLAN_DETAILS.search(query):
        return ()
    for card in _column_cards(page, query):
        if len(assemble((card,))[0]) <= limit:
            return (card,)
    cohorts: dict[tuple[Heading, ...], dict[str, Block]] = defaultdict(dict)
    for scope, label, record in (*_heading_cards(page), *_plain_cards(page, price_lead)):
        cohorts[scope].setdefault(compatible(label).casefold(), record)
    phrased = " " + " ".join(re.findall(r"[^\W_]+", query.casefold())) + " "

    def score(cohort: dict[str, Block]) -> tuple[int, int]:
        named = sum(
            " " + " ".join(re.findall(r"[^\W_]+", label)) + " " in phrased for label in cohort
        )
        return named, len(cohort)

    for cohort in sorted(cohorts.values(), key=score, reverse=True):
        # A recurring layout and a stated billing unit distinguish cards from milestones,
        # quotes and a single monthly billing example elsewhere on the page.
        if len(cohort) >= 2 and sum(bool(_BILLING.search(b.text)) for b in cohort.values()) >= 2:
            chosen = tuple(sorted(cohort.values(), key=lambda b: b.start))
            if price_lead > 1:
                named = tuple(
                    b
                    for label, b in cohort.items()
                    if " " + " ".join(re.findall(r"[^\W_]+", label)) + " " in phrased
                )
                if named:
                    chosen = tuple(sorted(named, key=lambda b: b.start))
            if len(assemble(chosen)[0]) <= limit:
                return chosen
    return ()


def diagram_facts(page: Sequence[Block], phrased: str, limit: int) -> tuple[Block, ...]:
    """A chart with multiple requested value labels can outrank incidental table rows."""
    options = []
    fact_units = bindings(page)
    captions = {indices[-1]: indices[0] for indices in fact_units.values()}
    for i, block in enumerate(page):
        if block.kind != "prose" or not block.text.startswith(_DIAGRAM):
            continue
        parts = block.text.split(" · ")
        labels = [
            " " + " ".join(re.findall(r"[^\W_]+", compatible(label).casefold())) + " "
            for label, value in pairwise(parts)
            if _PERCENT.fullmatch(value.strip())
        ]
        matches = {label for label in labels if label.strip() and label in phrased}
        if len(matches) >= 2:
            first = captions.get(i, i)
            end = fact_units.get(i, (i,))[-1]
            record = _record(page[first], page[first : end + 1])
            if len(assemble((record,))[0]) <= limit:
                options.append((len(matches), record))
    return (max(options, key=lambda option: option[0])[1],) if options else ()
