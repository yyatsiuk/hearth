"""Observe actual numeric rewrites without polling every number on a static page."""

from dataclasses import dataclass

from hearth.engine.browser.reader_world import ReaderWorld


@dataclass(frozen=True, slots=True)
class NumberReading:
    node_id: int
    text: str
    warning: str


# Runs in the reader's isolated world. JS timers can replace a text node on every frame
# even when rounding shows the same digit. Look at the writes after seeing a value change.
WATCH_NUMBERS = r"""mode => {
    // Keep direct references only to the small sampling set. Overflow history is weak:
    // replacing a DOM subtree does not keep its counters alive.
    const numbers = new WeakMap(), samples = new Set();
    let overflowUntil = 0;
    const excluded = 'button,select,textarea,script,style,pre,code,[hidden]'
        + (mode === 'main' ? ',nav,footer,[role="navigation"],[role="contentinfo"],'
            + '[role="banner"],[role="menu"],[role="dialog"]' : '');
    const omitted = el => {
        if (el.closest(excluded)) return true;
        if (mode !== 'main') return false;
        const aside = el.closest('aside,[role="complementary"]');
        if (!aside) return false;
        const content = 'main,[role="main"],article';
        return aside.getAttribute('aria-label')?.toLowerCase() === 'advertisement'
            || (!el.closest(content) && !!document.querySelector(content));
    };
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
            if (!numbers.has(el) && (next === old || omitted(el)))
                continue;
            const now = performance.now();
            const previous = numbers.get(el);
            const quiet = previous ? Math.max(300, Math.min(1500, 2 * (now - previous.last))) : 600;
            numbers.set(el, {last: now, quiet});
            if (samples.size < 32) samples.add(el);
            else if (!samples.has(el) && shown(el)) {
                overflowUntil = Math.max(overflowUntil, now + quiet);
            }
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
        declared = new Set();
        for (const el of document.querySelectorAll(selector)) {
            if (!el.childElementCount && isNumber(el.textContent) && shown(el)
                && !omitted(el)) declared.add(el);
        }
        return declared;
    };
    // A declared numeric target of zero confirms a stationary zero without any write.
    const unconfirmedZero = el => zero(el.textContent)
        && !zero(el.getAttribute('data-count-to') || '');
    const waiting = el => unconfirmedZero(el) && !numbers.has(el);
    const reads = [];
    return {
        pending: () => performance.now() < overflowUntil || [...samples].some(changing)
            || Array.from(widgets()).some(el => waiting(el) && shown(el) && inView(el)),
        reads,
        finish: scroll => {
            observer.disconnect();
            const declared = new Set(widgets());
            const add = (el, text, warning) => reads.push([el, text, warning]);
            const read = el => {
                if (!shown(el) || !isNumber(el.textContent)) return;
                const value = el.textContent.trim();
                if (changing(el)) add(el, '[value still changing]',
                    'Could not confirm the final value of ' + label(el)
                        + ': it was still changing.');
                else if (declared.has(el) && unconfirmedZero(el)
                    && (!numbers.has(el) || !inView(el))) {
                    add(el, '[value unconfirmed]',
                        'The counter for ' + label(el) + ' did not show a confirmed value.');
                } else if (scroll && numbers.has(el)) {
                    // Returning to the top may reset even an entirely unmarked scroll counter.
                    add(el, value, '');
                }
            };
            if (overflowUntil) {
                // Only on overflow: one pass over live elements, including all changes
                // beyond the sampling window, with no retained references to removed nodes.
                const walker = document.createTreeWalker(document, NodeFilter.SHOW_ELEMENT);
                for (let el; (el = walker.nextNode());) {
                    if (numbers.has(el) || declared.has(el)) read(el);
                }
            } else {
                for (const el of new Set([...samples, ...declared])) read(el);
            }
            return reads.length;
        }
    };
}"""


async def finish_numbers(world: ReaderWorld, *, scroll: bool) -> tuple[NumberReading, ...]:
    """Chrome serializes the backend IDs of a page of DOM references in one reply."""
    count = await world.evaluate(
        """scroll => {
            const count = globalThis.hearthNumbers?.finish(!!scroll) || 0;
            if (!count) delete globalThis.hearthNumbers;
            if (scroll) window.scrollTo({top: 0, left: 0, behavior: 'instant'});
            return count;
        }""",
        int(scroll),
    )
    readings = []
    for offset in range(0, count, 64):
        reply = await world.session.send(
            "Runtime.callFunctionOn",
            {
                "executionContextId": world.context_id,
                "functionDeclaration": """start => {
                    const reads = globalThis.hearthNumbers.reads;
                    if (start + 64 >= reads.length) delete globalThis.hearthNumbers;
                    return reads.slice(start, start + 64);
                }""",
                "arguments": [{"value": offset}],
                "serializationOptions": {
                    "serialization": "deep",
                    "maxDepth": 3,
                    "additionalParameters": {"maxNodeDepth": 0},
                },
            },
        )
        for entry in reply["result"]["deepSerializedValue"]["value"]:
            node, text, warning = entry["value"]
            readings.append(
                NumberReading(node["value"]["backendNodeId"], text["value"], warning["value"])
            )
    return tuple(readings)
