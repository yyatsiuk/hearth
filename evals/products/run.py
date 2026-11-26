"""Run one product query live (or from saved pages) and print the reply.

    export HEARTH_HOME=/tmp/products-home   # the worktree's own reader state
    uv run python evals/products/run.py "Sony WH-1000XM6" --feature black
    uv run python evals/products/run.py "iPad Air 11 M3" --feature 128GB --feature Wi-Fi --json
    uv run python evals/products/run.py "Dyson V15 Detect" --save /tmp/pages   # keep the pages
    uv run python evals/products/run.py "Dyson V15 Detect" --replay /tmp/pages # no network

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

from hearth.cars.contracts import ReadTarget
from hearth.cars.source_reads import Read
from hearth.daemon.offer_reads import PublicReads
from hearth.engine import Engine
from hearth.models import Document
from hearth.products.contracts import ProductPage
from hearth.products.query import ProductQuery
from hearth.products.reader import ProductReader
from hearth.products.render import render
from hearth.products.reply_json import report_json
from hearth.products.service import research
from hearth.products.shops import SHOPS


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


async def _run(q: ProductQuery, args: argparse.Namespace) -> str:
    # A store that refused in an earlier run is left out by name; the daemon remembers it.
    shops = {key: shop for key, shop in SHOPS.items() if key not in args.skip}
    if args.replay:
        report = await research(q, _replaying(args.replay), shops=shops)
    else:
        async with Engine(passes=None) as engine:
            read: Read = PublicReads(max_per_host=2).wrap(ProductReader(engine))
            if args.save:
                read = _saving(read, args.save)
            report = await research(q, read, shops=shops)
    return report_json(report) if args.json else render(report)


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
