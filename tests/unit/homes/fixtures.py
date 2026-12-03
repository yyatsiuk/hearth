"""Synthetic housing search pages: page data scripts, JSON-LD and card Markdown."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import Claim, ReadTarget, Ref, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.places import parse_destination

STAMP = datetime(2026, 11, 26, 12, tzinfo=UTC)


def snapshot(url: str, *scripts: tuple[dict[str, str], str]) -> PageSnapshot:
    nodes = tuple(
        Node("script", attrs=attrs, children=(Node("#text", text=body),)) for attrs, body in scripts
    )
    return PageSnapshot(url, url, Node("html", children=nodes), captured_at=STAMP)


def ld(data: object) -> tuple[dict[str, str], str]:
    return {"type": "application/ld+json"}, json.dumps(data)


def next_data(data: object) -> tuple[dict[str, str], str]:
    return {"id": "__NEXT_DATA__", "type": "application/json"}, json.dumps(data)


def page(url: str, markdown: str = "", title: str = "") -> Document:
    return Document(
        url=url, final_url=url, fetched_at=STAMP, status="ok", markdown=markdown, title=title
    )


def target(source: str, url: str) -> ReadTarget:
    return ReadTarget(source=source, url=url, role="inventory")


def query(kind: str = "rent", destination: str = "60614", **fields: object) -> HomeQuery:
    return HomeQuery.model_validate(
        {"kind": kind, "place": parse_destination(destination), **fields}
    )


def listing(source: str, ident: str, **fields: str | int | Decimal | bool) -> Row:
    """A row as a parser makes it, for the join and summary tests."""
    ref = Ref(
        source=source, url=f"https://www.{source}.com/s", read_at=STAMP, locator=f"{source} {ident}"
    )
    claims = tuple(
        Claim(field=k, value=v, unit="USD" if k.endswith("_usd") else None, refs=(ref,))
        for k, v in fields.items()
    )
    return Row(key=f"{source}/{ident}", kind="listing", refs=(ref,), claims=claims)


def fields(row: Row) -> dict[str, object]:
    return {c.field: c.value for c in row.claims if c.field != "feature"}
