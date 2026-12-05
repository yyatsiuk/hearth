"""Observe readable batches and a list's trailing loader during the bounded scroll."""

import json
from dataclasses import dataclass

from hearth.engine.browser.reader_world import ReaderWorld
from hearth.engine.browser.scroll_activity import GROWTH_QUIET_S
from hearth.engine.detect.verdict import LOADING_TEXT
from hearth.output.warning_text import INCOMPLETE


@dataclass(frozen=True, slots=True)
class ScrollGrowth:
    items: int = 0
    added_text: bool = False
    grew_last_step: bool = False
    loading_items: int = 0
    pending_data: bool = False
    capped_before_end: bool = False

    def warnings(self, words: int) -> tuple[str, ...]:
        growing = self.added_text and (
            self.grew_last_step or self.pending_data or self.capped_before_end
        )
        if not words or not (self.loading_items or growing):
            return ()
        count = self.loading_items or self.items
        observed = f"{count:,} items observed" if count else f"{words:,} words read"
        return (
            f"{INCOMPLETE}{observed} while scrolling. Stopped at the scroll limit. More may load.",
        )


async def finish_scroll_count(
    world: ReaderWorld, *, capped: bool, pending_data: bool
) -> ScrollGrowth:
    items, text, last_step, loading, capped_before_end = await world.evaluate(
        "(ms, pending, capped) => globalThis.finishScrollCount(ms, pending, capped)",
        GROWTH_QUIET_S * 1000,
        pending_data,
        capped,
    )
    return ScrollGrowth(items, text, last_step, loading, pending_data, capped_before_end)


OBSERVE_ITEMS = """() => {
    const parents = new Map();
    const height = () => document.documentElement?.scrollHeight || 0;
    const initial = height();
    let step = 0, stepHeight = initial, settling = false;
    globalThis.scrollOneViewport = () => {
        step++;
        stepHeight = height();
        window.scrollBy({top: innerHeight, behavior: 'instant'});
    };
    globalThis.endScrollSteps = () => {
        settling = true;
        delete globalThis.endScrollSteps;
    };
    const chrome = 'header,nav,aside,footer,dialog,[role=navigation],[role=banner],'
        + '[role=contentinfo],[role=complementary],[role=dialog],[role=alertdialog],'
        + '[aria-modal=true]';
    const visible = el => el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true});
    const shown = el => {
        if (el.closest(chrome) || !visible(el) || !el.innerText?.trim()) return false;
        if (!el.querySelector(chrome)) return true;
        // A newly appended wrapper can contain only a menu or dialog.
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
            const node = walker.currentNode;
            if (node.textContent.trim() && !node.parentElement.closest(chrome)
                && visible(node.parentElement)) return true;
        }
        return false;
    };
    const blocks = 'div,article,li,tr,section,blockquote,p,[role=listitem]';
    const isBlock = el => el.nodeType === Node.ELEMENT_NODE && el.matches(blocks);
    const observer = new MutationObserver(records => {
        for (const record of records) {
            if (!record.target.isConnected) continue;
            // Replacing the list markup can append rows or just redraw the same ones.
            if (record.removedNodes.length && Array.from(record.addedNodes).filter(isBlock).length
                <= Array.from(record.removedNodes).filter(isBlock).length) continue;
            for (const el of record.addedNodes) {
                if (isBlock(el) && !el.closest(chrome)
                    && (!parents.has(record.target)
                        || el.previousElementSibling?.tagName === el.tagName)) {
                    parents.set(record.target, {example:el, observedEnd:scrollY + innerHeight,
                        step, settling, at:performance.now()});
                }
            }
        }
    });
    observer.observe(document, {childList:true, subtree:true});
    const peers = (example, marker = null) => {
        const semantic = ['[role=listitem]', 'li', 'tr', 'article'].find(s => example.matches(s));
        const siblings = Array.from(example.parentElement.children).filter(el => el !== marker
            && (semantic ? el.matches(semantic) : el.tagName === example.tagName) && shown(el));
        // Semantic rows can alternate classes; mixed generic blocks have no reliable count.
        const alike = semantic || siblings.every(el => el.className === example.className);
        return siblings.length >= 2 && alike ? siblings.length : 0;
    };
    // Without a witnessed append, require rows or repeated cards beside the loading signal.
    const rowTypes = 'li,tr,article,[role=listitem],div[class],section[class]';
    const listCount = (el, marker) => el?.matches(rowTypes) ? peers(el, marker) : 0;
    const previousShown = el => {
        while (el && (el.matches(chrome) || !visible(el))) el = el.previousElementSibling;
        return el;
    };
    const loadingItems = (pendingData, atEnd) => {
        const root = document.querySelector('main,[role=main]') || document.body;
        if (!root || root.closest(chrome) || !visible(root)) return 0;
        let tail = root, next;
        while ((next = previousShown(tail.lastElementChild))) tail = next;
        if (tail.closest('pre,code')) return 0;
        if (new RegExp(__LOADING__, 'iu').test(tail.innerText?.trim()) && shown(tail)) {
            // A marker can follow the last row or the whole list, with wrappers around its label.
            for (let marker = tail; marker !== root; marker = marker.parentElement) {
                const previous = previousShown(marker.previousElementSibling);
                if (previous) return listCount(previous, marker)
                    || listCount(previousShown(previous.lastElementChild), marker);
            }
        } else if (pendingData && atEnd) {
            // An unrelated fetch can run beside a finished list. Before any append,
            // require the list itself to report that it is waiting for the response.
            for (let row = tail; row !== root; row = row.parentElement) {
                if (row.parentElement.getAttribute('aria-busy') !== 'true') continue;
                const count = listCount(row);
                if (count) return count;
            }
        }
        return 0;
    };
    globalThis.finishScrollCount = (quietMs, pendingData, capped) => {
        observer.disconnect();
        delete globalThis.scrollOneViewport;
        delete globalThis.endScrollSteps;
        delete globalThis.finishScrollCount;
        const end = height(), viewport = scrollY + innerHeight;
        const cappedBeforeEnd = capped && viewport < end - 1;
        let items = 0, text = false, lastStep = false;
        if (end > initial) for (const update of parents.values()) {
            const {example, observedEnd, step:appended, settling:after, at} = update;
            if (!example.isConnected || !shown(example)) continue;
            const bottom = example.getBoundingClientRect().bottom;
            // At a cap, an earlier batch can still extend past the last viewport.
            // Ignore updates already passed or within the original article.
            if (bottom <= 0 || (!cappedBeforeEnd && observedEnd < scrollY - 1)
                || (scrollY + bottom <= initial && observedEnd < initial - 1)) continue;
            // A timer can append the final batch during the quiet wait. Count that as still
            // growing if the pass ended before the full stability window had elapsed.
            const fresh = appended === step && end > stepHeight
                && (!after || performance.now() - at < quietMs);
            text = true;
            lastStep ||= fresh;
            if (fresh || pendingData || cappedBeforeEnd) items = Math.max(items, peers(example));
        }
        const loading = step && (text || viewport >= initial - 1)
            ? loadingItems(pendingData, viewport >= end - 1) : 0;
        return [items, text, lastStep, loading, cappedBeforeEnd];
    };
}""".replace("__LOADING__", json.dumps(LOADING_TEXT))
