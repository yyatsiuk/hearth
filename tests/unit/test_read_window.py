"""When an evidence call's reads may run past their deadline (read_window.py)."""

from hearth.reading.window import NAMED_PACING_S, Standing, named_until, waited_for

RUNNING = Standing(running=True, read=False)
READ = Standing(running=False, read=True)
FAILED = Standing(running=False, read=False)


def test_a_top_three_result_still_coming_holds_the_call_when_readings_are_short() -> None:
    results = [RUNNING, READ, READ, READ, FAILED]
    assert waited_for(results, pages=5) == {0}


def test_only_the_top_three_that_are_still_running_are_waited_for() -> None:
    results = [READ, RUNNING, FAILED, RUNNING, RUNNING]
    assert waited_for(results, pages=5) == {1}


def test_lower_ranked_stragglers_extend_nothing() -> None:
    assert waited_for([READ, READ, FAILED, RUNNING, RUNNING], pages=5) == frozenset()


def test_no_wait_once_the_readings_asked_for_are_in_hand() -> None:
    assert waited_for([RUNNING, READ, READ], pages=2) == frozenset()


def test_a_named_page_gets_back_the_time_it_waited_in_hearths_queues() -> None:
    assert named_until(10.0, 3.2, same_host=3) == 13.2
    assert named_until(10.0, 0.0, same_host=3) == 10.0


def test_the_queue_credit_is_bounded_by_the_named_pages_on_its_host() -> None:
    assert named_until(10.0, 60.0, same_host=2) == 10.0 + 2 * NAMED_PACING_S
    assert named_until(10.0, 60.0, same_host=1) == 10.0 + NAMED_PACING_S
