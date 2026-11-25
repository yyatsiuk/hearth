"""Authored shop with three body declarations and a split visible price."""

import json

ORIGIN = "https://workshop.example"
PATH = "/product/brass-shade/GL9P24"
ALIAS = "/product/brass-shaade/GL9P24"
SKU = "374816"


def item(url: str = ALIAS, sku: str = SKU) -> dict[str, object]:
    return {
        "@type": "Product",
        "name": "Brass desk lamp",
        "url": url,
        "sku": sku,
        "image": "/lamp.png",
        "model": "Studio",
        "color": "Brass",
        "brand": {"name": "Fixture"},
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.8, "reviewCount": 5},
        "review": [
            {"@type": "Review", "reviewBody": f"Review {i}. " + "The shade tilts. " * 138}
            for i in range(5)
        ],
        "description": "The reading lamp has a brass shade.",
        "additionalProperty": [{"@type": "PropertyValue", "name": "Switch", "value": "Rotary"}],
        "hasMerchantReturnPolicy": {"@type": "MerchantReturnPolicy", "merchantReturnDays": 30},
        "offers": [
            {
                "@type": "Offer",
                "price": 348,
                "priceCurrency": "USD",
                "itemCondition": "NewCondition",
                "description": "New",
                "availability": "InStock",
                "sku": number,
                "seller": {"name": seller},
            }
            for number, seller in [(sku, "Workshop"), ("e", "East"), ("w", "West"), ("n", "North")]
        ],
    }


def _script(data: object, attrs: str = "") -> str:
    return f'<script type="application/ld+json"{attrs}>{json.dumps(data)}</script>'


def page(product: object | None, *, path: str = PATH, extra: str = "", head: str = "") -> str:
    crumbs = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": i,
                "name": name,
                "item": {
                    "@type": "WebPage",
                    "@id": f"{ORIGIN}/departments/{i}",
                    "name": name,
                    "description": f"Explore the {name} section of the workshop lighting catalog.",
                },
            }
            for i, name in enumerate(("Home", "Lighting", "Desk lamps", "Brass desk lamp"), 1)
        ],
    }
    videos = {
        "@type": "ItemList",
        "itemListElement": [
            {"@type": "VideoObject", "name": f"Demo {i}", "description": "Using the lamp. " * 36}
            for i in range(4)
        ],
    }
    price = (
        '<div><span class="sr-only">$348.00</span><span aria-hidden="true">$</span>'
        '<span aria-hidden="true">348</span><span aria-hidden="true">00</span></div>'
    )
    declaration = _script(product, ' id="item-description"') if product is not None else ""
    return (
        "<html><head><title>Desk lighting</title><style>"
        ".sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}"
        "</style>"
        f'<link rel="canonical" href="{path}">{head}</head>'
        f"<body>{_script(crumbs)}<main><h1>Brass desk lamp</h1>{price}{extra}"
        f"<p>Choose pickup or shipping.</p></main>{declaration}{_script(videos)}</body></html>"
    )
