"""Find the primary product in the served document, without visiting any offer URL."""

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from hearth.engine.archive import wayback
from hearth.engine.extract.product.fulfillment import stated_sku
from hearth.engine.extract.product.shop_item import matches_page, shop_item
from hearth.engine.extract.structured_data import ld_documents, ld_items, schema_types
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.text.links import clean_url

type Item = Mapping[str, Any]
_PRODUCTS = {"Product", "ProductGroup"}
_EDITORIAL = {"Article", "NewsArticle", "BlogPosting"}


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
        if node.children:
            stack.extend(node.children[::-1])


def _property(node: Node) -> str:
    for key in ("content", "href", "datetime", "value", "src"):
        if key in node.attrs:
            return node.attrs[key]
    return text_content(node).strip()


def micro_item(root: Node) -> dict[str, Any]:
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
            value = micro_item(node) if nested else _property(node)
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
    site_names: frozenset[str] = frozenset()
    unused_reason: str = ""

    def resolve(self, value: object) -> Item:
        if not isinstance(value, dict):
            return {}
        reference = value.get("@id")
        if isinstance(reference, str) and reference in self.graph:
            return {**self.graph[reference], **value}
        return value


def _name_key(value: object) -> str:
    return " ".join(scalar(value).casefold().split())


def _primary(
    items: list[Item], names: set[str], declared: bool, url: str, canonical: str, page_sku: str
) -> Item | None:
    # Ignore a recommended or reviewed item's own URL, even beside og:type=product.
    sku_counts = Counter(scalar(i.get("sku")) for i in items)
    identified: set[int] = set()
    for item in items:
        link, sku = scalar(item.get("url")), scalar(item.get("sku"))
        # A number in a listing URL can coincide with a card's SKU.
        unique_sku = sku_counts[sku] == 1 and (len(items) == 1 or bool(link) or sku == page_sku)
        if matches_page(
            link,
            url,
            canonical,
            product=True,
            sku=sku if unique_sku else "",
            page_sku=page_sku,
        ):
            identified.add(id(item))
    eligible = [i for i in items if not scalar(i.get("url")) or id(i) in identified]
    named = [i for i in eligible if _name_key(i.get("name")) in names]
    if len(named) == 1 and (len(items) == 1 or (declared and len(eligible) == 1)):
        return named[0]
    linked = []
    for item in eligible:
        page = item.get("mainEntityOfPage")
        if isinstance(page, dict):
            page = page.get("@id") or page.get("url")
        if id(item) in identified or matches_page(scalar(page), url, canonical):
            linked.append(item)
    if len(linked) == 1:
        return linked[0]
    if declared and len(eligible) == 1 and (not names or not scalar(eligible[0].get("name"))):
        return eligible[0]
    return None


def _page_product(items: list[Item], data: ProductData, url: str, canonical: str) -> list[Item]:
    main = []
    for page in items:
        if not schema_types(page.get("@type")) & {"WebPage", "ItemPage"}:
            continue
        link = scalar(page.get("url") or page.get("@id"))
        if link and not matches_page(link, url, canonical):
            continue
        for ref in objects(page.get("mainEntity")):
            item = data.resolve(ref)
            item_url = scalar(item.get("url"))
            if schema_types(item.get("@type")) & _PRODUCTS and (
                not item_url or matches_page(item_url, url, canonical, product=True)
            ):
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
        elif node.tag == "link" and "canonical" in attrs.get("rel", "").lower().split():
            tags.setdefault("canonical", attrs.get("href", ""))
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


def _open_graph(tags: Mapping[str, str], declared: bool) -> Item:
    og: dict[str, Any] = {"name": tags.get("og:title"), "brand": tags.get("product:brand")}
    if declared:
        og["description"] = tags.get("og:description")
    if tags.get("product:price:amount") or tags.get("product:availability"):
        og["offers"] = {
            "price": tags.get("product:price:amount"),
            "priceCurrency": tags.get("product:price:currency"),
            "availability": tags.get("product:availability"),
        }
    return og


def _heading_data(headings: list[Node], title: str, reason: str) -> ProductData:
    name = text_content(headings[0]) if headings else title
    source = "page heading" if headings else "page title"
    return ProductData(((source, {"name": name}),), {}, tuple(headings[:1]), unused_reason=reason)


def _listing(item: Item, data: ProductData, primary: Item | None) -> bool:
    # Video lists accompany one product. A product appearing as a list entry is a card.
    rows = []
    for entry in objects(item.get("itemListElement")):
        row = data.resolve(entry)
        value = row.get("item", row)
        rows.append(data.resolve(value) if isinstance(value, dict) else {"url": scalar(value)})
    if rows and all("VideoObject" in schema_types(row.get("@type")) for row in rows):
        return False
    if not primary or not primary.get("url"):
        return True
    return any(
        row.get(key) and row[key] == primary.get(key)
        for row in rows
        for key in ("@id", "url", "sku")
    )


def _unused_reason(products: list[Item], primary: Item | None) -> str:
    if not products or (len(products) == 1 and primary is not None):
        return ""
    if primary is not None:
        return "other_product"
    if len(products) > 1:
        return "ambiguous"
    return "url_mismatch" if scalar(products[0].get("url")) else "no_primary"


def product_data(snapshot: PageSnapshot, *, known_product: bool = False) -> ProductData | None:
    nodes = tuple(elements(snapshot.root))
    tags, scripts, scopes, headings = _markup(nodes)
    capture = wayback.snapshot_of(snapshot.final_url)
    url = capture.original if capture else snapshot.final_url
    retail = shop_item(url, nodes)
    declared = tags.get("og:type", "").casefold() in {"product", "product.item", "og:product"}
    if not (
        known_product
        or retail
        or declared
        or scopes
        or any("Product" in script for script in scripts)
    ):
        return None
    items = [item for document in ld_documents(scripts) for item in ld_items(document)]
    types = {kind for i in items for kind in schema_types(i.get("@type"))}
    canonical = clean_url(tags.get("canonical", ""), url) or ""
    # A syndication link to a different site is not an alias for this shop's item.
    if urlsplit(canonical).netloc != urlsplit(url).netloc:
        canonical = ""
    graph = {key: i for i in items if isinstance(key := i.get("@id"), str) and len(i) > 1}
    data = ProductData((), graph, tuple(headings))
    products = [i for i in items if schema_types(i.get("@type")) & _PRODUCTS]
    main = _page_product(items, data, snapshot.final_url, canonical)
    # An article can embed a review box with a top-level Product whose name matches its
    # headline. Require a primary product declaration on an editorial page.
    editorial_heading = not (main or declared or retail) and any(
        n.tag == "article"
        and not schema_types(n.attrs.get("itemtype", "").split()) & _PRODUCTS
        and any(child is headings[0] for child in elements(n))
        for n in nodes
        if headings
    )
    names = {_name_key(text_content(n)) for n in headings[:1]} | {
        _name_key(snapshot.title),
        _name_key(tags.get("og:title")),
    }
    names.discard("")
    sources: list[tuple[str, Item]] = []
    sku = (
        tags.get("product:retailer_item_id")
        or tags.get("product:sku")
        or (stated_sku(snapshot.root) if any(i.get("sku") for i in products) else "")
    )
    ld = (
        main[0]
        if len(main) == 1
        else _primary(products, names, declared, snapshot.final_url, canonical, sku)
    )
    reason = _unused_reason(products, ld)
    if (
        editorial_heading
        or tags.get("og:type", "").casefold() == "article"
        or types & (_EDITORIAL | {"SearchResultsPage", "CollectionPage"})
        or (
            not (len(main) == 1 or retail)
            and any(
                "ItemList" in schema_types(i.get("@type")) and _listing(i, data, ld) for i in items
            )
        )
        or (len(products) > 1 and not (ld or retail))
    ):
        return None
    if "Review" in types:
        # Customer reviews can accompany the primary item. An editorial review box cannot
        # establish that identity by matching its own headline.
        confirmed = ld and (
            len(main) == 1
            or (retail and _name_key(retail[1].get("name")) == _name_key(ld.get("name")))
            or (
                (declared or known_product)
                and matches_page(
                    scalar(ld.get("url")),
                    snapshot.final_url,
                    canonical,
                    product=True,
                    sku=scalar(ld.get("sku")) if sku else "",
                    page_sku=sku,
                )
            )
        )
        if not confirmed:
            if not retail:
                return (
                    _heading_data(headings, snapshot.title, "review" if products else "")
                    if known_product
                    else None
                )
            name = _name_key(retail[1].get("name"))
            return ProductData(
                (retail,),
                {},
                tuple(n for n in headings if _name_key(text_content(n)) == name),
                unused_reason="review" if products else "",
            )
    if ld:
        sources.append(("JSON-LD", ld))
        names.add(_name_key(ld.get("name")))
    micro = _primary(
        [micro_item(n) for n in scopes], names, declared, snapshot.final_url, canonical, sku
    )
    if micro:
        sources.append(("microdata", micro))
    if retail:
        sources.append(retail)
    if not (sources or declared):
        return _heading_data(headings, snapshot.title, reason) if known_product else None
    if declared or tags.get("product:price:amount"):
        sources.append(("Open Graph", _open_graph(tags, declared)))
    if rating := _named_rating(nodes, names):
        sources.append(("visible rating", rating))
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    # A subdomain label like "shop" does not identify the merchant.
    label = host.partition(".")[0] if host.count(".") == 1 else ""
    site_names = frozenset(filter(None, (_name_key(tags.get("og:site_name")), host, label)))
    return ProductData(
        tuple(sources),
        graph,
        tuple(n for n in headings if _name_key(text_content(n)) in names),
        site_names,
        reason,
    )
