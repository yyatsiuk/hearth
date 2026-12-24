"""Give the page a second chance to show prose the scroll pass outran.

Many sites hold each block of an article at opacity 0 and fade it in once, when an observer
reports it inside part of the window. The pass moves a whole window at a time: a block that
stops outside that part, or between two frames of a busy machine, is never reported, stays at
opacity 0 and is left out as hidden text: on one large company blog, a quarter to three quarters
of an article, whole sections from its middle.

Each such block is brought into view, and only what the page then shows is read: text a page
keeps invisible for good stays out (extract/text_leaf.py).
"""

import logging
import time

from hearth.engine.browser.reader_world import ReaderWorld
from hearth.models import Mode

log = logging.getLogger(__name__)

# A fade may start after a stagger delay (0.4 s has been seen).
_WAIT_MS = 500
# Text that is hidden for good costs two waits, not one for each block.
_MISSES = 2
_MAX_S = 3.0

_REVEAL = """async (mode, budget, wait, misses) => {
    const end = performance.now() + budget;
    const skipped = 'button,svg,script,style,template,noscript,head,dialog'
        + (mode === 'main' ? ',nav,footer' : '');
    const zero = element => Number(getComputedStyle(element).opacity) === 0;
    const waiting = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT, element => {
        if (element.matches(skipped)) return NodeFilter.FILTER_REJECT;
        const style = getComputedStyle(element);
        if (style.display === 'none') return NodeFilter.FILTER_REJECT;
        if (Number(style.opacity) !== 0) return NodeFilter.FILTER_SKIP;
        // Overlays, tooltips and the buttons of a widget are laid over the text, not in it.
        const box = element.getBoundingClientRect();
        if (!['absolute', 'fixed'].includes(style.position) && style.visibility === 'visible'
            && box.width > 1 && box.height > 1 && element.textContent.trim().length >= 80) {
            waiting.push(element);
        }
        return NodeFilter.FILTER_REJECT;
    });
    while (walker.nextNode());
    if (!waiting.length) return [0, 0];
    const [left, top] = [scrollX, scrollY];
    const pause = () => new Promise(resolve => {
        const timer = setTimeout(resolve, 50);
        requestAnimationFrame(() => { clearTimeout(timer); resolve(); });
    });
    let missed = 0;
    for (const element of waiting) {
        if (missed >= misses || performance.now() >= end) break;
        if (!zero(element)) continue;
        element.scrollIntoView({block: 'start', inline: 'nearest', behavior: 'instant'});
        const until = Math.min(end, performance.now() + wait);
        while (zero(element) && performance.now() < until) await pause();
        missed = zero(element) ? missed + 1 : 0;
    }
    scrollTo({left, top, behavior: 'instant'});
    return [waiting.length, waiting.filter(element => !zero(element)).length];
}"""


async def reveal_rest(world: ReaderWorld, mode: Mode, deadline: float) -> None:
    """Bring prose that is still at opacity 0 after the scroll pass into view, block by block."""
    budget = min(_MAX_S, deadline - time.monotonic())
    if budget <= 0:
        return
    waiting, shown = await world.evaluate(_REVEAL, mode, budget * 1000, _WAIT_MS, _MISSES)
    if waiting:
        log.debug("Blocks at opacity 0 after the scroll pass: %d, shown now: %d", waiting, shown)
