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
    ("count", "added", "last_step", "loading", "pending", "expected"),
    [
        (8, True, True, 0, False, "8 items observed"),
        (0, True, True, 0, False, "90 words read"),
        (8, True, False, 0, True, "8 items observed"),
        (0, False, False, 10, False, "10 items observed"),  # timer, first batch still pending
        (8, True, False, 0, False, None),  # extra batch finished before the final step
        (0, False, False, 0, True, None),  # a request on a static article
        (0, False, True, 0, False, None),  # height alone (lazy image or page furniture)
        (0, False, False, 0, False, None),  # an ordinary read without scrolling
    ],
)
def test_scroll_limit_needs_readable_growth_or_a_list_still_loading(
    count: int, added: bool, last_step: bool, loading: int, pending: bool, expected: str | None
) -> None:
    growth = ScrollGrowth(
        items=count,
        added_text=added,
        grew_last_step=last_step,
        loading_items=loading,
        pending_data=pending,
    )
    warnings = growth.warnings(90)
    if expected:
        assert len(warnings) == 1 and warnings[0].startswith("incomplete: ")
        assert expected in warnings[0] and "scroll limit" in warnings[0]
        assert "more may load" in warnings[0].lower()
    else:
        assert not warnings
    assert not growth.warnings(0)


@pytest.mark.parametrize(
    ("kind", "method", "status", "expected"),
    [
        ("fetch", "GET", None, True),
        ("xhr", "GET", 200, True),
        ("script", "GET", None, False),
        ("fetch", "HEAD", None, False),
        ("fetch", "GET", 204, False),
    ],
)
def test_only_an_outstanding_data_load_supports_a_scroll_warning(
    kind: str, method: str, status: int | None, expected: bool
) -> None:
    page = Mock()
    with ScrollActivity(page, 1000, 6000) as activity:
        listeners = dict(call.args for call in page.on.call_args_list)
        request = Mock(resource_type=kind, method=method, headers={})
        listeners["request"](request)
        if status is not None:
            listeners["response"](Mock(request=request, status=status, headers={}))
        assert activity.pending_data is expected
        listeners["requestfinished"](request)
        assert not activity.pending_data


@pytest.mark.parametrize("added_text", [True, False])
def test_cap_before_the_new_end_needs_readable_growth(added_text: bool) -> None:
    sample = ScrollGrowth(
        added_text=added_text, items=12 if added_text else 0, capped_before_end=True
    )
    if added_text:
        assert "12 items observed" in sample.warnings(90)[0]
    else:
        assert not sample.warnings(90)


@pytest.mark.parametrize(
    ("url", "method", "body", "headers", "holds"),
    [
        ("https://tracker.example.net/collect", "POST", None, {}, False),
        ("https://search.example.net/query", "POST", b'{"q": "x"}', {}, True),
        ("https://search.example.net/query", "POST", None, {"content-type": "text/plain"}, True),
        ("https://api.example.com/list", "POST", None, {}, True),  # the site's own service
        ("https://api.example.net/list", "GET", None, {}, True),
    ],
)
def test_a_bodyless_post_to_another_site_asks_for_nothing(
    url: str, method: str, body: bytes | None, headers: dict[str, str], holds: bool
) -> None:
    page = Mock(url="https://www.example.com/a")
    with ScrollActivity(page, 1000, 6000) as activity:
        request = Mock(
            resource_type="fetch", url=url, method=method, post_data_buffer=body, headers=headers
        )
        dict(call.args for call in page.on.call_args_list)["request"](request)
        assert activity.pending(1000, 6000, False) is holds
        assert activity.inert is not holds
