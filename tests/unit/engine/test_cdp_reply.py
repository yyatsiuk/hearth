"""DOM snapshots reach the reader as received, not rebuilt value by value on the loop."""

import asyncio
import contextlib
import inspect
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from playwright._impl.cdp_session import CDPSession as CDPSessionImpl
from playwright.async_api import CDPSession

from hearth.engine import snapshot, visibility
from hearth.engine.cdp_reply import send_unwrapped
from hearth.engine.visibility import RevealTracker

REPLY = {"documents": [{"nodes": {"nodeName": list(range(5))}}], "strings": ["#document"]}


class FakeImpl:
    """Playwright's CDPSession implementation object, as the async API wraps it."""

    def __init__(self, reply: dict[str, Any]) -> None:
        self._loop = asyncio.get_running_loop()
        self.reply = reply
        self.sent: list[tuple[str, object, object]] = []

    async def send(self, method: str, params: object, **options: object) -> dict[str, Any]:
        self.sent.append((method, params, options["timeout"]))
        return self.reply

    async def detach(self) -> None:
        return None


async def test_real_wrapper_copies_the_reply_and_unwrapped_send_does_not() -> None:
    # The private object send_unwrapped calls; a Playwright upgrade that changes it fails here.
    assert list(inspect.signature(CDPSessionImpl.send).parameters) == [
        "self",
        "method",
        "params",
        "timeout",
    ]
    impl = FakeImpl(REPLY)
    session = CDPSession(impl)  # type: ignore[arg-type]
    wrapped = await session.send("DOMSnapshot.captureSnapshot", {"computedStyles": []})
    assert wrapped == REPLY and wrapped is not REPLY  # the per-value pass this avoids
    reply = await send_unwrapped(session, "DOMSnapshot.captureSnapshot", {"computedStyles": []})
    assert reply is REPLY
    assert impl.sent[-1] == ("DOMSnapshot.captureSnapshot", {"computedStyles": []}, None)


async def test_changed_private_call_falls_back_to_the_public_one() -> None:
    # The private signature is not a contract. If an upgrade changes it, a read must still
    # work through the public call, not fail on every page.
    class Changed(FakeImpl):
        async def send(self, message: dict[str, Any]) -> dict[str, Any]:  # type: ignore[override]
            raise AssertionError("called with a signature it no longer has")

    public = AsyncMock(return_value=REPLY)
    session = SimpleNamespace(_impl_obj=Changed(REPLY), send=public)
    reply = await send_unwrapped(session, "DOMSnapshot.captureSnapshot", {})  # type: ignore[arg-type]
    assert reply is REPLY
    public.assert_awaited_once_with("DOMSnapshot.captureSnapshot", {})


async def test_capture_reads_the_snapshot_without_the_wrapper(monkeypatch) -> None:
    impl = FakeImpl(REPLY)

    async def wrapped(method: str, params: object = None) -> dict[str, Any]:
        assert method != "DOMSnapshot.captureSnapshot", "snapshot went through the wrapper"
        return {"layoutViewport": {"clientWidth": 1280, "clientHeight": 900}}

    session = SimpleNamespace(_impl_obj=impl, send=wrapped, detach=AsyncMock())
    decoded: list[object] = []

    def decode(raw: object, **_: object) -> object:
        decoded.append(raw)
        raise ValueError("stop after decoding")

    monkeypatch.setattr(snapshot, "decode_snapshot", decode)
    page = SimpleNamespace(
        context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)),
        url="https://example.com/",
        frames=[],
    )
    with contextlib.suppress(ValueError):
        await snapshot.capture(page, "https://example.com/")  # type: ignore[arg-type]
    assert decoded == [REPLY] and decoded[0] is REPLY


async def test_reveal_tracker_reads_the_snapshot_without_the_wrapper(monkeypatch) -> None:
    impl = FakeImpl(REPLY)
    seen: list[object] = []
    monkeypatch.setattr(visibility, "_has_article_stream", lambda raw: seen.append(raw) or False)
    monkeypatch.setattr(visibility, "_candidate_ids", lambda raw, mode: ())

    async def wrapped(method: str, params: object = None) -> dict[str, Any]:
        raise AssertionError(f"{method} went through the wrapper")

    session = SimpleNamespace(_impl_obj=impl, send=wrapped, detach=AsyncMock())
    page = SimpleNamespace(
        evaluate=AsyncMock(return_value=True),
        context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)),
    )
    async with RevealTracker(page) as tracker:  # type: ignore[arg-type]
        assert tracker.session is session
    assert seen == [REPLY] and seen[0] is REPLY
