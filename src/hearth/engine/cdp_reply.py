"""Large CDP replies without the async API's copy of every value on the event loop."""

from typing import Any

from playwright.async_api import CDPSession


async def send_unwrapped(
    session: CDPSession, method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """`session.send` without Playwright's wrapper pass over the reply.

    The async API runs each reply through `from_maybe_impl`, which rebuilds every dict and
    list in Python on the event loop; a CDP reply is plain JSON, so the pass only copies it.
    For a DOM snapshot it took 0.10 s at 2.4 MB and 1.3 s at 24 MB on a quiet machine, and
    stalled the daemon's loop for up to 1.1 s under load (2026-11-18 load runs), when no
    request, health included, is answered.
    """
    impl = getattr(session, "_impl_obj", None)
    if impl is None:  # test doubles without Playwright's wrapper
        return await session.send(method, params)
    reply: dict[str, Any] = await impl.send(method=method, params=params, timeout=None)
    return reply
