"""Capture the ground truth for eval cases: what a person would see on each page.

This is the case author's tool, not part of the product. It renders every page in a real
Chrome, waits generously, scrolls to the bottom, and writes the visible text with each
block tagged by page region (MAIN, NAV, FOOTER, ...). Needles are then chosen from the
MAIN and BODY lines and anti-needles from the rest. PDFs are read with `pdftotext`, an
extractor the product does not use.

    uv run python evals/tools/groundtruth.py candidates.tsv [--only ID ...] [--force]

The input is tab-separated: id, category, url. Output goes to
`$HEARTH_HOME/evals/groundtruth/<id>.txt` and `<id>.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx
from playwright.async_api import Browser, Page, async_playwright

from hearth.config import paths

CHROME_ARGS = [
    "--remote-debugging-port=0",
    "--enable-automation",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--window-size=1280,900",
    "about:blank",
]
DIRECT_CATEGORIES = {"pdf", "text"}
INTERSTITIAL = re.compile(r"just a moment|verif(y|ying) you are human|checking your browser", re.I)
MARKER = re.compile(
    r"just a moment|verif(y|ying) you are (a )?human|attention required|access denied|"
    r"unusual traffic|are you a robot|press (&|and) hold|captcha|request blocked|"
    r"blocked by network security|sign in to continue|log in to|join linkedin|"
    r"pardon our interruption|security check|prove your humanity",
    re.I,
)

EXTRACT_JS = r"""
() => {
  const BLOCK = new Set(["block", "list-item", "flex", "grid", "flow-root"]);
  const regions = new Map();
  function region(el) {
    if (regions.has(el)) return regions.get(el);
    let r = "BODY";
    for (let n = el; n && n.nodeType === 1 && n !== document.documentElement; n = n.parentElement) {
      const tag = n.tagName.toLowerCase();
      const role = (n.getAttribute("role") || "").toLowerCase();
      if (tag === "nav" || role === "navigation") { r = "NAV"; break; }
      if (tag === "footer" || role === "contentinfo") { r = "FOOTER"; break; }
      if (tag === "aside" || role === "complementary") { r = "ASIDE"; break; }
      if (tag === "dialog" || role === "dialog" || role === "alertdialog") { r = "DIALOG"; break; }
      if ((tag === "header" || role === "banner") && !n.closest("article, main, [role=main]")) {
        r = "HEADER"; break;
      }
      const pos = getComputedStyle(n).position;
      if (pos === "fixed" || pos === "sticky") { r = "FIXED"; break; }
      if (tag === "main" || role === "main" || tag === "article") { r = "MAIN"; break; }
    }
    regions.set(el, r);
    return r;
  }
  function blockOf(node) {
    let el = node.parentElement;
    while (el && el !== document.body) {
      const d = getComputedStyle(el).display;
      if (BLOCK.has(d) || d.startsWith("table")) return el;
      el = el.parentElement;
    }
    return document.body;
  }
  const order = [];
  const texts = new Map();
  const walker = document.createTreeWalker(
    document.body, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  const space = (el) => { const b = blockOf(el); if (texts.has(b)) texts.get(b).push(" "); };
  let node;
  while ((node = walker.nextNode())) {
    if (node.nodeType === 1) {
      // A line break separates words even though it carries no text node.
      if (node.tagName === "BR") space(node);
      continue;
    }
    const value = node.nodeValue;
    if (!value) continue;
    const parent = node.parentElement;
    if (!parent) continue;
    if (parent.closest("script,style,noscript,template,svg,canvas,select,textarea")) continue;
    // A button's label is a control, except a disclosure button that is a heading's text or
    // holds a link (Swagger UI's operation rows); the reader keeps the same ones.
    const button = parent.closest("button");
    if (button && !(button.hasAttribute("aria-expanded")
        && (button.closest("h1,h2,h3,h4,h5,h6") || button.querySelector("a[href]")))) continue;
    if (parent.getClientRects().length === 0) continue;
    // Whitespace between inline elements (highlighted code tokens, inline math) is real
    // spacing: dropping it glues words together.
    if (!value.trim()) { space(node); continue; }
    const cs = getComputedStyle(parent);
    if (cs.visibility === "hidden" || cs.opacity === "0") continue;
    const block = blockOf(node);
    if (!texts.has(block)) { texts.set(block, []); order.push(block); }
    texts.get(block).push(value);
  }
  const lines = [];
  for (const block of order) {
    const text = texts.get(block).join("").replace(/\s+/g, " ").trim();
    if (text) lines.push([region(block), block.tagName.toLowerCase(), text]);
  }
  const content = (el) => ["MAIN", "BODY"].includes(region(el)) && el.getClientRects().length > 0;
  const headings = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")].filter(content).length;
  const code = [...document.querySelectorAll("pre")].filter(content).length;
  const tables = [...document.querySelectorAll("table")].filter((t) => {
    if (!content(t)) return false;
    const rows = t.querySelectorAll("tr");
    return rows.length >= 2 && rows[0].querySelectorAll("th,td").length >= 2;
  }).length;
  const hrefs = [];
  for (const a of document.querySelectorAll("a[href]")) {
    if (!content(a) || !/^https?:/.test(a.href)) continue;
    const href = a.href.split("#")[0];
    if (href !== location.href.split("#")[0] && !hrefs.includes(href)) hrefs.push(href);
    if (hrefs.length >= 40) break;
  }
  return { title: document.title, lang: document.documentElement.lang || "", lines,
           headings, code, tables, hrefs };
}
"""


@dataclass
class Result:
    id: str
    category: str
    url: str
    kind: str = "html"
    final_url: str = ""
    http_status: int | None = None
    title: str = ""
    lang: str = ""
    chars: int = 0
    main_chars: int = 0
    regions: dict[str, int] = field(default_factory=dict)
    headings: int = 0
    code_blocks: int = 0
    tables: int = 0
    pages: int | None = None
    hrefs: list[str] = field(default_factory=list)
    marker: str = ""
    error: str = ""
    seconds: float = 0.0


async def settle(page: Page, max_s: float = 12.0, challenge_max_s: float = 20.0) -> None:
    last, stable, start = -1, 0, time.monotonic()
    while True:
        elapsed = time.monotonic() - start
        try:
            length = await page.evaluate("document.body ? document.body.innerText.length : 0")
            title = await page.title()
        except Exception:
            length, title = -1, ""
        waiting = bool(INTERSTITIAL.search(title))
        if elapsed > (challenge_max_s if waiting else max_s):
            return
        stable = stable + 1 if (length == last and length > 0 and not waiting) else 0
        if stable >= 4:
            return
        last = length
        await asyncio.sleep(0.3)


async def scroll_through(page: Page, steps: int = 18) -> None:
    for _ in range(steps):
        at_bottom = await page.evaluate(
            "() => { window.scrollBy(0, window.innerHeight);"
            " return window.innerHeight + window.scrollY >= document.body.scrollHeight - 4; }"
        )
        await asyncio.sleep(0.25)
        if at_bottom:
            break
    await settle(page, max_s=4.0)
    await page.evaluate("window.scrollTo(0, 0)")


async def capture_html(browser: Browser, result: Result, out: Path) -> None:
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()
    try:
        response = await page.goto(result.url, wait_until="domcontentloaded", timeout=45_000)
        result.http_status = response.status if response else None
        await settle(page)
        await scroll_through(page)
        data = await page.evaluate(EXTRACT_JS)
        result.final_url = page.url
        result.title = data["title"]
        result.lang = data["lang"]
        result.headings, result.code_blocks, result.tables = (
            data["headings"],
            data["code"],
            data["tables"],
        )
        result.hrefs = data["hrefs"]
        lines = [f"[{region}|{tag}] {text}" for region, tag, text in data["lines"]]
        for region, _tag, text in data["lines"]:
            result.regions[region] = result.regions.get(region, 0) + len(text)
        result.chars = sum(result.regions.values())
        result.main_chars = result.regions.get("MAIN", 0) + result.regions.get("BODY", 0)
        head = " ".join(text for _r, _t, text in data["lines"][:40])[:3000]
        found = MARKER.search(f"{result.title} {head}")
        result.marker = found.group(0) if found else ""
        (out / f"{result.id}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as exc:
        result.kind = "error"
        result.error = str(exc).splitlines()[0][:200]
    finally:
        await context.close()


def capture_direct(result: Result, out: Path) -> None:
    headers = {"User-Agent": "hearth-eval-groundtruth/0.1"}
    try:
        with httpx.Client(follow_redirects=True, timeout=60, headers=headers) as client:
            response = client.get(result.url)
    except httpx.HTTPError as exc:
        result.kind, result.error = "error", str(exc)[:200]
        return
    result.http_status, result.final_url = response.status_code, str(response.url)
    body = response.content
    if body[:5] == b"%PDF-":
        result.kind = "pdf"
        with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
            handle.write(body)
            handle.flush()
            text = subprocess.run(
                ["pdftotext", "-enc", "UTF-8", handle.name, "-"],
                capture_output=True,
                check=False,
                timeout=120,
            ).stdout.decode("utf-8", "replace")
        pages = text.split("\f")
        result.pages = len([p for p in pages if p.strip()]) or len(pages)
        lines = [
            f"[PDF|p{number}] {line.strip()}"
            for number, page in enumerate(pages, start=1)
            for line in page.splitlines()
            if line.strip()
        ]
    else:
        result.kind = "text"
        text = body.decode(response.encoding or "utf-8", "replace")
        lines = [f"[TEXT|line] {line.rstrip()}" for line in text.splitlines() if line.strip()]
    result.chars = result.main_chars = sum(len(line) for line in lines)
    (out / f"{result.id}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def launch_chrome(profile: Path) -> str:
    command = [
        "open",
        "-g",
        "-j",
        "-n",
        "-a",
        "Google Chrome",
        "--args",
        f"--user-data-dir={profile}",
    ]
    subprocess.run([*command, *CHROME_ARGS], check=True)
    port_file = profile / "DevToolsActivePort"
    for _ in range(100):
        if port_file.exists() and port_file.read_text().strip():
            return port_file.read_text().split()[0]
        await asyncio.sleep(0.2)
    raise RuntimeError("Chrome did not expose a debugging port")


async def run(cases: list[Result], out: Path, concurrency: int) -> None:
    browser_cases = [c for c in cases if c.category not in DIRECT_CATEGORIES]
    for case in cases:
        if case.category in DIRECT_CATEGORIES:
            started = time.monotonic()
            capture_direct(case, out)
            case.seconds = round(time.monotonic() - started, 1)
            report(case, out)
    if not browser_cases:
        return
    profile = Path(tempfile.mkdtemp(prefix="hearth-groundtruth-"))
    port = await launch_chrome(profile)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        gate = asyncio.Semaphore(concurrency)

        async def one(case: Result) -> None:
            async with gate:
                started = time.monotonic()
                await capture_html(browser, case, out)
                case.seconds = round(time.monotonic() - started, 1)
                report(case, out)

        await asyncio.gather(*(one(case) for case in browser_cases))
        session = await browser.new_browser_cdp_session()
        try:
            await session.send("Browser.close")
        except Exception:
            pass
    shutil.rmtree(profile, ignore_errors=True)


def report(case: Result, out: Path) -> None:
    (out / f"{case.id}.json").write_text(json.dumps(asdict(case), indent=2), encoding="utf-8")
    status = case.http_status if case.http_status is not None else "-"
    note = case.error or case.marker
    print(
        f"{case.id:34s} {case.kind:5s} {status!s:>4} chars={case.chars:7d} main={case.main_chars:7d} "
        f"h={case.headings:3d} code={case.code_blocks:3d} tbl={case.tables:2d} {case.seconds:5.1f}s "
        f"{case.title[:38]!r} {note[:60]}",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture ground truth for eval cases.")
    parser.add_argument("candidates", type=Path)
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--force", action="store_true", help="recapture existing cases")
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()

    out = paths().evals / "groundtruth"
    out.mkdir(parents=True, exist_ok=True)
    cases = []
    for raw in args.candidates.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        case_id, category, url = raw.split("\t")[:3]
        if args.only and case_id not in args.only:
            continue
        if not args.force and (out / f"{case_id}.json").exists():
            continue
        cases.append(Result(id=case_id, category=category, url=url))
    asyncio.run(run(cases, out, args.concurrency))
    return 0


if __name__ == "__main__":
    sys.exit(main())
