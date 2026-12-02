"""Observe actual numeric rewrites without polling every number on a static page."""

from dataclasses import dataclass

from hearth.engine.reader_world import ReaderWorld


@dataclass(frozen=True, slots=True)
class NumberReading:
    node_id: int
    text: str
    warning: str


# Runs in the reader's isolated world. JS timers can replace a text node on every frame
# even when rounding shows the same digit. Look at the writes after seeing a value change.
WATCH_NUMBERS = r"""() => {
    const numbers = new Map();
    const excluded = 'nav,footer,button,select,textarea,script,style,pre,code,[hidden]';
    const numeric = /^[+\u2212-]?\s*\p{Sc}?\s*\p{Nd}[\p{Nd}.,'\u2019\s]*\s*[%‰\p{Sc}]?$/u;
    const isNumber = s => s && s.length <= 48 && numeric.test(s.trim());
    const shown = el => el.isConnected && el.getClientRects().length
        && el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
    const observer = new MutationObserver(records => {
        for (const r of records) {
            const chars = r.type === 'characterData';
            const el = chars ? r.target.parentElement : r.target;
            if (!el || el.childNodes.length !== 1 || el.firstChild.nodeType !== Node.TEXT_NODE)
                continue;
            const old = chars ? r.oldValue : r.removedNodes.length === 1
                && r.removedNodes[0].nodeType === Node.TEXT_NODE && r.removedNodes[0].data;
            const next = el.firstChild.data;
            if (!isNumber(next) || !isNumber(old)) continue;
            if (!numbers.has(el) && (next === old || numbers.size >= 32 || el.closest(excluded)))
                continue;
            const now = performance.now();
            const previous = numbers.get(el);
            numbers.set(el, {last: now, quiet: previous
                ? Math.max(300, Math.min(1500, 2 * (now - previous.last))) : 600});
        }
    });
    observer.observe(document, {childList:true, characterData:true, characterDataOldValue:true,
        subtree:true});
    // Wait three ordinary samples after fast rewrites, longer for a slower observed
    // cadence. Neither the settle cap nor the scroll cap is extended.
    const changing = el => {
        const stamp = numbers.get(el);
        return stamp && performance.now() - stamp.last < stamp.quiet && shown(el);
    };
    const label = el => {
        const sibling = el.previousSibling;
        const previous = sibling?.textContent.trim() || el.previousElementSibling?.innerText;
        return [el.getAttribute('aria-label'), previous, el.id, el.tagName].map(
            s => s?.replace(/\s+/g, ' ').trim()).find(s => s && s.length <= 100 && !isNumber(s))
            || 'number';
    };
    const zero = s => /^[-+]?0+(?:[.,]0+)?$/.test(s.trim());
    const inView = el => {
        const r = el.getBoundingClientRect();
        return r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
    };
    let declared;
    const widgets = () => {
        if (declared) return declared;
        if (!document.body || document.readyState === 'loading') return [];
        // Numeric headings on a page that loads a counter library can still be zero
        // while the app fetches its input. Ordinary zeroes in prose and tables stay put.
        const sources = 'script[src*="countup" i],script[src*="count-up" i]';
        const scripts = document.querySelectorAll(sources);
        const library = [...scripts].some(el => /(?:^|\/)count-?up(?:[.-][\w.-]+)?\.m?js$/i
            .test(el.src.split(/[?#]/)[0]));
        const marked = '[data-count-on-scroll],[data-counter-on-scroll],'
            + '[data-countup],[data-count-to]';
        const target = ':is(h1,h2,h3,h4,h5,h6):is([id*="target" i],[id*="counter" i])';
        const selector = marked + (library ? ',' + target : '');
        declared = [];
        for (const el of document.querySelectorAll(selector)) {
            if (!el.childElementCount && isNumber(el.textContent) && shown(el)
                && !el.closest(excluded)) declared.push(el);
            if (declared.length === 32) break;
        }
        return declared;
    };
    const waiting = el => zero(el.textContent) && !numbers.has(el);
    const reads = [];
    return {
        pending: () => [...numbers.keys()].some(changing)
            || widgets().some(el => waiting(el) && shown(el) && inView(el)),
        nodes: reads,
        finish: scroll => {
            observer.disconnect();
            const results = [];
            const add = (el, text, warning) => {
                reads.push(el);
                results.push({text, warning});
            };
            for (const el of new Set([...numbers.keys(), ...widgets()])) {
                if (!shown(el) || !isNumber(el.textContent)) continue;
                const value = el.textContent.trim();
                if (changing(el)) add(el, '[value still changing]',
                    'Could not confirm the final value of ' + label(el)
                        + ': it was still changing.');
                else if (widgets().includes(el)) {
                    // Scroll-triggered counters can reset on leaving the viewport.
                    if (waiting(el) || (zero(value) && !inView(el))) add(el, '[value unconfirmed]',
                        'The counter for ' + label(el) + ' did not show a confirmed value.');
                    else if (scroll && numbers.has(el)) add(el, value, '');
                }
            }
            return results;
        }
    };
}"""


async def finish_numbers(world: ReaderWorld, *, scroll: bool) -> tuple[NumberReading, ...]:
    """Resolve only changed fields to snapshot node IDs, before resetting the scroll."""
    results = await world.evaluate(
        """scroll => {
            const results = globalThis.hearthNumbers?.finish(!!scroll) || [];
            if (!results.length) delete globalThis.hearthNumbers;
            if (scroll) window.scrollTo({top: 0, left: 0, behavior: 'instant'});
            return results;
        }""",
        int(scroll),
    )
    readings = []
    for i, result in enumerate(results):
        reply = await world.session.send(
            "Runtime.callFunctionOn",
            {
                "executionContextId": world.context_id,
                "functionDeclaration": """i => {
                    const nodes = globalThis.hearthNumbers.nodes;
                    if (i + 1 === nodes.length) delete globalThis.hearthNumbers;
                    return nodes[i];
                }""",
                "arguments": [{"value": i}],
            },
        )
        remote = reply["result"]["objectId"]
        try:
            node = await world.session.send("DOM.describeNode", {"objectId": remote, "depth": 0})
            readings.append(
                NumberReading(node["node"]["backendNodeId"], result["text"], result["warning"])
            )
        finally:
            await world.session.send("Runtime.releaseObject", {"objectId": remote})
    return tuple(readings)
