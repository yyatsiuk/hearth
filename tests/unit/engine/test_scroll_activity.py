from unittest.mock import Mock

import pytest

from hearth.engine.browser.scroll_activity import ScrollActivity
from hearth.engine.browser.scroll_items import ScrollGrowth


@pytest.mark.parametrize("signal", ["text", "height", "section"])
def test_scroll_growth_requires_six_hundred_ms_of_stability(
    monkeypatch: pytest.MonkeyPatch, signal: str
) -> None:
    clock = [0.0]
    monkeypatch.setattr("hearth.engine.browser.scroll_activity.time.monotonic", lambda: clock[0])
    activity = ScrollActivity(Mock(), 1000, 6000)
    assert not activity.pending(1000, 6000, False)
    length = 1001 if signal == "text" else 1000
    height = 6001 if signal == "height" else 6000
    assert activity.pending(length, height, signal == "section")
    clock[0] = 0.59
    assert activity.pending(length, height, False)
    clock[0] = 0.6
    assert not activity.pending(length, height, False)
    # Even a one-character addition resets the window on a long document.
    assert activity.pending(length + 1, height, False)
    clock[0] = 1.19
    assert activity.pending(length + 1, height, False)
    clock[0] = 1.21
    assert not activity.pending(length + 1, height, False)


@pytest.mark.parametrize("event", ["requestfinished", "requestfailed"])
def test_scroll_requests_finish_or_fail_then_remove_listeners(
    monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    clock = [0.0]
    monkeypatch.setattr("hearth.engine.browser.scroll_activity.time.monotonic", lambda: clock[0])
    page = Mock()
    with ScrollActivity(page, 1000, 6000) as activity:
        listeners = dict(call.args for call in page.on.call_args_list)
        request = Mock(resource_type="fetch", headers={})
        listeners["request"](request)
        clock[0] = 2.0
        assert activity.pending(1000, 6000, False)
        listeners[event](request)
        # Give a response callback time to render after its request finishes.
        assert activity.pending(1000, 6000, False)
        clock[0] = 2.61
        assert not activity.pending(1000, 6000, False)
    assert page.remove_listener.call_args_list == page.on.call_args_list


@pytest.mark.parametrize(
    ("headers", "pending"),
    [({}, True), ({"next-router-prefetch": "0"}, True), ({"next-router-prefetch": "1"}, False)],
)
def test_scroll_waits_for_content_but_not_future_route_prefetch(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str], pending: bool
) -> None:
    clock = [0.0]
    monkeypatch.setattr("hearth.engine.browser.scroll_activity.time.monotonic", lambda: clock[0])
    page = Mock()
    with ScrollActivity(page, 1000, 6000) as activity:
        listeners = dict(call.args for call in page.on.call_args_list)
        request = Mock(resource_type="fetch", headers=headers)
        listeners["request"](request)
        clock[0] = 2.0
        assert activity.pending(1000, 6000, False) is pending
        listeners["requestfinished"](request)
        assert activity.pending(1000, 6000, False) is pending
        clock[0] = 2.61
        assert not activity.pending(1000, 6000, False)
        clock[0] = 2.61
        assert not activity.pending(1000, 6000, False)
        # Real DOM growth still gets its stability window even during speculative requests.
        assert activity.pending(1001, 6000, False)


def test_empty_section_observation_grace_expires_without_growth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    monkeypatch.setattr("hearth.engine.browser.scroll_activity.time.monotonic", lambda: clock[0])
    activity = ScrollActivity(Mock(), 1000, 6000)
    for now in (0.0, 0.6, 1.2, 1.29):
        clock[0] = now
        assert activity.pending(1000, 6000, True)
    for now in (1.3, 1.9, 3.9):
        clock[0] = now
        assert not activity.pending(1000, 6000, True)
    # Real growth still requires a fresh stability window after the fallback grace.
    assert activity.pending(1001, 6000, True)
    clock[0] = 4.51
    assert not activity.pending(1001, 6000, True)


@pytest.mark.parametrize(
    ("kind", "status", "length", "grace"),
    [
        ("fetch", 200, None, True),  # a callback may render this body later
        ("fetch", 204, None, False),  # beacon replies carry nothing to render
        ("xhr", 200, "0", False),
        ("script", 200, None, False),  # scripts apply on load; their text shows as growth
    ],
)
def test_response_grace_only_follows_responses_that_carry_data(
    monkeypatch: pytest.MonkeyPatch, kind: str, status: int, length: str | None, grace: bool
) -> None:
    clock = [0.0]
    monkeypatch.setattr("hearth.engine.browser.scroll_activity.time.monotonic", lambda: clock[0])
    page = Mock()
    with ScrollActivity(page, 1000, 6000) as activity:
        listeners = dict(call.args for call in page.on.call_args_list)
        request = Mock(resource_type=kind, method="GET", headers={})
        listeners["request"](request)
        headers = {} if length is None else {"content-length": length}
        listeners["response"](Mock(request=request, status=status, headers=headers))
        listeners["requestfinished"](request)
        assert activity.pending(1000, 6000, False) is grace
        # Any request means the scroll stirred the page: the final window stays full.
        assert not activity.inert


@pytest.mark.parametrize(
    ("initial", "end", "viewport", "count", "text", "expected"),
    [
        (1200, 2500, 1400, 6, True, "6 items observed"),
        (1200, 2500, 1400, 0, True, "90 words read"),
        (1200, 2500, 1400, 0, False, None),  # an image moved the end
        (1200, 2500, 2500, 6, True, None),  # reached the new end
        (8000, 8000, 1400, 6, True, None),  # within a long, fixed layout
    ],
)
def test_scroll_warning_uses_observed_growth_and_the_new_page_end(
    initial: int, end: int, viewport: int, count: int, text: bool, expected: str | None
) -> None:
    sample = ScrollGrowth(initial, end, viewport, count, text)
    warnings = sample.warnings(90)
    if expected:
        assert len(warnings) == 1 and expected in warnings[0]
    else:
        assert not warnings
