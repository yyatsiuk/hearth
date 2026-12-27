"""Bounded content quiescence; timing decisions are independent of Playwright."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from playwright.async_api import Page

from hearth.config import SettleSettings
from hearth.engine.browser.numeric_settle import WATCH_NUMBERS, finish_numbers
from hearth.engine.browser.page_script import wait_for_selector
from hearth.engine.browser.reader_world import ReaderWorld, reader_world
from hearth.engine.browser.scroll_activity import ScrollActivity
from hearth.engine.browser.scroll_items import OBSERVE_ITEMS, ScrollGrowth, finish_scroll_count
from hearth.engine.browser.unrevealed import reveal_rest
from hearth.engine.browser.visibility import RevealTracker
from hearth.engine.detect.check_page import CHECK_SELECTOR
from hearth.engine.detect.facts import SECURITY_TITLE
from hearth.engine.detect.verdict import LOADING_PAGE
from hearth.engine.extract.page_completeness import EMPTY_RESULT, MARGIN, PENDING_MAIN
from hearth.engine.extract.wait_notice import NOTICE_MAX_CHARS, WAIT_TEXT
from hearth.engine.snapshot.articles import ArticleHistory
from hearth.engine.snapshot.numbers import NumberReading
from hearth.models import Mode


@dataclass(frozen=True, slots=True)
class Sample:
    length: int
    ready_state: str
    is_interstitial: bool
    elapsed: float
    is_pending: bool = False
    # Seconds since the read began settling; the load grace is spent once per read.
    settling: float | None = None


@dataclass(frozen=True, slots=True)
class SettleState:
    length: int | None = None
    stable: int = 0
    done: bool = False


@dataclass(frozen=True, slots=True)
class SettleResult:
    elapsed_ms: int
    visible_nodes: frozenset[int]
    articles: ArticleHistory = field(default_factory=ArticleHistory)
    scroll_ms: int = 0
    numbers: tuple[NumberReading, ...] = ()
    growth: ScrollGrowth = field(default_factory=ScrollGrowth)
    # Settling ended while an empty result was still shown and the page's data request, which
    # may fill it, had not answered: the reading is of a page that was not finished.
    awaiting_data: bool = False
    pending_at_capture: bool = False
    # The line that names closed items whose text was not read (closed_items.py).
    unread_items: str = ""
    # The characters the page showed when it was last sampled, for what comes later (late_text.py).
    shown: int | None = None


def is_ready(sample: Sample) -> bool:
    """Whether the page's own loading no longer stands between it and a stable read."""
    # Counted from the start of settling: the wait after the scroll pass used to start its
    # own 2.5 s, which a page that never loads (article-pg-startupideas) then spent twice.
    settling = sample.elapsed if sample.settling is None else sample.settling
    return sample.ready_state == "complete" or settling >= 2.5


def advance(state: SettleState, sample: Sample, settings: SettleSettings) -> SettleState:
    stable = (
        state.stable + 1
        if (
            state.length is not None
            and abs(sample.length - state.length) <= max(1, state.length * 0.01)
        )
        else 1
    )
    cap = settings.challenge_max_s if sample.is_interstitial else settings.max_s
    done = sample.elapsed >= cap or (
        not sample.is_interstitial
        and not sample.is_pending
        and is_ready(sample)
        and stable >= settings.stable_samples
    )
    return SettleState(sample.length, stable, done)


_SAMPLE = """(mode) => {
    // The first sample after scrolling separates later timer callbacks from the last step.
    globalThis.endScrollSteps?.();
    const numbers = globalThis.hearthNumbers ??= (__WATCH_NUMBERS__)(mode);
    const text = document.body?.innerText || '';
    const isDisplayed = element => {
        for (let parent = element; parent; parent = parent.parentElement) {
            const style = getComputedStyle(parent);
            if (style.display === 'none' || style.visibility !== 'visible'
                || Number(style.opacity) === 0 || style.contentVisibility === 'hidden') {
                return false;
            }
        }
        return true;
    };
    const main = [...document.querySelectorAll('main,[role="main"]')].find(isDisplayed) || null;
    const root = main || document.body;
    const chrome = 'a,nav,header,footer,[role="navigation"],[role="banner"],'
        + '[role="contentinfo"]';
    // How much text of its own the element shows, counted up to `enough` characters.
    // `skip` names what is not its own: the chrome, or also the page's margins.
    const readableLength = (element, enough, skip = chrome) => {
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
        const range = document.createRange();
        let node;
        let length = 0;
        while (length < enough && (node = walker.nextNode())) {
            // Breadcrumbs and surrounding chrome can precede the article (W&B LayerNorm eval).
            if (!/[\\p{L}\\p{N}]/u.test(node.textContent)
                || node.parentElement.closest(skip)) continue;
            range.selectNodeContents(node);
            const bounds = range.getBoundingClientRect();
            if (!bounds.width || !bounds.height) continue;
            if (isDisplayed(node.parentElement)) length += node.textContent.trim().length;
        }
        return length;
    };
    // Loading may continue after an SPA replaces its accessible spinner with an empty main.
    const hasReadableText = element => readableLength(element, 1) > 0;
    // Revision metadata may arrive before a separately requested article (e-Gov).
    // Only a data request already in flight can hold this otherwise stable shell.
    const article = main?.querySelector('article');
    const heading = article?.querySelector('h1');
    const title = heading?.innerText.trim();
    const body = heading ? article.innerText.trim() : '';
    const emptyArticle = heading && body.length < 160 && (!body || (title && body.endsWith(title)))
        && isDisplayed(article) && !article.closest('aside,nav,footer,[role="complementary"]');
    // A spinner with no role, label or text is still a spinner: something small that
    // animates without end while the page shows little text of its own (three pulsing dots
    // beside a maintenance notice: a W&B report read as 26 words, 2026-11-19). A large
    // endless animation is decoration, and a spinner below an article that is already
    // there (a feed that never finishes) does not hold the read.
    const spinning = root !== null && (emptyArticle || readableLength(root, 500) < 500)
        && (document.getAnimations?.() || []).some(animation => {
            const target = animation.effect?.target;
            if (animation.playState !== 'running' || !target?.getBoundingClientRect
                || animation.effect.getComputedTiming().iterations !== Infinity
                || target.closest(chrome + ',[role="dialog"],[aria-modal="true"]')) return false;
            const bounds = target.getBoundingClientRect();
            return bounds.width > 0 && bounds.height > 0 && bounds.width <= 160
                && bounds.height <= 160 && bounds.top < innerHeight && isDisplayed(target);
        });
    const selector = '[aria-busy="true"],[role="progressbar"]:not([aria-valuenow]),'
        + 'progress:not([value])';
    const indicators = root ? [root, ...root.querySelectorAll(selector)] : [];
    // A progress bar in a margin of the page (a related-articles aside, a footer widget) is not
    // what the main content waits for once that content is there: 500 characters of the body
    // outside the margins (an aside held a complete article for 8 s, 2026-12-20). Loaders in the
    // content, a busy main region and a full-page read keep their wait, and so does a short body:
    // length alone is no proof when a long introduction precedes a results table.
    const inMargin = element => {
        const margin = element.closest(__MARGIN__);
        return margin !== null && margin !== root && root.contains(margin);
    };
    const bodyIsThere = () => mode === 'main'
        && readableLength(root, 500, chrome + ',' + __MARGIN__) >= 500;
    const loading = indicators.some(element => element.matches(selector)
        && element.getClientRects().length > 0
        && element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
        && !(inMargin(element) && bodyIsThere()));
    // A page can say in its own words that its text is on the way ("wait a few seconds"), and a
    // law page was read as that notice, its whole text missing (2026-12-19). A short line only,
    // and only while the page shows little else: an article that mentions waiting is long.
    // A check page that reloads itself has no body for a moment: the sample must not throw.
    const waiting = root !== null && readableLength(root, 500) < 500
        && (main?.innerText || text).split(/\\n+/).some(line =>
            line.length <= __WAIT_LINE__ && new RegExp(__WAIT__, 'iu').test(line));
    return {length: text.length, ready: document.readyState, changingNumbers: numbers.pending(),
        awaitingData: emptyArticle
            || new RegExp(__EMPTY_RESULT__, 'im').test(main?.innerText || text),
        // A page can have no root at all during replacement; it is still pending below.
        height: document.documentElement?.scrollHeight ?? 0, viewport: innerHeight,
        // Lazy syntax editors may still show only a prompt after scrolling (Stripe article).
        pendingCode: root && [...root.querySelectorAll('pre')].some(element =>
            isDisplayed(element) && element.textContent.trim().length > 0
            && /^[\\s~$>#_]*$/.test(element.textContent)),
        // Tall sections with sparse text can be heading/skeleton placeholders (review fixture).
        // Reuse the bounded grace for reserved space, including sections already passed.
        pendingSections: root && [...root.querySelectorAll('section')].some(element => {
            if (!isDisplayed(element)) return false;
            const bounds = element.getBoundingClientRect();
            return bounds.width > 0 && bounds.height >= innerHeight / 2
                && bounds.top < innerHeight
                && element.innerText.trim().length < bounds.height / 10;
        }),
        // A navigation can commit its head before the parser has received any body.
        // A script-drawn page can show only its placeholder ("Loading ...") for seconds,
        // inside a main region or as the whole body (Redoc API references, docs.docker.com).
        // A shown status region that says only that, beside a toolbar (the Redoc demo), counts
        // too, on a page that shows little else (under 500 characters): an article with a
        // loader that never clears below it (a comments or feed widget) must not be held to
        // the cap. A screen-reader-only status (a 1 px box) does not hold the read either.
        pending: document.body === null || loading || spinning || waiting
            || (__PENDING_MAIN__)(root, isDisplayed, readableLength)
            || (main !== null && !hasReadableText(main))
            || [text, main?.innerText || '', ...(text.trim().length >= 500 ? []
                : [...document.querySelectorAll('[role="status"]')].filter(element => {
                    const bounds = element.getBoundingClientRect();
                    return bounds.width >= 50 && bounds.height >= 20 && isDisplayed(element);
                }).map(element => element.innerText))].some(shown =>
                new RegExp(__LOADING__, 'iu').test(shown.replace(/\\s+/g, ' ').trim())),
        challenge: /just a moment|checking your browser|verifying you are human/i
            .test(document.title)
            // A site's own check page by its title (detect.SECURITY_TITLE) that shows little
            // else. A JDM Shield page was captured in its 700 ms "Verified" state, before its
            // script posts the answer and loads the page (2026-11-30).
            || (new RegExp('^(?:' + __SECURITY_TITLE__ + ')$', 'iu')
                .test(document.title.trim().toLowerCase())
                && (root === null || readableLength(root, 600) < 600))
            // A proof-of-work check page by its product's markers (detect/check_page.py): its
            // script solves the work and loads the page, as a person's browser would wait
            // for it. One that asks for a click or a field cannot clear by waiting. A short
            // page only: a real page can keep a leftover script id.
            || (text.length < 3000 && document.querySelector(__CHECK_SELECTOR__) !== null
                && document.querySelector('canvas,button,input:not([type="hidden"])') === null)
    };
}"""

_SAMPLE = (
    _SAMPLE.replace("__WATCH_NUMBERS__", WATCH_NUMBERS)
    .replace("__LOADING__", json.dumps(LOADING_PAGE))
    .replace("__WAIT_LINE__", str(NOTICE_MAX_CHARS))
    .replace("__WAIT__", json.dumps(WAIT_TEXT))
    .replace("__SECURITY_TITLE__", json.dumps(SECURITY_TITLE))
    .replace("__CHECK_SELECTOR__", json.dumps(CHECK_SELECTOR))
    .replace("__EMPTY_RESULT__", json.dumps(EMPTY_RESULT))
    .replace("__MARGIN__", json.dumps(MARGIN))
    .replace("__PENDING_MAIN__", PENDING_MAIN)
)

_VIRTUAL_STREAM = """() => {
    const articles = [...document.querySelectorAll('article[id]')];
    if (articles.length < 2) return false;
    const prefixes = new Set(articles.map(element => element.id.replace(/\\d+$/, '')));
    // Numbered heading-only placeholders identify a cloaked thread (Discourse PEP 703).
    return [...document.querySelectorAll('[id]')].some(element => {
        if (element.tagName === 'ARTICLE' || !/\\d+$/.test(element.id)
            || !prefixes.has(element.id.replace(/\\d+$/, ''))) return false;
        const headings = [...element.querySelectorAll('h1,h2,h3,h4,h5,h6')];
        return headings.length && element.textContent.trim()
            === headings.map(heading => heading.textContent.trim()).join('').trim();
    });
}"""


async def _quiesce(  # noqa: PLR0913 - separate bounded observations before and after scrolling
    world: ReaderWorld,
    settings: SettleSettings,
    deadline: float,
    *,
    mode: Mode = "main",
    activity: ScrollActivity | None = None,
    before_scroll: bool = False,
    stop_on_check: Callable[[], bool] | None = None,
    data_pending: Callable[[], bool] | None = None,
    only_external_data: Callable[[], bool] | None = None,
    origin: float | None = None,
) -> bool:
    """Wait for the page to be still; whether it ended awaiting data behind an empty result."""
    start = time.monotonic()
    # When the read began settling; the load grace counts from there (see is_ready).
    origin = start if origin is None else origin
    state = SettleState()
    awaiting = False
    # One fewer stable sample suffices on either side of a scroll pass, never both unobserved:
    # - before it, for a page past its load wait that will be scrolled, because the final quiescence
    #   repeats the window and holds 600 ms after any growth the pass causes;
    # - after it, when the whole pass was inert (no request, text or height change, or
    #   placeholder section), so the page has already been still since the pre-scroll sample.
    early = max(2, settings.stable_samples - 1)
    while not state.done and time.monotonic() < deadline:
        data = await world.evaluate(_SAMPLE, mode)
        scroll_pending = activity is not None and activity.pending(
            data["length"], data["height"], data["pendingSections"]
        )
        awaiting = _awaiting_data(data, data_pending)
        # A quiet empty page can make an unrelated long-lived request. Give an external
        # API the ordinary load grace, then report the unfinished read without caching it.
        holds = awaiting and not (
            only_external_data and time.monotonic() - origin >= 2.5 and only_external_data()
        )
        pending = (
            data.get("changingNumbers", False)
            or data.get("pending", False)
            or holds
            or (activity is not None and data.get("pendingCode", False))
            or scroll_pending
        )
        now = time.monotonic()
        sample = Sample(
            data["length"],
            data["ready"],
            data["challenge"],
            now - start,
            is_pending=pending,
            settling=now - origin,
        )
        state = advance(state, sample, settings)
        if sample.is_interstitial and state.stable >= 2 and stop_on_check and stop_on_check():
            raise TimeoutError("Repeated check still present")
        # Empty shells get a brief grace; explicit loading indicators use the full bounded wait.
        if not data["length"] and time.monotonic() - start < min(2.5, settings.max_s):
            state = SettleState(state.length, state.stable, False)
        elif (
            state.stable >= early
            and is_ready(sample)
            and not data["challenge"]
            and not pending
            and (
                (before_scroll and data["height"] > data["viewport"])
                or (activity is not None and activity.inert)
            )
        ):
            state = SettleState(state.length, state.stable, True)
        if not state.done:
            # Sample promptly while loading too; readiness and all loading graces still gate exit.
            interval = settings.sample_ms / 1000
            if not data["challenge"]:
                interval = min(interval, 0.1)
            await asyncio.sleep(min(interval, max(0, deadline - time.monotonic())))
    return awaiting


def _awaiting_data(sample: dict[str, Any], data_pending: Callable[[], bool] | None) -> bool:
    """An empty result is shown while the page's own data request has not finished."""
    return bool(sample.get("awaitingData")) and data_pending is not None and data_pending()


_STEP = """timeout => new Promise(resolve => {
    // Smooth CSS scrolling can keep the pass from reaching later viewports.
    globalThis.scrollOneViewport();
    const atBottom = () => scrollY + innerHeight >= (document.documentElement?.scrollHeight ?? 0);
    const before = atBottom();
    // Loading another page of a thread can move the bottom after the scroll event.
    const done = () => resolve(before && atBottom());
    const timer = setTimeout(done, timeout);
    requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(timer); done(); }));
})"""


async def _render_scroll(world: ReaderWorld, deadline: float) -> None:
    # Two frames let scroll handlers and intersection observers paint without a fixed pause.
    # The timer bounds waiting if a hidden document does not receive animation frames.
    await world.evaluate(
        """timeout => new Promise(resolve => {
            const timer = setTimeout(resolve, timeout);
            requestAnimationFrame(() => requestAnimationFrame(() => {
                clearTimeout(timer); resolve();
            }));
        })""",
        min(100, max(0, (deadline - time.monotonic()) * 1000)),
    )


# How long a glance waits for a page to stop changing. Measured 2026-11-17 on the first ten
# results of three searches, read ten at once as a deep search does: a full read took a
# median of 13.6 s (6.6 s when only three ran), of which the scroll pass was 2-4 s, and a
# challenge page was waited out for 15 s; 3 of 10 pages were back within the 10 s a deep
# search has.
GLANCE_MAX_S = 2.0


def glance_settings(settings: SettleSettings) -> SettleSettings:
    """The same stability rule with both waits cut to the glance cap."""
    return settings.model_copy(
        update={
            "max_s": min(settings.max_s, GLANCE_MAX_S),
            "challenge_max_s": min(settings.challenge_max_s, GLANCE_MAX_S),
        }
    )


async def settle(  # noqa: PLR0913 - independent waits and reader observations
    page: Page,
    settings: SettleSettings,
    *,
    deadline: float,
    wait_for: str | None = None,
    mode: Mode = "main",
    glance: bool = False,
    stop_on_check: Callable[[], bool] | None = None,
    data_pending: Callable[[], bool] | None = None,
    only_external_data: Callable[[], bool] | None = None,
) -> SettleResult:
    start = time.monotonic()
    if wait_for:
        await wait_for_selector(page, wait_for, max(0.001, deadline - start))
    async with reader_world(page) as world:
        if glance:
            # What the page shows once it is still: no scroll pass for what loads further down.
            awaiting = await _quiesce(
                world,
                glance_settings(settings),
                deadline,
                mode=mode,
                before_scroll=True,
                data_pending=data_pending,
                only_external_data=only_external_data,
            )
            numbers = await finish_numbers(world, scroll=False)
            return SettleResult(
                int((time.monotonic() - start) * 1000),
                frozenset(),
                numbers=numbers,
                awaiting_data=awaiting,
            )
        origin = time.monotonic()
        awaiting = await _quiesce(
            world,
            settings,
            deadline,
            mode=mode,
            before_scroll=True,
            origin=origin,
            stop_on_check=stop_on_check,
            data_pending=data_pending,
            only_external_data=only_external_data,
        )
        taller, shown = await world.evaluate(
            """() => {
                const taller = (document.documentElement?.scrollHeight ?? 0) > innerHeight;
                return [taller, taller ? null : (document.body?.innerText || '').length];
            }"""
        )
        if not taller:
            numbers = await finish_numbers(world, scroll=False)
            return SettleResult(
                int((time.monotonic() - start) * 1000),
                frozenset(),
                numbers=numbers,
                awaiting_data=awaiting,
                shown=shown,
            )
        scroll_start = time.monotonic()
        before = await world.evaluate(_SAMPLE, mode)
        with ScrollActivity(page, before["length"], before["height"]) as activity:
            scrolled = await _scroll(
                world, settings, deadline, mode, scroll_start, activity, origin
            )
        # The data may have arrived while the page was scrolled: ask again only if it was open.
        if awaiting:
            awaiting = _awaiting_data(await world.evaluate(_SAMPLE, mode), data_pending)
        return replace(
            scrolled,
            elapsed_ms=int((time.monotonic() - start) * 1000),
            awaiting_data=awaiting,
            shown=activity.length,
        )


async def _scroll(
    world: ReaderWorld,
    settings: SettleSettings,
    deadline: float,
    mode: Mode,
    scroll_start: float,
    activity: ScrollActivity,
    origin: float,
) -> SettleResult:
    """The scroll pass; its result counts only the pass, and `settle` adds the time before."""
    virtual = await world.evaluate(_VIRTUAL_STREAM)
    scroll_seconds = settings.virtual_scroll_max_s if virtual else settings.scroll_max_s
    steps = settings.virtual_scroll_max_steps if virtual else settings.scroll_max_steps
    scroll_deadline = min(deadline, scroll_start + scroll_seconds)
    bottom = False
    await world.evaluate(OBSERVE_ITEMS)
    tracker = RevealTracker(world, mode)
    await tracker.start()
    for _ in range(steps):
        if time.monotonic() >= scroll_deadline:
            break
        if not tracker.observing:
            # Nothing to observe between frames: scroll, render and test the bottom in one
            # round trip. The order and both bottom checks match the observed path below.
            timeout = min(100, max(0, (scroll_deadline - time.monotonic()) * 1000))
            bottom = await world.evaluate(_STEP, timeout)
            if bottom:
                break
            continue
        bottom = await world.evaluate("""() => {
            // Smooth CSS scrolling can keep the pass from reaching later viewports.
            globalThis.scrollOneViewport();
            return scrollY + innerHeight >= (document.documentElement?.scrollHeight ?? 0);
        }""")
        if await tracker.needs_grace(scroll_deadline):
            # Debounced reveals/virtualized posts need time inside each viewport;
            # an 80 ms reveal can disappear before two fast frames have observed it.
            await asyncio.sleep(min(0.15, max(0, scroll_deadline - time.monotonic())))
        else:
            await _render_scroll(world, scroll_deadline)
        await tracker.observe(scroll_deadline)
        # Loading another page of a thread can move the bottom after the scroll event.
        bottom = bottom and await world.evaluate(
            "() => scrollY + innerHeight >= (document.documentElement?.scrollHeight ?? 0)"
        )
        if bottom:
            break
    # Remember why the loop ended: a final batch can move the bottom during quiescence.
    capped = not bottom
    await _quiesce(
        world,
        settings,
        scroll_deadline,
        mode=mode,
        activity=activity,
        origin=origin,
    )
    await tracker.observe(deadline)
    if tracker.observing:
        await reveal_rest(world, mode, deadline)
    # A delayed infinite-scroll response can extend the page during final quiescence.
    bottom = bottom and await world.evaluate(
        "() => scrollY + innerHeight >= (document.documentElement?.scrollHeight ?? 0)"
    )
    growth = await finish_scroll_count(world, capped=capped, pending_data=activity.pending_data)
    numbers = await finish_numbers(world, scroll=True)
    scroll_ms = int((time.monotonic() - scroll_start) * 1000)
    return SettleResult(
        scroll_ms,
        tracker.visible,
        replace(tracker.articles, truncated=True) if virtual and not bottom else tracker.articles,
        scroll_ms,
        numbers=numbers,
        growth=growth,
    )
