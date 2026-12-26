"""A page's DevTools session for tests without Chrome: every script gives one answer."""

from collections.abc import Callable
from unittest.mock import AsyncMock, Mock


def answering(answer: Callable[[str], object]) -> Mock:
    """A browser context whose sessions answer each script with `answer(expression)`."""

    async def send(method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        assert method == "Runtime.evaluate" and params is not None, method
        assert "userGesture" not in params  # it would let the page open pop-ups
        return {"result": {"value": answer(str(params["expression"]))}}

    session = Mock(send=AsyncMock(side_effect=send), detach=AsyncMock())
    return Mock(new_cdp_session=AsyncMock(return_value=session))
