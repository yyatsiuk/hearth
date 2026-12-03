"""Count readable items a page appended during the bounded scroll pass."""

from dataclasses import dataclass

from hearth.output.warning_text import INCOMPLETE


@dataclass(frozen=True, slots=True)
class ScrollGrowth:
    initial_height: int = 0
    final_height: int = 0
    viewport_end: float = 0
    items: int = 0
    added_text: bool = False

    def warnings(self, words: int) -> tuple[str, ...]:
        if not words or self.final_height <= max(self.initial_height, self.viewport_end):
            return ()
        if self.items:
            return (f"{INCOMPLETE}the list grew while scrolling ({self.items:,} items observed).",)
        if self.added_text:
            return (f"{INCOMPLETE}the page added text while scrolling ({words:,} words read).",)
        return ()


# Remember one appended block per parent in the reader's isolated world. Compare only
# displayed siblings of that block when the page ends below where the reader stopped.
OBSERVE_ITEMS = """() => {
    const parents = new Map();
    const height = () => document.documentElement?.scrollHeight || 0;
    const initial = height();
    const observer = new MutationObserver(records => {
        for (const record of records) {
            if (record.removedNodes.length || !record.target.isConnected) continue;
            for (const el of record.addedNodes) {
                if (el.nodeType === Node.ELEMENT_NODE
                    && el.matches('div,article,li,tr,section,blockquote,p,[role=listitem]')
                    && !el.closest('header,nav,aside,footer,dialog,[role=navigation],'
                        + '[role=complementary]') && (!parents.has(record.target)
                        || el.previousElementSibling?.tagName === el.tagName)) {
                    parents.set(record.target, {example:el, observedEnd:scrollY + innerHeight});
                }
            }
        }
    });
    observer.observe(document, {childList:true, subtree:true});
    globalThis.finishScrollCount = () => {
        observer.disconnect();
        delete globalThis.finishScrollCount;
        const end = height(), viewport = scrollY + innerHeight;
        const shown = el => el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})
            && el.innerText?.trim();
        let items = 0, text = false;
        if (end > Math.max(initial, viewport)) for (const [parent, update] of parents) {
            const {example, observedEnd} = update;
            if (!example.isConnected || !shown(example)) continue;
            const bottom = example.getBoundingClientRect().bottom;
            // An earlier batch can finish near the top of a long, otherwise static
            // article. Both the added content and the viewport where it arrived matter.
            const extendedEnd = scrollY + bottom > initial;
            if (bottom <= 0 || observedEnd < scrollY - 1
                || (!extendedEnd && observedEnd < initial - 1)) continue;
            text ||= extendedEnd;
            const semantic = ['[role=listitem]', 'li', 'tr', 'article']
                .find(selector => example.matches(selector));
            const siblings = Array.from(parent.children).filter(shown);
            const peers = siblings.filter(el => semantic ? el.matches(semantic)
                : el.tagName === example.tagName);
            // CSS often alternates on rows and list items. Generic blocks with mixed
            // classes have no reliable item count; only report their text growth.
            if (peers.length >= 2 && (semantic || peers.every(el =>
                el.className === example.className))) items = Math.max(items, peers.length);
        }
        return [initial, end, viewport, items, text];
    };
}"""
