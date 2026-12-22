"""Evidence that a public page has reserved space for content it has yet to show."""

import json
import re
from collections.abc import Iterator

from hearth.engine.detect.verdict import LOADING_TEXT
from hearth.engine.snapshot.page import Node
from hearth.output.warning_text import INCOMPLETE

__all__ = [
    "AWAITING_DATA",
    "EMPTY_RESULT",
    "INCOMPLETE",
    "MARGIN",
    "PENDING_MAIN",
    "missing_content",
    "promises_text",
    "visible",
]

# A read that ended while its empty result was still waiting for the page's own data request.
AWAITING_DATA = INCOMPLETE + "data requested by the page was still loading when the time ran out"
# A standalone empty result is provisional while the main frame is receiving its data.
EMPTY_RESULT = (
    r"^[ \t]*(?:no (?:[\w-]+ ){0,3}(?:data|rows|results|records|items|matches) "
    r"(?:available|found|to (?:show|display))|nothing (?:available|scheduled|found|"
    r"to (?:show|display))(?: yet)?)[.!]?[ \t]*$"
)
# Compare explicit in-progress wording, including the rental search's zero partners.
# A bare zero results counter is also a real empty result and is not evidence of loading.
_RESULT_LOADING = (
    r"^(?:(?:searching|looking) for (?:results|matches|flights|hotels|offers)"
    r"|finding (?:train times|flights|results|offers)"
    r"|comparing and sorting matches from 0 partners?)(?:$|[.…,:])"
)
_SKELETON = r"(?:^|[-_ ])(?:skeleton|shimmer)(?:$|[-_ ])"
_EMPTY = (
    r"\b(?:no (?:matching )?(?:results|matches|items) (?:found|available)|try another search)\b"
)
_LIST = r"\b(?:results?|matches|items|listings)\b"
_PRICE = r"(?:^|[-_ ])(?:product[-_ ]?(?:detail[-_ ]?)?price|current[-_ ]price)(?:$|[-_ ])"
_PRICE_TEXT = r"(?:[$€£¥]\s*\d|\d\s*(?:USD|GBP|EUR)\b)"
_TIME_TEXT = r"\b\d{1,2}:[0-5]\d\b|\b\d{1,2}\s*(?:am|pm)\b"
_MARGIN_TAGS = {"aside", "footer", "header", "nav"}
_MARGIN_ROLES = {"navigation", "banner", "contentinfo", "complementary"}
_SCOPE = _MARGIN_TAGS | {"head", "script", "style", "template", "noscript", "svg"}
_CHROME = _MARGIN_ROLES | {"dialog", "alertdialog"}
# The page's margins hold its furniture, not its own content: a progress bar in one of them is
# not what the main content waits for (settle.py).
MARGIN = ",".join(sorted(_MARGIN_TAGS) + [f'[role="{x}"]' for x in sorted(_MARGIN_ROLES)])
_SLOT_ATTRS = ("id", "class", "data-test", "data-testid", "data-module-type")


_COUNT = re.compile(r"(?:\(|\[)\s*(\d[\d,]*)\s*(?:\)|\])(?=\s|$)")
_COLLECTION = r"(?:reviews|comments|answers|questions|items|results|entries)"
_AFTER_COLLECTION = re.compile(
    rf"\b{_COLLECTION}\s*[:\u2013\u2014-]?\s*(\d[\d,]*|zero|none)\b", re.I
)
_BEFORE_COLLECTION = re.compile(rf"\b(\d[\d,]*|no|zero)\s+(?:[\w-]+\s+)?{_COLLECTION}\b", re.I)


def promises_text(name: str) -> bool:
    # A section marked empty promises no body; mixed counts may still include content.
    counts = (
        _COUNT.findall(name) + _AFTER_COLLECTION.findall(name) + _BEFORE_COLLECTION.findall(name)
    )
    return not counts or any(
        value.casefold().strip("0,") not in {"", "zero", "no", "none"} for value in counts
    )


def visible(root: Node) -> Iterator[Node]:
    """Drawn nodes in DOM order, skipping chrome and hidden subtrees."""
    pending = [root]
    while pending:
        node = pending.pop()
        attrs, styles = node.attrs, node.styles
        if (
            node.tag in _SCOPE
            or (attrs and (attrs.get("role") in _CHROME or "hidden" in attrs))
            or (
                styles
                and (
                    styles.get("visibility") in {"hidden", "collapse"}
                    or styles.get("display") == "none"
                    or styles.get("opacity") == "0"
                )
            )
        ):
            continue
        if node.rect is not None:
            yield node
        if node.children:
            pending.extend(node.children[::-1])


def _slot(node: Node) -> str | None:
    if not (attrs := node.attrs):  # only the tag can then name a slot
        return "times absent" if node.tag == "time" else None
    item = attrs.get("itemprop", "").lower().split()
    marker = " ".join(attrs.get(key, "") for key in _SLOT_ATTRS)
    if "price" in item or re.search(_PRICE, marker, re.I):
        return "prices absent"
    if node.tag == "time" or any(
        k in item for k in ("openinghours", "opens", "closes", "startdate", "departuretime")
    ):
        return "times absent"
    if (
        (node.tag in {"ul", "ol"} or attrs.get("role") in {"list", "grid", "feed"})
        and (attrs.get("aria-live") or attrs.get("aria-busy") == "true")
        and re.search(_LIST, attrs.get("aria-label", ""), re.I)
    ):
        return "the list has not loaded"
    return None


def missing_content(root: Node, reading: str) -> str | None:
    nodes = tuple(visible(root))
    main = next((n for n in nodes if n.tag == "main" or n.attrs.get("role") == "main"), None)
    if main is not None:
        nodes = tuple(visible(main))
    text = " ".join(reading.split())
    short = len(text) < 500
    for node in nodes:
        if node.tag != "#text":
            continue
        value = " ".join(node.text.split())
        if len(value) <= 130 and re.match(_RESULT_LOADING, value, re.I):
            return "results are still loading"
        if short and re.fullmatch(LOADING_TEXT, value, re.I):
            return "main content is still loading"
    explicit_empty = re.search(_EMPTY, text, re.I) is not None
    # An empty optional slot can coexist with working result rows or an absent offer.
    # Warn about a whole missing field only when there is no displayed value of that kind.
    present = {
        "the list has not loaded": explicit_empty,
        "prices absent": re.search(_PRICE_TEXT, text, re.I) is not None,
        "times absent": re.search(_TIME_TEXT, text, re.I) is not None,
    }
    for node in nodes:
        if (
            short
            and node.attrs
            and (
                re.search(_SKELETON, node.attrs.get("class", ""), re.I)
                or (node is main and node.attrs.get("aria-busy") == "true")
            )
        ):
            return "main content is still loading"
        reason = _slot(node)
        if (
            reason
            and not present[reason]
            and not any(n.text.strip() for n in visible(node))
            and not (node.attrs.get("content") or node.attrs.get("datetime"))
        ):
            return reason
    return None


# A cheap DOM sample shares the slot and progress predicates with the snapshot check.
# It is used only to hold the existing settle window. The snapshot decides the warning.
PENDING_MAIN = r"""(root, shown, ownLength) => {
    if (!root) return false;
    const ignored = __IGNORE__;
    const candidates = root.querySelectorAll(
        'p,[role="status"],[aria-live],[class*="skeleton" i],[class*="shimmer" i],'
        + 'table[aria-rowcount],[role="grid"][aria-rowcount],[role="table"][aria-rowcount],'
        + '[itemprop],time,[data-module-type*="price" i],'
        + '[data-test*="price" i],[data-testid*="price" i],[id*="price" i]'
    );
    const short = ownLength(root, 500) < 500;
    const progress = new RegExp(__RESULT__, 'i');
    if (short && [...root.querySelectorAll('div,span')].some(element =>
        !element.childElementCount && new RegExp(__LOADING__, 'i').test(element.textContent.trim())
        && !element.closest(ignored) && shown(element) && element.getClientRects().length)) {
        return true;
    }
    const textInScope = root.innerText || '';
    const empty = new RegExp(__EMPTY__, 'i').test(textInScope);
    const hasPrice = new RegExp(__PRICE_TEXT__, 'i').test(textInScope);
    const hasTime = new RegExp(__TIME_TEXT__, 'i').test(textInScope);
    return [...candidates].some(element => {
        if (element.closest(ignored) || !shown(element) || !element.getClientRects().length)
            return false;
        const text = (element.innerText || '').replace(/\s+/g, ' ').trim();
        if (text.length <= 130 && progress.test(text)) return true;
        const declaredRows = Number(element.getAttribute('aria-rowcount'));
        if (!empty && declaredRows > 1
            && ![...element.querySelectorAll('td,[role="cell"],[role="gridcell"]')]
                .some(cell => shown(cell) && /[\p{L}\p{N}]/u.test(cell.innerText))) return true;
        if (short && new RegExp(__SKELETON__, 'i').test(element.getAttribute('class') || ''))
            return true;
        if (text || element.hasAttribute('content') || element.hasAttribute('datetime'))
            return false;
        if (!hasTime && element.matches('time,[itemprop~="openingHours"],'
            + '[itemprop~="opens"],[itemprop~="closes"],[itemprop~="departureTime"],'
            + '[itemprop~="startDate"]')) return true;
        const marks = __ATTRS__.map(key => element.getAttribute(key) || '').join(' ');
        return (!hasPrice && (element.matches('[itemprop~="price"]')
                    || new RegExp(__PRICE__, 'i').test(marks)))
            || (!empty && element.matches('ul,ol,[role="list"],[role="grid"],[role="feed"]')
                && element.matches('[aria-live],[aria-busy="true"]')
                && new RegExp(__LIST__, 'i').test(element.getAttribute('aria-label') || ''));
    });
}"""
for _key, _value in {
    "IGNORE": ",".join(sorted(_SCOPE) + [f'[role="{x}"]' for x in sorted(_CHROME)]),
    "RESULT": _RESULT_LOADING,
    "SKELETON": _SKELETON,
    "EMPTY": _EMPTY,
    "ATTRS": _SLOT_ATTRS,
    "PRICE": _PRICE,
    "PRICE_TEXT": _PRICE_TEXT,
    "TIME_TEXT": _TIME_TEXT,
    "LIST": _LIST,
    "LOADING": LOADING_TEXT,
}.items():
    PENDING_MAIN = PENDING_MAIN.replace(f"__{_key}__", json.dumps(_value))
