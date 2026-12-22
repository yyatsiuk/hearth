"""An `evidence` call's reads begun before its search is complete.

docs/DESIGN.md section 10, Evidence for a question, Reading while the search runs. A search
waits for its slowest engine. Once the first engines agree on a page (search/agreement.py)
its read begins, as any page of the call is read (read_set.py). When the search ends, its
final order puts primary listings first for reading. A page begun early that takes one of
the `pages` slots keeps its read, when the slot's address is the one it was begun for (the same
request, `result_copies.request_key`) or the one that read landed on. Another address of what
looks like the same page (the other order of `?stop=A&stop=B`, a `.md` twin) is read for itself:
what a server shows for it is not known. Other speculative reads end at once. The deadline is
`wait_s` from the end of the search. Pending site-scoped reads may get bounded extra
time after a requested page from that host has finished successfully. The preference
window opens when the first read begins.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections import Counter
from collections.abc import Sequence

from hearth.answers.evidence.bodies import ReadPriority, read_priority
from hearth.answers.evidence.official import watch_primary_listings
from hearth.answers.evidence.read_set import NEED_MARGIN_S, ReadSet, _Page
from hearth.answers.evidence.values import Citation, Target, citations, independent, target
from hearth.answers.evidence.works import work_groups, work_keys
from hearth.answers.records.runtime import asked
from hearth.changes.runtime_reading import LIFETIME_S, as_document, companion, report, runtime_key
from hearth.changes.runtime_releases import SPECS
from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings
from hearth.models import Document, ScrapeOptions
from hearth.ports import ScrapeEngine
from hearth.search.result_copies import copy_key, page_key, request_key

log = logging.getLogger(__name__)


class EarlyReadSet(ReadSet):
    """A `ReadSet` whose first reads may begin before the order of the results is known."""

    def __init__(  # noqa: PLR0913 - shared page-read policy and early search window
        self,
        engine: ScrapeEngine,
        *,
        pages: int,
        until: float,
        prefer_s: float,
        most: int,
        queue_allowance_s: float = 0,
        table_query: str | None = None,
        spares: EvidenceSparesSettings | None = None,
        enough: EvidenceEnoughSettings | None = None,
        extend_s: float = 0,
    ) -> None:
        """`until` bounds the early reads until the order sets the call's deadline."""
        super().__init__(
            engine,
            (),
            pages=pages,
            table_query=table_query,
            deadline=until,
            prefer_until=until,
            spares=spares,
            enough=enough,
            extend_s=extend_s,
        )
        self._prefer_s, self._most = prefer_s, min(most, pages)
        self._queue_allowance_s = queue_allowance_s
        self._queue_hosts: set[str] = set()
        self._requested: list[_Page] = []
        # Respect a larger coverage requirement or an unlimited wait for protected ranks.
        self._allow_early_reply = (
            enough is not None
            and enough.readings <= 3
            and enough.later_kept_s > 0
            and self._spares.keep_first <= 2
        )
        self._target: Target | None = None
        self._listed: set[str] = set()
        self._work_keys: dict[int, frozenset[str]] = {}
        self._claims: dict[int, list[Citation]] = {}
        self._reply_at = math.inf
        self._early: dict[str, _Page] = {}
        self._window_open = self._ordered = False
        self._primary_listings = watch_primary_listings()
        self.begun = self.kept_early = 0

    def begin(self, url: str) -> bool:
        """Begin reading a page the first engines agree on; False when it is not begun."""
        key = request_key(url)
        left = self.deadline - self.clock()
        if self._ordered or key in self._early or len(self._early) >= self._most or left <= 0:
            return False
        # Speculation need not read both of two addresses that look like one page: the one
        # the final order lists is read then, and takes this read only if it is the same request.
        if any(copy_key(early.url) == copy_key(url) for early in self._early.values()):
            return False
        # Once the final rank is known, the remaining slots go to the requested ranks.
        host = page_key(url)[0]
        if self._queue_allowance_s and any(
            page_key(early.url)[0] == host for early in self._early.values()
        ):
            return False
        self._open_window()
        page = _Page(self, -1, url)
        self._early[key] = page
        self._launch(page, left)
        self.begun += 1
        return True

    def reading(self, url: str) -> asyncio.Task[Document] | None:
        """The read begun early for this address, while the order is not yet known."""
        page = self._early.get(request_key(url))
        return page.task if page is not None else None

    def order(
        self,
        urls: Sequence[str],
        *,
        deadline: float,
        reply_after_s: float = 0,
        question: str = "",
        snippets: Sequence[str] = (),
        titles: Sequence[str] = (),
        preferred: frozenset[str] = frozenset(),
    ) -> None:
        """The search's final order; the pages begun early keep their place or end."""
        self._ordered = True
        self.deadline = deadline
        marked = self._primary_listings.close() | preferred
        self._set_order(urls)
        for page in self._pages:
            title = titles[page.index] if page.index < len(titles) else ""
            page.priority = (
                ReadPriority.OWNER
                if page.url in marked
                else read_priority(page.url, title, question)
            )
        first = self._first_pages()
        if self._allow_early_reply and reply_after_s:
            self._reply_at = self.clock() + reply_after_s
            self._target = target(question)
            if self._target:
                self._listed = {
                    v
                    for page in first
                    if page.index < len(snippets)
                    for v in self._target.claims(snippets[page.index])
                }
        self._open_window()
        self._prefer_until = min(self._prefer_until, deadline - NEED_MARGIN_S)
        for page in first:
            if (early := self._adopt(page.url)) is not None:
                early.index, early.url = page.index, page.url
                early.priority = page.priority
                self._pages[page.index] = early
                self.kept_early += 1
                early.moved()  # it has a rank now (host_order.py)
        self.abandon()
        if self._queue_allowance_s:
            self._requested = [self._pages[page.index] for page in first]
            counts = Counter(page_key(page.url)[0] for page in self._requested)
            self._queue_hosts = {host for host, count in counts.items() if count > 1}
            if self._queue_hosts:
                # A speculative spare can win the same host slot as a requested page.
                # Terminal failures and copies can still be replaced before the cutoff.
                self._spares = self._spares.model_copy(update={"after_s": 0, "pending_after_s": 0})

    def _adopt(self, url: str) -> _Page | None:
        """The read begun early that is this address's own, taken out of the early reads.

        It is the read of the same request, or of one that has ended on this address: the
        document then is the page this address shows, and no other.
        """
        if (early := self._early.pop(request_key(url), None)) is not None:
            return early
        wanted = request_key(url)
        for key, early in self._early.items():
            task = early.task
            if (
                task is not None
                and task.done()
                and not task.cancelled()
                and task.exception() is None
                and (document := task.result()).ok
                and request_key(document.final_url) == wanted
            ):
                return self._early.pop(key)
        return None

    async def _read_page(self, page: _Page, url: str, options: ScrapeOptions) -> Document:
        """A runtime's release data file is read as its record (runtime_reading.py)."""
        key = runtime_key(url)
        if key is None:
            return await super()._read_page(page, url, options)
        named = next((a for a in asked(self._table_query or "") if a.key == key), None)
        options = options.model_copy(update={"max_age_s": LIFETIME_S})
        second = companion(self._engine, key, options) if SPECS[key].companion else None
        try:
            document = await super()._read_page(page, url, options)
        except BaseException:
            if second is not None:
                second.cancel()
            raise
        found = await report(key, document, second, named.line if named else "")
        return as_document(document, found, lts=bool(named and named.lts))

    def _launch(self, page: _Page, left: float) -> None:
        if self._queue_allowance_s:
            host = page_key(page.url)[0]
            if not self._ordered or (page in self._requested and host in self._queue_hosts):
                page.timing.queue_host = host
                if self._ordered:
                    # The engine can run through a possible extension. The read set
                    # cancels at the original cutoff unless it grants that time.
                    left += self._queue_allowance_s
        super()._launch(page, left)

    def _first_successes(self) -> dict[str, float]:
        answered: dict[str, float] = {}
        for page in self._requested:
            host, done, task = page.timing.queue_host, page.done_at, page.task
            if host is None or done is None or done > self.deadline or task is None:
                continue
            if not task.done() or task.cancelled() or task.exception() is not None:
                continue
            # A completed redirect duplicate still proves that this host answered.
            doc = task.result()
            if (
                doc.ok
                and page.timing.reached_queue_host
                and not doc.cached
                and not doc.meta.get("read_instead")
                and page_key(doc.final_url)[0] == host
            ):
                answered[host] = min(done, answered.get(host, math.inf))
        return answered

    def _extend_deadline(self) -> bool:
        if not self._queue_hosts:
            return super()._extend_deadline()
        # The loop can wake after the cutoff. A late task or plain offer needs the
        # extension to count, even if it is already in hand when we decide.
        late = {
            page
            for page in self._pages
            if (page.done_at is not None and page.done_at > self.deadline)
            or (page.offered_at is not None and page.offered_at > self.deadline)
        }
        eligible = self._extension_candidates(late) if not self._extending else set()
        for page in self._pages:
            if page not in eligible and (page in late or (eligible and page.running)):
                page.expire()
        if not eligible:
            return False
        self._extending = True
        self.deadline += self._queue_allowance_s
        return True

    def _extension_candidates(self, late: set[_Page]) -> set[_Page]:
        answered = self._first_successes()
        return {
            page
            for page in self._requested
            if (page.running or page in late)
            and page.copy_of is None
            and (host := page.timing.queue_host) is not None
            and host in answered
            and page.timing.queued_behind(answered[host], self.deadline)
        }

    def _refill(self, now: float) -> None:
        if not self._extending:
            super()._refill(now)

    def _enough(self, now: float) -> bool:
        if self._holding():
            return False
        if now >= self._reply_at:
            requested = self._first_pages()
            # A passing plain reading is already available, even during render preference.
            ready = [
                page.index
                for page in requested
                if page.read or (page.running and page.offered is not None)
            ]
            if (
                ready
                and ready[0] == requested[0].index
                and len(ready) >= self._need
                and self._corroborated()
            ):
                return True
        return super()._enough(now)

    def _corroborated(self) -> bool:
        if self._target is None:
            return True
        for page in self._pages:
            # A plain reading cannot certify agreement before the normal render-preference
            # window closes: a render the window waits for may still say otherwise.
            if (page.running and page.offered is not None) or (
                page.stand_in and self.clock() < self._prefer_until
            ):
                return False
            if page.read and page.task is not None and page.index not in self._claims:
                doc = page.task.result()
                self._work_keys[page.index] = work_keys(page.url, doc)
                self._claims[page.index] = citations(
                    self._target, page.index, doc.final_url, doc.markdown
                )
        groups = independent(
            (c for claims in self._claims.values() for c in claims), work_groups(self._work_keys)
        )
        return (
            len(groups) == 1
            and self._listed <= groups.keys()
            and len(next(iter(groups.values()))) >= 2
        )

    def _wake(self, now: float) -> float:
        wake = super()._wake(now)
        return min(self._reply_at, wake) if now < self._reply_at else wake

    def abandon(self) -> None:
        """End the early reads that have no place (the search failed, or the caller left)."""
        self._primary_listings.close()
        for page in self._early.values():
            if page.task is not None and not page.task.done():
                page.task.cancel()
                self.track(page.task)
        if self._early:
            log.info("Evidence read: %d page(s) begun early not among the first", len(self._early))
        self._early = {}

    def counts(self) -> dict[str, int]:
        return {**super().counts(), "begun_early": self.begun, "kept_early": self.kept_early}

    def _open_window(self) -> None:
        """The reads begin: the preference window counts from now."""
        if not self._window_open:
            self._window_open = True
            self._prefer_until = self.clock() + self._prefer_s
