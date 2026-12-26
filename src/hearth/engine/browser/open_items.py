"""Open the closed items of a reference page (`closed_items.py`) and read what the page then shows.

Their shape is not enough to read them: a page could keep text there that a person never sees.
So the names are clicked, and only what is then on the screen is read, from a second capture. A
block that stays hidden after the click stays out.

Only a public page in Hearth's own Chrome is clicked, never the reader's signed-in browser, where
the reply names the closed items instead.

A click may only change what the page shows. From the first click until the tab is closed, the
page's own ways to open a window or a dialog, to send a form and to go back are switched off
(`_QUIET`), a navigation is cancelled, and a request that is not a plain read is refused
(`BrowserFetch.reads_only`). So the clicks are the last thing the tab is asked for. A page that has
opened a socket is not clicked: a message on it is no request. A page that answers with a dialog of
its own, or that no longer shows every word it showed before, is left as it was first captured.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from urllib.parse import urldefrag

from playwright.async_api import Error, Page
from pydantic import TypeAdapter

from hearth.engine.browser.closed_items import (
    ClosedItems,
    Place,
    buttons_note,
    closed_items,
    places,
    shown_words,
    unread_note,
)
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.page_script import run
from hearth.engine.browser.reader_world import reader_world
from hearth.engine.snapshot.page import PageSnapshot

log = logging.getLogger(__name__)

# The most one page may cost: this many clicks and this long, then one more capture, which may take
# three times as long as the first.
_CLICKS = 400
_MAX_S = 3.0
# The least that opens anything and leaves time for the second capture.
_LEAST_S = 0.5

# Runs in the page's own world, where its handlers look these up.
_QUIET = """() => {
    const nothing = () => null;
    for (const name of ['open', 'alert', 'confirm', 'prompt', 'print']) window[name] = nothing;
    navigator.sendBeacon = () => false;
    const [form, dialog] = [HTMLFormElement.prototype, HTMLDialogElement.prototype];
    History.prototype.back = History.prototype.forward = History.prototype.go = nothing;
    form.submit = form.requestSubmit = dialog.show = dialog.showModal = nothing;
}"""

# For each group: try two items. When one opens, open the others too. In a group that shows one item
# at a time, each is held open once it has stayed on the screen by itself.
_OPEN = r"""async (given, budget, most) => {
    const end = performance.now() + budget;
    const address = location.href, state = history.state, [left, top] = [scrollX, scrollY];
    const shown = e => e.isConnected && e.getClientRects().length > 0
        && e.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
    const frame = () => new Promise(resolve => {
        const timer = setTimeout(resolve, 50);
        requestAnimationFrame(() => { clearTimeout(timer); resolve(); });
    });
    const until = async (done, ms) => {
        const stop = Math.min(end, performance.now() + ms);
        while (!done() && performance.now() < stop) await frame();
        return done();
    };
    const control = 'button,[role="button"],summary,a[href^="#"],[aria-expanded]';
    const leaves = e => {
        const link = e.closest('a[href]'), button = e.closest('button,input');
        return !!link && !/^(#|javascript:)/i.test(link.getAttribute('href'))
            || !!button && !!button.form && button.type === 'submit'
            || !!e.closest('[aria-haspopup]:not([aria-haspopup="false"]),[disabled]');
    };
    let restoring = false;
    const stay = event => {
        if (!restoring && !event.hashChange && event.cancelable) event.preventDefault();
    };
    const unsent = event => { event.preventDefault(); event.stopImmediatePropagation(); };
    const targets = name => [...(name.matches(control) ? [name] : []),
        ...name.querySelectorAll(control), name].filter(e => shown(e) && !leaves(e));
    let clicks = 0;
    const spent = () => clicks >= most || performance.now() >= end;
    const press = (name, way) => {
        const found = targets(name);
        if (spent() || !found.length || way < 0 && found.length < 2) return false;
        clicks++;
        found.at(way).click();
        return true;
    };
    const dialogs = () => [...document.querySelectorAll(
        'dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')].filter(shown).length;
    const before = dialogs();
    const calm = () => { if (dialogs() > before) throw new Error('A click opened a dialog'); };
    async function open(items) {
        // The first control in the name, or the name itself where the whole row takes the click.
        let way = null;
        const tried = items.slice(0, 2);
        for (const [name, body] of tried) {
            for (const each of way === null ? [0, -1] : [way]) {
                if (press(name, each) && await until(() => shown(body), 250)) { way = each; break; }
            }
        }
        calm();
        if (way === null) return [0, spent()];
        const single = tried.length === 2 && shown(tried[1][1]) && !shown(tried[0][1]);
        const held = single ? [[tried[1][1], getComputedStyle(tried[1][1]).display]] : [];
        for (const [name, body] of single ? [tried[0], ...items.slice(2)] : items.slice(2)) {
            if (spent()) break;
            if (shown(body) || !press(name, way) || !single) continue;
            await frame(); await frame();
            if (shown(body)) held.push([body, getComputedStyle(body).display]);
        }
        if (!single) await until(() => items.every(([, body]) => shown(body)), 250);
        for (const [body, display] of held) body.style.setProperty('display', display, 'important');
        calm();
        const opened = items.filter(([, body]) => shown(body)).length;
        return [opened, opened < items.length && spent()];
    }
    navigation.addEventListener('navigate', stay);
    addEventListener('submit', unsent, true);
    const counts = [];
    try {
        // Only the very elements the reading of the capture picked, found by their place and
        // checked by the text of the name. One that is not there any more is left alone.
        const letters = e => e.textContent.replace(/\s+/g, '');
        const element = path => path.reduce((e, at) => e?.children[at], document);
        const groups = JSON.parse(given).map(places => {
            const found = places.map(place => {
                const inside = element(place.holder)?.children;
                const [name, body] = [inside?.[place.name], inside?.[place.block]];
                return name && body && letters(name) === place.text ? [name, body] : null;
            }).filter(Boolean);
            return [found.length < places.length, found.filter(([, body]) => !shown(body))];
        });
        for (const [gone, items] of groups) {
            const [opened, cut] = spent() ? [0, true] : await open(items);
            counts.push([opened, cut || gone, cut && clicks < most]);
        }
    } finally {
        // Both listeners stay: a handler may act late, while the page is captured again.
        restoring = true;
        if (location.href !== address) history.replaceState(state, '', address);
        restoring = false;
        scrollTo({left, top, behavior: 'instant'});
    }
    return counts;
}"""
# Of each group: the items opened, whether some were left closed, and whether time was the reason.
_OUTCOMES = TypeAdapter(list[tuple[int, bool, bool]])


async def _opened(
    page: Page, groups: list[list[Place]], seconds: float
) -> list[tuple[int, bool, bool]]:
    given = json.dumps([[asdict(place) for place in group] for group in groups])
    async with asyncio.timeout(seconds), reader_world(page) as world:
        await run(page, _QUIET)
        outcomes = await world.evaluate(_OPEN, given, (seconds - 0.2) * 1000, _CLICKS)
    return _OUTCOMES.validate_python(outcomes)


def _left(
    closed: list[ClosedItems],
    apart: list[list[str]],
    outcomes: list[tuple[int, bool, bool]],
    seconds: float,
) -> str:
    """The note on items nobody could try: cut off by a limit, gone, or inside a shadow root."""
    left = [
        group if cut else ClosedItems(names=names)
        for group, names, (_, cut, _) in zip(closed, apart, outcomes, strict=True)
    ]
    # After the full time a page gets, or all its clicks, a later read would end the same.
    late = seconds < _MAX_S and any(late for _, _, late in outcomes)
    return unread_note(left, again=late)


async def _clicked(
    page: Page,
    snapshot: PageSnapshot,
    capture_again: Callable[[], Awaitable[PageSnapshot]],
    closed: list[ClosedItems],
    seconds: float,
    capture_s: float,
) -> tuple[PageSnapshot, str]:
    try:
        found = await asyncio.to_thread(places, snapshot.root, closed)
        outcomes = await _opened(page, [placed for placed, _ in found], seconds)
        log.debug("Closed items opened, cut short: %s", outcomes)
        left = _left(closed, [names for _, names in found], outcomes, seconds)
        if not any(opened for opened, _, _ in outcomes):
            return snapshot, left  # variants, hover cards, text the page never shows
        async with asyncio.timeout(capture_s):
            again = await capture_again()
    except (TimeoutError, Error, ValueError) as exc:
        log.debug("Could not open the page's closed items", exc_info=True)
        return snapshot, unread_note(closed, again=isinstance(exc, TimeoutError))
    lost = shown_words(snapshot.root) - shown_words(again.root)
    # A name can link to its own place in the page. The address is put back after the clicks, but
    # Playwright may hear of that later than the page is read.
    moved = urldefrag(again.final_url).url != urldefrag(snapshot.final_url).url
    if not moved and not lost:
        return replace(again, final_url=snapshot.final_url), left
    log.debug("The first capture stays: moved %s, %d words were gone", moved, lost.total())
    return snapshot, unread_note(closed)


async def read_closed_items(
    page: Page,
    reader: BrowserFetch,
    snapshot: PageSnapshot,
    capture_again: Callable[[], Awaitable[PageSnapshot]],
    deadline: float,
    *,
    took: float,
    may_click: bool,
) -> tuple[PageSnapshot, str]:
    """The page with its closed items open, and a note on text that was left out.

    The first capture `took` this many seconds. Half of the time left stays for the reading, so a
    page too slow for a second capture keeps the first one.
    """
    groups = await asyncio.to_thread(closed_items, snapshot.root)
    if not groups:
        return snapshot, await asyncio.to_thread(buttons_note, snapshot.root)
    spare = (deadline - time.monotonic()) / 2
    seconds = min(_MAX_S, spare - 2 * took)
    closed = list(groups.values())
    if not may_click or reader.socket_opened:
        return snapshot, unread_note(closed)
    if seconds < _LEAST_S:
        return snapshot, unread_note(closed, again=True)
    reader.reads_only = True
    capture_s = min(spare - seconds, max(_LEAST_S, 3 * took))
    return await _clicked(page, snapshot, capture_again, closed, seconds, capture_s)
