"""A second connection for a file that arrives slowly (docs/DESIGN.md section 5, "A slow file").

Some servers send each connection at the same low speed, others divide one speed among them. The
first request keeps going, for the whole file; the second brings parts from the file's end
backwards. Both are the same file when size and version headers agree. At a site that names no
version (no ETag, no Last-Modified) the first reads on a little into the part, to compare bytes.
A part that is refused, late or of another version costs nothing but its request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

import httpx

from hearth import __version__
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.engine.direct.arrival import Arrival
from hearth.engine.direct.unfinished import Piece, answered_span, same_version
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import current_budget, dispatch_trace, network_slot
from hearth.reading.request_feedback import RequestFeedback
from hearth.reading.timing import Gathered
from hearth.request_context import optional

log = logging.getLogger(__name__)

# 10 of 14 files of 1-128 MB from two fast sites were whole before this look (2026-12-26).
_LOOK_S = 2.0
_WORTH_S = 4.0  # A file nearer to its end than this is not worth a request.
_AGAIN_S = 2.0  # Nor is another one worth it, once the end is here.
_JUDGE_S = 1.0  # So long both are measured before the second is judged.
_SPARE_S = 3.0  # With this much time left over, nothing is lost by a try that brings nothing.
_SILENT_S = 10.0
_SHARED = 64 * 1024  # Bytes both connections bring, to be compared.


class SecondConnection:
    """Watches one download and brings its last part, in one or two requests, when that helps.

    The file's end comes first where a stopped download would have to ask for it anyway: so a
    server that divides one speed among its connections costs a late file no pages. Only when
    both together prove faster than the first was alone is half of the rest asked for.
    """

    def __init__(
        self, gate: Gatekeeper, url: str, headers: Mapping[str, str], watched: Arrival
    ) -> None:
        self._gate = gate
        self._url = url
        self._headers = headers
        self._watched = watched
        self._from = watched.left  # `_tail` begins here, counted from the answer's first byte.
        self._tail = Gathered()  # What is here of the file's last part, always up to its end.
        self._start = 0  # Where the part on its way begins; it runs to `_from`.
        self._part = Gathered()
        self._began = 0.0
        self._task: asyncio.Task[bool] | None = None
        self._admitted = False  # Until then the request may wait for the first one's own place.
        self._mark: tuple[float, int, int] | None = None  # Time and bytes of both when measured.
        self._alone = 0.0  # The first connection's speed before the second began.
        self._faster: bool | None = None  # Whether both together are, once measured.
        self._over = False  # Nothing more is asked for.
        self._same: bool | None = None  # Whether both brought the same bytes, once compared.
        self.settled: Callable[[], None] | None = None  # Called when a part is here.

    def look(self, got: int, speed: float) -> int:
        """The bytes the first connection must still bring. Asks for a part, or gives it up."""
        now = time.monotonic()
        self._measure(got, now)
        self._take()
        if self._task is None:
            if not self._over:
                self._ask(got, speed, now)
        elif self._wanted():
            self._give_up("another read wants its place")
        elif not self._ending() and self._useless(got, speed, now):
            self._give_up("it does not help")
        return max(0, self._from + self._shared() - got)

    def end_s(self, speed: float) -> float | None:
        """How long until the file's end is here; None when it is still to be asked for."""
        if self._ending() and self._admitted:
            return (self._watched.end - len(self._part)) / speed
        return 0.0 if self._tail else None

    async def end(self) -> bytes:
        """The file's last part, for a download that was stopped."""
        if self._task is not None and self._ending() and self._admitted:
            await asyncio.wait([self._task])
        self._take()
        return bytes(self._tail)

    def completes(self, body: Gathered) -> bool:
        """Whether what the first connection has and the last part are the whole answer."""
        self._take()
        shared = self._shared()
        if not self._tail or self._same is False or len(body) < self._from + shared:
            return False
        if self._same is None:
            both = body.part(self._from, self._from + shared), self._tail.part(0, shared)
            self._same = both[0] == both[1]
            if not self._same:
                log.info("A second connection brought another version of the file")
                self._from, self._tail = self._watched.left, Gathered()
        return self._same

    def join(self, body: Gathered) -> None:
        body.join(self._from, self._tail)

    async def close(self) -> None:
        self.settled = None
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])

    def _shared(self) -> int:
        """Without a validator only the bytes show that both parts are of one file."""
        return 0 if self._watched.resumable else min(_SHARED, len(self._tail))

    def _ending(self) -> bool:
        """Whether the file's end is on its way, for its own sake."""
        end = self._watched.end
        return self._task is not None and self._start == self._watched.left - end > 0

    def _measure(self, got: int, now: float) -> None:
        """Whether the second adds to the speed, or half of what it brings the first now lacks."""
        if self._task is None or self._faster is not None or not self._part:
            return
        if self._mark is None:
            self._mark = now, got, len(self._part)
            return
        since, had, brought = self._mark
        if now - since >= _JUDGE_S:
            more = len(self._part) - brought
            lacks = self._alone * (now - since) - (got - had)
            self._faster = more > 0 and lacks < more / 2

    def _take(self) -> None:
        """A part that has come whole goes before what is here of the file's end."""
        if self._task is None or not self._task.done():
            return
        if self._task.cancelled() or not self._task.result():
            self._over = True
        else:
            self._over = not self._ending()
            self._part.join(len(self._part), self._tail)
            self._from, self._tail = self._start, self._part
        self._task, self._part = None, Gathered()

    def _give_up(self, why: str) -> None:
        assert self._task is not None
        log.info("A second connection was given up: %s", why)
        self._over = True
        self._task.cancel()

    def _ask(self, got: int, speed: float, now: float) -> None:
        file, rest = self._watched, self._from - got
        if self._tail:
            if self._faster is False or rest / speed <= _AGAIN_S:
                self._over = True
            elif self._pays(rest / speed, rest / speed / 2):
                self._begin(got + rest // 2, speed, now)
        elif now - file.started >= _LOOK_S and rest / speed > _WORTH_S:
            if file.resumable and not file.part and rest > file.end and file.has_room(speed):
                self._begin(file.left - file.end, speed, now)
            elif file.in_time(rest / speed + _SPARE_S) or not (
                file.resumable or file.in_time(rest / speed)
            ):
                self._begin(got + rest // 2, speed, now)

    def _pays(self, alone_s: float, both_s: float) -> bool:
        """A late file that both cannot bring before the stop is left to the first connection."""
        file = self._watched
        if not file.resumable or file.in_time(alone_s):
            return True
        return time.monotonic() + both_s <= file.cut_at(0)

    def _useless(self, got: int, speed: float, now: float) -> bool:
        if self._faster is not True:
            return self._faster is False
        to_come = self._from - self._start - len(self._part)
        part_s = to_come * (now - self._began) / max(1, len(self._part))
        both_s = max((self._start - got) / speed, part_s)
        return not self._pays((self._from - got) / speed, both_s)

    def _begin(self, start: int, speed: float, now: float) -> None:
        self._start, self._began, self._alone, self._mark = start, now, speed, None
        self._admitted = False
        self._task = asyncio.create_task(self._bring())
        self._task.add_done_callback(lambda _: self.settled() if self.settled else None)

    def _wanted(self) -> bool:
        host = urlsplit(self._url).hostname or ""
        return isinstance(self._gate, PolicyGate) and self._gate.wanted(host)

    async def _bring(self) -> bool:
        """Whether the part came whole. The task has a context of its own to set."""
        budget = self._watched.budget
        current_budget.set(None)  # Its waits are not the read's.
        optional.set(True)
        try:
            async with asyncio.timeout(max(0.0, budget.deadline - time.monotonic())):
                return await self._request()
        except Exception as exc:  # Whatever it is, the first download goes on.
            log.info("A second connection brought nothing (%s)", type(exc).__name__)
            return False

    async def _request(self) -> bool:
        before = self._watched.before
        # No `If-Range`: a changed file would be sent whole, and `_fits` sees that it changed.
        piece = Piece(before + self._start, before + self._from, "", only=True)
        # HTTP/2 would share the slow connection of a client that already has one.
        async with (
            network_slot(self._gate, self._url) as lease,
            httpx.AsyncClient(
                transport=RoutedTransport(self._gate),
                trust_env=False,
                follow_redirects=False,
                timeout=_SILENT_S,
                headers={"User-Agent": f"hearth/{__version__}", "Accept-Encoding": "identity"},
            ) as client,
        ):
            if not lease.admission.allowed:
                return False
            self._admitted, self._began = True, time.monotonic()
            feedback = RequestFeedback(self._gate, self._url, plain=True)
            lease.expect_reply()
            async with client.stream(
                "GET",
                self._url,
                headers=piece.headers(),
                extensions={"trace": dispatch_trace(lease)},
            ) as response:
                lease.answered()
                await lease.acknowledge()
                check_response_peer(self._gate, response)
                feedback.headers(response.status_code, response.headers)
                if not self._fits(piece, response):
                    log.info("A second connection got no usable part (%s)", response.status_code)
                    refused = response.status_code in {401, 403, 406, 429}
                    feedback.record("blocked" if refused else "ok", response.status_code)
                    return False
                feedback.record("ok", response.status_code)
                async for chunk in response.aiter_raw():
                    self._part.extend(chunk)
                    if len(self._part) > piece.stop - piece.start:
                        return False
        return len(self._part) == piece.stop - piece.start

    def _fits(self, piece: Piece, response: httpx.Response) -> bool:
        return (
            response.status_code == 206
            and response.headers.get("content-encoding", "identity").lower() == "identity"
            and answered_span(response.headers) == (piece.start, piece.stop, self._watched.total)
            and same_version(self._headers, response.headers)
        )
