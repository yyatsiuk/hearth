"""Run one product query live (or from saved pages) and print the reply.

    export HEARTH_HOME=/tmp/products-home   # a separate reader state directory
    uv run python evals/products/run.py "Sony WH-1000XM6" --feature black
    uv run python evals/products/run.py "iPad Air 11 M3" --feature 128GB --feature Wi-Fi --json
    uv run python evals/products/run.py "Dyson V15 Detect" --save /tmp/pages   # keep the pages
    uv run python evals/products/run.py "Dyson V15 Detect" --replay /tmp/pages # no network
    uv run python evals/products/run.py "65 inch OLED TV" --category --feature "65 inch" \
        --feature OLED --max-price 1500                 # a kind of product: distinct products

Live reads use the public reader with the paid fallback off, each store's search page once
and at most three product pages, two hosts at a time. Saved pages are third-party content:
keep them outside the repository.
"""

import argparse
import asyncio
import hashlib
import sys
import time
from decimal import Decimal
from pathlib import Path

from hearth.daemon.offer_reads import PublicReads
from hearth.engine import Engine
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.cars.source_reads import Read
from hearth.offers.products.category import CategoryQuery
from hearth.offers.products.category_render import category_json, render_category
from hearth.offers.products.category_service import research_category
from hearth.offers.products.contracts import ProductPage
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.reader import ProductReader
from hearth.offers.products.render import render
from hearth.offers.products.reply_json import report_json
from hearth.offers.products.service import research
from hearth.offers.products.shops import SHOPS


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("model")
    parser.add_argument("--make")
    parser.add_argument("--feature", action="append", default=[])
    parser.add_argument("--market", choices=("new", "used"), default="new")
    parser.add_argument("--min-price", type=Decimal)
    parser.add_argument("--max-price", type=Decimal)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--destination")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--category", action="store_true", help="the words name a kind of product")
    parser.add_argument("--skip", action="append", default=[], help="a store not to ask")
    parser.add_argument("--save", type=Path, help="write every page read to this folder")
    parser.add_argument("--replay", type=Path, help="answer from pages saved with --save")
    return parser.parse_args()


def _file(folder: Path, url: str) -> Path:
    return folder / f"{hashlib.sha256(url.encode()).hexdigest()[:20]}.json"


def _saving(read: Read, folder: Path) -> Read:
    folder.mkdir(parents=True, exist_ok=True)

    async def saved(target: ReadTarget) -> Document:
        doc = await read(target)
        _file(folder, target.url).write_text(doc.model_dump_json())
        return doc

    return saved


def _replaying(folder: Path) -> Read:
    async def replayed(target: ReadTarget) -> Document:
        path = _file(folder, target.url)
        if not path.exists():
            raise FileNotFoundError("This page was not saved")
        return ProductPage.model_validate_json(path.read_text())

    return replayed


async def _answer(q: ProductQuery, args: argparse.Namespace, read: Read) -> str:
    # A store that refused in an earlier run is left out by name; the daemon remembers it.
    shops = {key: shop for key, shop in SHOPS.items() if key not in args.skip}
    if args.category:
        category = CategoryQuery(
            query=q.model,
            features=q.features,
            market=q.market,
            min_price=q.min_price,
            max_price=q.max_price,
            limit=q.limit,
        )
        found = await research_category(category, read, shops=shops)
        return category_json(found) if args.json else render_category(found)
    report = await research(q, read, shops=shops)
    return report_json(report) if args.json else render(report)


async def _run(q: ProductQuery, args: argparse.Namespace) -> str:
    if args.replay:
        return await _answer(q, args, _replaying(args.replay))
    async with Engine(passes=None) as engine:
        read: Read = PublicReads(max_per_host=2).wrap(ProductReader(engine))
        if args.save:
            read = _saving(read, args.save)
        return await _answer(q, args, read)


def main() -> int:
    args = _arguments()
    q = ProductQuery(
        model=args.model,
        make=args.make,
        features=tuple(args.feature),
        market=args.market,
        min_price=args.min_price,
        max_price=args.max_price,
        limit=args.limit,
        destination=args.destination,
    )
    started = time.monotonic()
    text = asyncio.run(_run(q, args))
    sys.stdout.write(text + "\n")
    sys.stderr.write(f"took {time.monotonic() - started:.1f} s\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
