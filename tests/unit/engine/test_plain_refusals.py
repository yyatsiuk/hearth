"""A refused plain request says the site wants a browser; it is not a rate signal."""

import pytest

from hearth.config import Settings
from hearth.engine.http_first.refusals import PlainRefusals, refusal
from hearth.policy.gate import PolicyGate
from hearth.policy.throttle import QUIET_S
from hearth.reading.request_feedback import RequestFeedback, pacing_status
from hearth.request_context import request_scope

HOST = "example-forum.com"


@pytest.mark.parametrize(
    ("status", "http_status", "plain", "counted"),
    [
        # Hearth's own plain request refused or walled: the page goes to the browser.
        ("blocked", 401, True, "refused_plain"),
        ("blocked", 403, True, "refused_plain"),
        ("blocked", 406, True, "refused_plain"),
        ("blocked", 200, True, "refused_plain"),  # a challenge page served with 200
        # A rate limit counts on any attempt.
        ("blocked", 429, True, "blocked"),
        ("ok", 503, True, "ok"),
        ("timeout", None, True, "unanswered_plain"),  # a site that ignores such a client
        ("timeout", 429, True, "timeout"),
        ("timeout", None, False, "timeout"),
        # The render's refusals, walls and blocks count as before.
        ("blocked", 403, False, "blocked"),
        ("blocked", 200, False, "blocked"),
        ("ok", 200, True, "ok"),
    ],
)
def test_which_outcomes_slow_the_host(
    status: str, http_status: int | None, plain: bool, counted: str
) -> None:
    assert pacing_status(status, http_status, plain=plain) == counted


def test_a_plain_refusal_leaves_the_hosts_pacing_alone_and_a_render_refusal_does_not() -> None:
    gate = PolicyGate(Settings())
    url = f"https://{HOST}/page"
    with request_scope("batch"):
        start = gate._throttle.limits(HOST)
        RequestFeedback(gate, url, plain=True).record("blocked", 403)
        RequestFeedback(gate, url, plain=True).failure(TimeoutError())
        assert gate._throttle.limits(HOST) == start
        RequestFeedback(gate, url, plain=True).record("blocked", 429)
        assert gate._throttle.limits(HOST) == (1, 1.0)
        RequestFeedback(gate, url).record("blocked", 403)
        assert gate._throttle.limits(HOST) == (1, 2.0)
        RequestFeedback(gate, url).failure(TimeoutError())
        assert gate._throttle.limits(HOST) == (1, 4.0)


@pytest.mark.parametrize(
    ("reason", "remembered"),
    [
        ("http_401", True),
        ("http_403", True),
        ("http_406", True),
        ("challenge", True),
        ("http_429", False),
        ("rate_limited", False),
        ("http_404", False),
        ("thin", False),
    ],
)
def test_only_a_refusal_or_a_wall_is_remembered(reason: str, remembered: bool) -> None:
    assert refusal(reason) is remembered


def test_a_refusing_host_is_rendered_first_for_the_schedulers_quiet_period() -> None:
    now = [100.0]
    refusals = PlainRefusals(clock=lambda: now[0])
    refusals.refused(f"https://{HOST}/a")
    assert refusals.recent(f"https://{HOST}/b")
    assert not refusals.recent("https://other.example.org/b")
    now[0] += QUIET_S - 1
    assert refusals.recent(f"https://{HOST}/c")
    now[0] += 2
    assert not refusals.recent(f"https://{HOST}/c")
