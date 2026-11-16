"""Development runner, independent of the service CLI."""

import argparse
import asyncio
import sys
from pathlib import Path

from hearth.engine import Engine
from hearth.models import ScrapeOptions


async def run(url: str, *, full: bool, json_output: bool, snapshot_out: Path | None) -> None:
    async with Engine() as engine:
        result = await engine.scrape_with_artifact(
            url, ScrapeOptions(mode="full" if full else "main")
        )
    if snapshot_out and result.snapshot:
        result.snapshot.save(snapshot_out)
    doc = result.document
    if json_output:
        sys.stdout.write(doc.model_dump_json(indent=2) + "\n")
    else:
        if not doc.ok:
            sys.stdout.write(f"[{doc.status}] {doc.block.kind if doc.block else doc.error}\n")
        sys.stdout.write(doc.markdown + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--snapshot-out", type=Path)
    args = parser.parse_args()
    asyncio.run(
        run(args.url, full=args.full, json_output=args.json, snapshot_out=args.snapshot_out)
    )


if __name__ == "__main__":
    main()
