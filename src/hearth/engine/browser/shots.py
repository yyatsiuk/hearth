"""Screenshots of a rendered page for agents that can see: charts, UI, figures, diagrams.

Text extraction cannot carry a chart or a dashboard. The page is already rendered in
Chrome, so its top and each meaningful visual are saved as PNG files the agent can open.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Error, Page

from hearth.config.private_files import private_directory
from hearth.egress.browser_errors import browser_error_label
from hearth.engine.browser.page_script import SHUT, run

log = logging.getLogger(__name__)

KEEP_S = 7 * 86400
MAX_BYTES = 500 * 1024 * 1024
_LIMIT = 12

# Marks visuals worth an image: large enough to read, visible, and not inside another one.
_MARK = """limit => {
    const seen = [];
    const label = el => {
        const figure = el.closest('figure');
        const caption = figure?.querySelector('figcaption')?.innerText;
        return (el.getAttribute('alt') || el.getAttribute('aria-label') || el.title
            || caption || el.querySelector?.('title')?.textContent || '').trim().slice(0, 140);
    };
    const visuals = [...document.querySelectorAll('figure, img, svg, canvas, video, [role="img"]')];
    let count = 0;
    for (const el of visuals) {
        if (count >= limit) break;
        if (seen.some(parent => parent.contains(el))) continue;
        const box = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        if (box.width < 200 || box.height < 120 || style.visibility === 'hidden'
            || style.display === 'none' || Number(style.opacity) === 0) continue;
        const media = 'img, svg, canvas, video, picture';
        if (el.tagName === 'FIGURE' && !el.querySelector(media)) continue;
        seen.push(el);
        el.setAttribute('data-hearth-shot', String(count));
        el.dataset.hearthLabel = label(el);
        count += 1;
    }
    return [...document.querySelectorAll('[data-hearth-shot]')].map(el => ({
        index: Number(el.getAttribute('data-hearth-shot')),
        tag: el.tagName.toLowerCase(),
        label: el.dataset.hearthLabel || '',
        width: Math.round(el.getBoundingClientRect().width),
        height: Math.round(el.getBoundingClientRect().height),
    }));
}"""


@dataclass(frozen=True, slots=True)
class Shot:
    path: Path
    label: str
    kind: str
    width: int
    height: int


def shots_root(home: Path) -> Path:
    return home / "shots"


def prune(root: Path, now: float | None = None) -> None:
    """Keep a week of screenshots within the size budget, oldest folders removed first."""
    if not root.is_dir():
        return
    now = time.time() if now is None else now
    folders = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
    sizes = {p: sum(f.stat().st_size for f in p.iterdir()) for p in folders}
    total = sum(sizes.values())
    for folder in folders:
        if now - folder.stat().st_mtime > KEEP_S or total > MAX_BYTES:
            total -= sizes[folder]
            shutil.rmtree(folder, ignore_errors=True)


def shot_folder(home: Path, url: str) -> Path:
    """A new private folder for the pictures of one read."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"{stamp}-{hashlib.sha256(url.encode()).hexdigest()[:10]}"
    return private_directory(shots_root(home) / name)


async def capture_shots(page: Page, url: str, home: Path, budget_s: float) -> list[Shot]:
    """The page's first screen and its visuals; best effort, bounded by the read deadline."""
    if budget_s <= 0.5:
        return []
    await _prune(shots_root(home))
    folder = shot_folder(home, url)
    deadline = time.monotonic() + budget_s
    shots: list[Shot] = []
    try:
        await run(page, SHUT)
        top = folder / "00-page.png"
        await page.screenshot(path=str(top), timeout=_left(deadline))
        viewport = page.viewport_size or {"width": 0, "height": 0}
        shots.append(Shot(top, "Page top", "page", viewport["width"], viewport["height"]))
        marked = await run(page, _MARK, _LIMIT)
        for item in marked:
            if time.monotonic() >= deadline:
                break
            path = folder / f"{item['index'] + 1:02d}-{item['tag']}.png"
            locator = page.locator(f'[data-hearth-shot="{item["index"]}"]')
            try:
                await locator.screenshot(path=str(path), timeout=_left(deadline))
            except Error as exc:
                label = browser_error_label(exc)
                log.debug("Visual screenshot skipped (%s)", label)
                continue
            shots.append(Shot(path, item["label"], item["tag"], item["width"], item["height"]))
    except Error as exc:
        label = browser_error_label(exc)
        log.debug("Screenshots stopped (%s)", label)
    return shots


async def _prune(root: Path) -> None:
    await asyncio.to_thread(prune, root)


def _left(deadline: float) -> float:
    return max(1.0, (deadline - time.monotonic()) * 1000)


def render_shots(shots: list[Shot]) -> str:
    if not shots:
        return ""
    lines = [
        "",
        "## Screenshots",
        "",
        "Images of this page for agents that can view images; open a file to see it.",
        "",
    ]
    for number, shot in enumerate(shots):
        name = "Page top" if shot.kind == "page" else f"Visual {number}"
        label = f' "{shot.label}"' if shot.label and shot.kind != "page" else ""
        lines.append(f"- {name}{label} ({shot.kind}, {shot.width}x{shot.height}): {shot.path}")
    return "\n".join(lines) + "\n"
