"""Find the primary product in the served document, without visiting any offer URL."""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hearth.engine.recovery import wayback
from hearth.engine.shop_product import shop_item
from hearth.engine.snapshot import Node, PageSnapshot, text_content
from hearth.engine.structured_data import ld_documents, ld_items, schema_types
from hearth.engine.urls import clean_url

type Item = Mapping[str, Any]
_PRODUCTS = {"Product", "ProductGroup"}
_EDITORIAL = {"Review", "Article", "NewsArticle", "BlogPosting", "CollectionPage"}


def objects(value: object) -> list[Item]:
    values = value if isinstance(value, list) else [value]
    return [v for v in values if isinstance(v, dict)]


def scalar(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return " ".join(str(value).split())


def elements(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.frame_url or node.tag in {"iframe", "template", "noscript"}:
            continue
        yield node
        stack.extend(reversed(node.children))


def _property(node: Node) -> str:
    for key in ("content", "href", "datetime", "value", "src"):
        if key in node.attrs:
            return node.attrs[key]
    return text_content(node).strip()


def _micro_item(root: Node) -> dict[str, Any]:
    """A nested itemscope supplies one value; its properties belong to that item."""
    values: dict[str, list[object]] = {}
    stack = list(reversed(root.children))
    while stack:
        node = stack.pop()
        if node.frame_url or node.tag in {"iframe", "template", "script", "noscript"}:
            continue
        props = node.attrs.get("itemprop", "").split()
        nested = "itemscope" in node.attrs
        if props:
            value = _micro_item(node) if nested else _property(node)
            for prop in props:
                values.setdefault(prop, []).append(value)
        if not nested:
            stack.extend(reversed(node.children))
    return {
        "@type": root.attrs.get("itemtype", "").split(),
        **{k: v[0] if len(v) == 1 else v for k, v in values.items()},
    }


@dataclass(frozen=True, slots=True)
class ProductData:
    sources: tuple[tuple[str, Item], ...]
    graph: Mapping[str, Item]
    headings: tuple[Node, ...]

    def resolve(self, value: object) -> Item:
        if not isinstance(value, dict):
            return {}
        reference = value.get("@id")
        if isinstance(reference, str) and reference in self.graph:
            return {**self.graph[reference], **value}
        return value


def _name_key(value: object) -> str:
    return " ".join(scalar(value).casefold().split())


def _same_page(link: str, url: str) -> bool:
    if capture := wayback.snapshot_of(url):
        if link.startswith("/web/"):
            link = clean_url(link, url) or link
        link, url = wayback.unwrap(link), capture.original
    target = (clean_url(link, url) or "").partition("#")[0]
    return bool(target) and target.rstrip("/") == (clean_url(url) or "").partition("#")[0].rstrip(
        "/"
    )


def _primary(items: list[Item], names: set[str], declared: bool, url: str) -> Item | None:
    # Ignore a recommended or reviewed item's own URL, even beside og:type=product.
    eligible = [i for i in items if not (link := scalar(i.get("url"))) or _same_page(link, url)]
    named = [i for i in eligible if _name_key(i.get("name")) in names]
    if len(named) == 1:
        return named[0]
    linked = []
    for item in eligible:
        page = item.get("mainEntityOfPage")
        if isinstance(page, dict):
            page = page.get("@id") or page.get("url")
        if _same_page(scalar(page), url) or _same_page(scalar(item.get("url")), url):
            linked.append(item)
    if len(linked) == 1:
        return linked[0]
    if declared and len(eligible) == 1 and (not names or not scalar(eligible[0].get("name"))):
        return eligible[0]
    return None


def _page_product(items: list[Item], data: ProductData, url: str) -> list[Item]:
    main = []
    for page in items:
        if not schema_types(page.get("@type")) & {"WebPage", "ItemPage"}:
            continue
        link = scalar(page.get("url") or page.get("@id"))
        if link and not _same_page(link, url):
            continue
        for ref in objects(page.get("mainEntity")):
            item = data.resolve(ref)
            if schema_types(item.get("@type")) & _PRODUCTS:
                main.append(item)
    return main


def _named_rating(nodes: Sequence[Node], names: set[str]) -> Item | None:
    # Some shops render an accessible review summary naming the item (Everyday Backpack).
    # A nearby related product's rating, even the only rating in the viewport, is not ours.
    for n in nodes:
        if (
            n.tag == "#text"
            and n.rect
            and " reviews for " in n.text
            and (
                m := re.fullmatch(
                    r"([0-9.]+) out of ([0-9.]+) stars\. ([0-9,]+) reviews for (.+?)\.?",
                    n.text.strip(),
                )
            )
            and _name_key(m[4]) in names
        ):
            return {
                "aggregateRating": {"ratingValue": m[1], "bestRating": m[2], "reviewCount": m[3]}
            }
    return None


def _markup(nodes: Sequence[Node]) -> tuple[dict[str, str], list[str], list[Node], list[Node]]:
    tags: dict[str, str] = {}
    scripts: list[str] = []
    scopes: list[Node] = []
    headings: list[Node] = []
    for node in nodes:
        attrs = node.attrs
        if node.tag == "meta":
            tags.setdefault(
                (attrs.get("property") or attrs.get("name", "")).lower(), attrs.get("content", "")
            )
        elif (
            node.tag == "script"
            and attrs.get("type", "").lower().split(";")[0] == "application/ld+json"
        ):
            scripts.append(text_content(node))
        elif node.tag == "h1" and node.rect:
            headings.append(node)
        if (
            "itemscope" in attrs
            and not attrs.get("itemprop")
            and schema_types(attrs.get("itemtype", "").split()) & _PRODUCTS
        ):
            scopes.append(node)
    return tags, scripts, scopes, headings


def product_data(snapshot: PageSnapshot) -> ProductData | None:
    nodes = tuple(elements(snapshot.root))
    tags, scripts, scopes, headings = _markup(nodes)
    capture = wayback.snapshot_of(snapshot.final_url)
    retail = shop_item(capture.original if capture else snapshot.final_url, nodes)
    declared = tags.get("og:type", "").casefold() in {"product", "product.item", "og:product"}
    if not (retail or declared or scopes or any("Product" in script for script in scripts)):
        return None
    items = [item for document in ld_documents(scripts) for item in ld_items(document)]
    if tags.get("og:type", "").casefold() == "article" or any(
        schema_types(i.get("@type")) & _EDITORIAL for i in items
    ):
        # Catalog item pages can also declare customer reviews. Only the independently
        # identified primary shop item is eligible here; ignore embedded review offers.
        if retail:
            name = _name_key(retail[1].get("name"))
            return ProductData(
                (retail,), {}, tuple(n for n in headings if _name_key(text_content(n)) == name)
            )
        return None
    graph = {key: i for i in items if isinstance(key := i.get("@id"), str) and len(i) > 1}
    data = ProductData((), graph, tuple(headings))
    products = [i for i in items if schema_types(i.get("@type")) & _PRODUCTS]
    main = _page_product(items, data, snapshot.final_url)
    # An article can embed a review box with a top-level Product whose name matches its
    # headline. Require a primary product declaration on an editorial page.
    if not (main or declared or retail) and any(
        n.tag == "article"
        and not schema_types(n.attrs.get("itemtype", "").split()) & _PRODUCTS
        and any(child is headings[0] for child in elements(n))
        for n in nodes
        if headings
    ):
        return None
    names = {_name_key(text_content(n)) for n in headings[:1]} | {
        _name_key(snapshot.title),
        _name_key(tags.get("og:title")),
    }
    names.discard("")
    sources: list[tuple[str, Item]] = []
    ld = main[0] if len(main) == 1 else _primary(products, names, declared, snapshot.final_url)
    if ld:
        sources.append(("JSON-LD", ld))
        names.add(_name_key(ld.get("name")))
    micro = _primary([_micro_item(n) for n in scopes], names, declared, snapshot.final_url)
    if micro:
        sources.append(("microdata", micro))
    if retail:
        sources.append(retail)
    if not (sources or declared):
        return None
    amount, currency = tags.get("product:price:amount"), tags.get("product:price:currency")
    og: dict[str, Any] = {"name": tags.get("og:title"), "brand": tags.get("product:brand")}
    if declared:
        og["description"] = tags.get("og:description")
    if amount or tags.get("product:availability"):
        og["offers"] = {
            "price": amount,
            "priceCurrency": currency,
            "availability": tags.get("product:availability"),
        }
    if declared or amount:
        sources.append(("Open Graph", og))
    if rating := _named_rating(nodes, names):
        sources.append(("visible rating", rating))
    return ProductData(
        tuple(sources), graph, tuple(n for n in headings if _name_key(text_content(n)) in names)
    )
