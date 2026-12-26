"""Text labels of SVG diagrams that pages load as images (architecture and flow diagrams).

The labels are read from the SVG the page already loaded, through the page's own fetch, so
the request passes the same admission as any subresource and is usually a cache hit.
"""

from __future__ import annotations

import logging

from playwright.async_api import Error, Page

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.browser.page_script import run
from hearth.text.links import clean_url

log = logging.getLogger(__name__)

_LABELS = """async limit => {
    const out = {};
    const images = [...document.images].filter(img => {
        const src = img.currentSrc || img.src;
        return /\\.svg([?#]|$)/i.test(src) && img.width >= 200 && img.height >= 100;
    }).slice(0, 12);
    const read = async img => {
        const src = img.currentSrc || img.src;
        const response = await fetch(src, {credentials: 'same-origin'});
        if (!response.ok) return;
        const svg = new DOMParser().parseFromString(await response.text(), 'image/svg+xml');
        const labels = [...svg.querySelectorAll('text, title, desc, foreignObject')]
            .map(node => node.textContent.replace(/\\s+/g, ' ').trim()).filter(Boolean);
        const unique = [...new Set(labels)];
        if (unique.length >= 3) out[src] = unique.slice(0, 80).join(' · ');
    };
    const timeout = new Promise(resolve => setTimeout(resolve, limit));
    await Promise.race([Promise.allSettled(images.map(read)), timeout]);
    return out;
}"""


async def svg_labels(page: Page, base: str, limit_ms: float) -> dict[str, str]:
    """Labels keyed by the cleaned image URL the Markdown emitter will look up."""
    if limit_ms <= 0:
        return {}
    try:
        found: dict[str, str] = await run(page, _LABELS, min(3000.0, limit_ms))
    except Error as exc:
        label = browser_error_label(exc)
        log.debug("Diagram labels unavailable (%s)", label)
        return {}
    return {clean_url(src, base) or src: text for src, text in found.items()}
