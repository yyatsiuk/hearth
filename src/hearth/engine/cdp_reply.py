"""Large CDP replies without the async API's copy of every value on the event loop."""

from typing import Any

from playwright.async_api import CDPSession


async def send_unwrapped(
    session: CDPSession, method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """`session.send` without Playwright's wrapper pass over the reply.

    The async API runs each reply through `from_maybe_impl`, which rebuilds every dict and
    list in Python on the event loop; a CDP reply is plain JSON, so the pass only copies it.
    For a DOM snapshot it took 0.10 s at 2.4 MB and 0.72 s at 24 MB at load average 3, and
    it stalled the daemon's loop for up to 2.8 s at load 40-47 (2026-11-18 load runs), when
    no request, health included, is answered.
    """
    impl = getattr(session, "_impl_obj", None)
    if impl is None:  # test doubles without Playwright's wrapper
        return await session.send(method, params)
    try:
        # A private call. A changed signature raises here, before anything is sent.
        pending = impl.send(method=method, params=params, timeout=None)
    except TypeError:
        return await session.send(method, params)
    reply: dict[str, Any] = await pending
    return reply
