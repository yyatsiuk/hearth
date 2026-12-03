"""Bounded shopping cards. Each link and all its facts come from one result tile."""

from urllib.parse import urljoin, urlsplit

from hearth.config.connected_browser.catalog import product_target
from hearth.engine.extract.product.fulfillment import label, location_line, shown
from hearth.engine.extract.product.price import money, split_price
from hearth.engine.extract.product.reading import literal
from hearth.engine.extract.result_cards import rating_label
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node

_CARD = {
    "amazon": ("data-component-type", {"s-search-result"}),
    "walmart": ("data-testid", {"item-stack-product-card", "list-view", "grid-view"}),
    "target": (
        "data-test",
        {"@web/site-top-of-funnel/ProductCardWrapper", "product-card", "product-grid-card"},
    ),
}
_MAX_CARDS = 10


def _is_card(node: Node, layout: str) -> bool:
    key, values = _CARD[layout]
    return node.attrs.get(key) in values or (
        layout == "walmart" and node.attrs.get("data-item-id") is not None
    )


def _product_link(href: str, origin: str, layout: str) -> str | None:
    try:
        url = urlsplit(urljoin(origin + "/", href))
    except ValueError:
        return None
    if origin != f"{url.scheme}://{url.netloc}":
        return None
    return product_target(origin, layout, origin + url.path)


def _card(card: Node, origin: str, layout: str) -> tuple[str, str] | None:
    nodes = tuple(shown(card))
    # Some layouts wrap several products. Never pair a price with an ambiguous item.
    if any(_is_card(node, layout) for node in nodes if node is not card):
        return None
    links: dict[str, str] = {}
    for node in nodes:
        if node.tag == "a" and (
            target := _product_link(node.attrs.get("href", ""), origin, layout)
        ):
            name = node.attrs.get("aria-label") or label(node)
            links.setdefault(target, "")
            if name and not links[target]:
                links[target] = name
    if len(links) != 1:
        return None
    url, title = next(iter(links.items()))
    for n in nodes:
        if (
            n.tag == "h2"
            or n.attrs.get("data-automation-id") == "product-title"
            or n.attrs.get("data-test") == "product-title"
        ):
            title = n.attrs.get("aria-label") or label(n) or title
            break
    if not title:
        return None
    price = ""
    ratings: list[str] = []
    promises = []
    for n in nodes:
        markers = {
            n.attrs.get(k, "")
            for k in ("data-testid", "data-test", "data-cy", "data-automation-id")
        }
        if not price and (
            markers & {"product-price", "current-price", "currentPrice"}
            or "a-price" in n.attrs.get("class", "").split()
        ):
            if "a-text-price" in n.attrs.get("class", "").split():
                continue
            # Amazon's accessible amount may have opacity zero; the visible copy splits
            # dollars and cents into separate elements and can hide the decimal point.
            accessible = next(
                (
                    text_content(child).strip()
                    for child in n.children
                    if "a-offscreen" in child.attrs.get("class", "").split()
                ),
                "",
            )
            split = split_price(n)
            candidate = split.text if split else accessible or label(n)
            if money(candidate):
                price = candidate
        if rating := rating_label(n):
            ratings.append(rating)
        if markers & {
            "delivery-block",
            "badgeTagComponent",
            "fulfillment-cell",
            "fulfillment-message",
            "shipping-message",
        } and (promise := label(n)):
            promises.append(promise)
    details = [price, *dict.fromkeys(ratings), *dict.fromkeys(promises)]
    line = f"- [{literal(title, 160)}]({url})" + "".join(
        f" · {literal(d, 180)}" for d in details[:4] if d
    )
    return url, line


def listing_text(root: Node, origin: str, layout: str) -> tuple[str, tuple[str, ...]]:
    cards: dict[str, str] = {}
    for node in shown(root):
        if _is_card(node, layout) and (entry := _card(node, origin, layout)):
            cards.setdefault(*entry)
    location = location_line(root, layout)
    lines = [f"**Location** {literal(location)}"] if location else []
    lines.extend(list(cards.values())[:_MAX_CARDS])
    if not cards:
        lines.append("No identifiable product cards on this search page.")
    if len(cards) > _MAX_CARDS:
        lines.append(f"{len(cards) - _MAX_CARDS} more product cards omitted.")
    return "\n".join(lines), tuple(cards)[:_MAX_CARDS]
