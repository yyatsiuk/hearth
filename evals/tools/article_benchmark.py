"""Export Hearth predictions for Scrapinghub's frozen article-body benchmark, offline."""

import argparse
import asyncio
import gzip
import json
import re
from pathlib import Path

from playwright.async_api import Browser, Route, async_playwright

from hearth.engine.documents import from_snapshot
from hearth.engine.snapshot import capture
from hearth.evalkit.normalization import strip_links
from hearth.models import ScrapeOptions


async def extract(browser: Browser, html: bytes, url: str) -> str:
    context = await browser.new_context(
        offline=True,
        java_script_enabled=False,
        service_workers="block",
        viewport={"width": 1280, "height": 900},
    )
    try:
        page = await context.new_page()
        served = False

        async def archived_request(route: Route) -> None:
            nonlocal served
            request = route.request
            if not served and request.is_navigation_request() and request.frame == page.main_frame:
                served = True
                await route.fulfill(
                    body=html,
                    content_type="text/html; charset=utf-8",
                    headers={
                        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"
                    },
                )
            else:
                await route.abort()

        await context.route("**/*", archived_request)
        response = await page.goto(url, wait_until="domcontentloaded")
        if not served or response is None:
            raise RuntimeError("Archived main document was not served")
        snapshot = await capture(page, url, response)
        document = from_snapshot(snapshot, ScrapeOptions())
        return strip_links(document.markdown)
    finally:
        await context.close()


async def export(dataset: Path, chrome: Path | None, output: Path, version: str) -> None:
    references = json.loads((dataset / "ground-truth.json").read_text())
    html_ids = {p.name.removesuffix(".html.gz") for p in (dataset / "html").glob("*.html.gz")}
    if html_ids != references.keys() or not all(re.fullmatch("[0-9a-f]{64}", i) for i in html_ids):
        raise ValueError("HTML IDs must match all ground-truth IDs")
    predictions = {}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=chrome, headless=True)
        print(
            f"Chromium {browser.version}. Processing {len(html_ids)} offline articles.", flush=True
        )
        for item in sorted(html_ids):
            url = references[item]["url"]
            html = gzip.decompress((dataset / "html" / f"{item}.html.gz").read_bytes())
            predictions[item] = {"articleBody": await extract(browser, html, url)}
        await browser.close()
    output.write_text(json.dumps({"version": version, "output": predictions}, ensure_ascii=False))
    print(
        f"Exported {len(predictions)} articles, {sum(bool(p['articleBody']) for p in predictions.values())} nonempty."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--version", required=True, help="Hearth build recorded in the upstream result"
    )
    parser.add_argument(
        "--chrome", type=Path, help="Chrome executable (defaults to Playwright Chromium)"
    )
    args = parser.parse_args()
    asyncio.run(export(args.dataset, args.chrome, args.out, args.version))


if __name__ == "__main__":
    main()
