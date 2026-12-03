"""Visible item and location labels inside the shop's own purchase controls."""

import re
from collections.abc import Iterable, Iterator

from hearth.engine.extract.place.own import withhold_text
from hearth.engine.extract.place.own_words import OWN_PLACE, OWN_STORE, has_marker, place_runs
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node

# Exclude entire auxiliary cards before looking up even a familiar ID inside them.
_SECONDARY = re.compile(
    r"similar|sponsor|recommend|carousel|related"
    r"|customers[-_ ]also|frequently[-_ ]bought|buy-box-ad|soft-bundles|upsell|p13n",
    re.I,
)
_MARKERS = (
    "id",
    "class",
    "data-testid",
    "data-test",
    "data-automation-id",
    "data-feature-name",
    "aria-label",
)


_NEIGHBOR_HEADING = re.compile(
    r"(?:similar (?:items?|products?)|sponsored|related (?:items?|products?)|"
    r"customers (?:who|also)|frequently bought together|you (?:might|may) also like)\b",
    re.I,
)


def _neighbor_section(node: Node) -> bool:
    if node.tag not in {"section", "div", "li"}:
        return False
    # Some recommendation sections have only a heading, with no identifying class or ID.
    first = next(
        (child for child in node.children if child.tag != "#text" or child.text.strip()), None
    )
    return bool(
        first
        and first.tag in {"h2", "h3", "h4"}
        and _NEIGHBOR_HEADING.match(text_content(first).strip())
    )


def shown(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        if (
            node.tag
            in {
                "aside",
                "footer",
                "template",
                "script",
                "style",
                "noscript",
                "iframe",
                "input",
                "textarea",
                "select",
            }
            or node.frame_url
            or "hidden" in node.attrs
            or "contenteditable" in node.attrs
            or node.styles.get("visibility") in {"hidden", "collapse"}
            or node.styles.get("display") == "none"
            or node.styles.get("opacity") == "0"
            or _neighbor_section(node)
            or _SECONDARY.search(" ".join(node.attrs.get(k, "") for k in _MARKERS))
        ):
            continue
        if node.rect is not None:
            yield node
        stack.extend(reversed(node.children))


def label(node: Node) -> str:
    text = " ".join(" ".join(n.text for n in shown(node) if n.tag == "#text").split())
    # A punctuation mark following an inline date or countdown belongs to that sentence.
    return re.sub(r"\s+([.,;:!?])(?=\s|$)", r"\1", text)


def marked(nodes: Iterable[Node], key: str, *values: str) -> Iterator[Node]:
    return (n for n in nodes if n.attrs.get(key) in values)


_SKU_LABEL = re.compile(r"SKU\b\s*(?:number\b|no\b\.?)?\s*[:#]?\s*", re.I)
_SKU_VALUE = re.compile(_SKU_LABEL.pattern + r"([\w.-]+)", re.I)


def stated_sku(root: Node) -> str:
    """Read one labelled item number in the product heading's own section."""
    values: set[str] = set()
    active = False
    for node in shown(root):
        if node.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if active:
                break
            active = node.tag == "h1"
        if not active:
            continue
        if "sku" in node.attrs.get("itemprop", "").split():
            values.add(node.attrs.get("content") or label(node))
        elif any(
            _SKU_LABEL.match(c.text.strip())
            for child in node.children
            for c in ((child,) if child.tag == "#text" else child.children)
            if c.tag == "#text"
        ) and (match := _SKU_VALUE.fullmatch(label(node))):
            values.add(match[1])
    return next(iter(values)) if len(values) == 1 else ""


def _first(nodes: Iterable[Node]) -> str:
    return next((value for n in nodes if (value := label(n))), "")


def _amazon(nodes: tuple[Node, ...]) -> dict[str, str]:
    fields: dict[str, str] = {}
    # Prefer the primary buying column. A recommendation can have its own delivery widget.
    column = next(marked(nodes, "id", "rightCol", "desktop_buybox", "buybox"), None)
    purchase = tuple(shown(column)) if column else nodes
    boxes = tuple(
        marked(
            purchase,
            "id",
            "deliveryBlock_feature_div",
            "deliveryBlockMessage",
            "mir-layout-DELIVERY_BLOCK",
        )
    )
    for field, slot in (("Delivery", "PRIMARY"), ("Delivery option", "SECONDARY")):
        values = {
            text
            for box in boxes
            for region in marked(
                shown(box), "id", f"mir-layout-DELIVERY_BLOCK-slot-{slot}_DELIVERY_MESSAGE_LARGE"
            )
            if (text := label(region))
        }
        if len(values) == 1:
            fields[field] = values.pop()
    # Compact buy boxes sometimes expose only a day. Never fill it from another tile.
    if "Delivery" not in fields:
        compact = {label(box) for box in boxes} - {""}
        if len(compact) == 1:
            text = compact.pop()
            if re.fullmatch(r"today|tomorrow|heute|morgen|demain|aujourd['\u2019]hui", text, re.I):
                fields["Delivery"] = text
    first = _first(marked(nodes, "id", "glow-ingress-line1"))
    second = _first(marked(nodes, "id", "glow-ingress-line2"))
    if re.search(r"\d", first):
        fields["Location"] = first
    elif second and not re.search(r"update location|standort aktualisieren", second, re.I):
        fields["Location"] = (
            " ".join((first, second)).strip()
            if first.lower() in {"deliver to", "liefern an", "livrer à"}
            else second
        )
    ratings = next(marked(nodes, "id", "averageCustomerReviews"), None)
    review_nodes = tuple(shown(ratings)) if ratings else nodes
    for node in marked(review_nodes, "id", "acrPopover"):
        if text := node.attrs.get("title") or node.attrs.get("aria-label") or label(node):
            fields["Rating"] = text
            break
    for node in marked(review_nodes, "id", "acrCustomerReviewText"):
        count = re.search(
            r"([\d][\d.,\s]*?)\s+(?:global\s+)?"
            r"(reviews?|ratings?|(?:sterne)?bewertungen|kundenrezensionen|évaluations?|avis)\b",
            node.attrs.get("aria-label") or label(node),
            re.I,
        )
        if count:
            key = (
                "Reviews"
                if count[2].lower() in {"review", "reviews", "kundenrezensionen", "avis"}
                else "Ratings"
            )
            fields[key] = count[1]
            break
    return fields


def _walmart(nodes: tuple[Node, ...]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for box in marked(nodes, "data-testid", "ip-fulfillment-container-div"):
        for slot in ("Pickup", "Delivery", "Shipping"):
            value = _first(marked(shown(box), "id", f"fulfillment-{slot}-content"))
            if value and value != slot:
                fields.setdefault(slot, value)
    for region in marked(nodes, "data-testid", "reviews-and-ratings"):
        text = label(region)
        if rating := re.search(r"\b[0-5](?:\.\d+)? out of 5 stars\b", text, re.I):
            fields["Rating"] = rating[0]
        for count in re.finditer(r"\b([\d,]+) (ratings|reviews)\b", text, re.I):
            fields[count[2].title()] = count[1]
    location = _first(marked(nodes, "data-automation-id", "fulfillment-banner"))
    if value := location.removeprefix("How do you want your items?").strip():
        fields["Location"] = value
    return fields


def _target(nodes: tuple[Node, ...]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for box in marked(nodes, "aria-label", "Fulfillment"):
        for line in marked(shown(box), "data-test", "text-quill"):
            text = label(line)
            for field, prefix in (
                ("Location", r"Ship to\b"),
                ("Pickup", r"(?:Pick\s?up|Order pickup|Drive up)\b"),
                ("Delivery", r"(?:Arrives|Delivery|Get it)\b"),
            ):
                if re.match(prefix, text, re.I):
                    fields.setdefault(field, text)
            if re.match(r"pick\s?up at\b", text, re.I):
                fields.setdefault("Store", text)
    for region in marked(nodes, "data-test", "ratingFeedbackContainer"):
        for node in marked(shown(region), "data-test", "rating-stars"):
            if rating := re.search(
                r"(\d+(?:\.\d+)? out of \d+ stars)(?: with ([\d,]+) reviews?)?",
                node.attrs.get("aria-label", ""),
            ):
                fields["Rating"] = rating[1]
                if rating[2]:
                    fields["Reviews"] = rating[2]
    return fields


def _aliexpress(nodes: tuple[Node, ...]) -> dict[str, str]:
    # The item sidebar names the shipping component; slider cards repeat different dates.
    fields: dict[str, str] = {}
    for sidebar in nodes:
        if "pdp-body-top-right" not in sidebar.attrs.get("class", "").split():
            continue
        for box in shown(sidebar):
            if "dynamic-shipping" not in box.attrs.get("class", "").split():
                continue
            for line in shown(box):
                if "dynamic-shipping-line" in line.attrs.get("class", "").split():
                    text = label(line)
                    if text.startswith("Delivery:"):
                        fields.setdefault("Delivery", text)
                    elif text == "Free shipping":
                        fields.setdefault("Shipping", text)
    return fields


def _withheld(field: str, value: str) -> str:
    """A field without the reader's own place, should the page pass have missed one.

    Location and Store are the place a shop chose for the reader by what they are: a place
    left in one is replaced whole (engine/extract/place/own.py).
    """
    value = withhold_text(value)
    if field not in {"Location", "Store"} or has_marker(value) or not place_runs(value):
        return value
    return OWN_PLACE if field == "Location" else OWN_STORE


def location_line(root: Node, layout: str) -> str:
    nodes = tuple(shown(root))
    if layout == "target":
        line = _first(marked(nodes, "id", "zip-code-id-btn"))
    else:
        line = _shop_fields(nodes, layout).get("Location", "")
    return _withheld("Location", line) if line else ""


def _shop_fields(nodes: tuple[Node, ...], layout: str) -> dict[str, str]:
    if layout == "amazon":
        return _amazon(nodes)
    if layout == "walmart":
        return _walmart(nodes)
    if layout == "target":
        return _target(nodes)
    if layout in {"aliexpress", "aliexpress_us"}:
        return _aliexpress(nodes)
    if layout == "ebay":
        return {
            field: text
            for field, kind in (("Delivery", "delivery"), ("Pickup", "pickup"))
            for n in nodes
            if "ux-labels-values--" + kind in n.attrs.get("class", "").split()
            if (text := label(n))
        }
    return {}


def fulfillment_fields(root: Node, layout: str) -> dict[str, str]:
    nodes = tuple(shown(root))
    fields = _shop_fields(nodes, layout)
    if (
        layout == "target"
        and "Location" not in fields
        and (location := _first(marked(nodes, "id", "zip-code-id-btn")))
    ):
        fields["Location"] = location
    return {field: _withheld(field, value) for field, value in fields.items()}
