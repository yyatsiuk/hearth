"""Which request waiting for one host goes first (host_order.py)."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace

from hearth.answers.evidence.read_set import _Page
from hearth.policy.host_order import Waiter, bypasses, goes_later, next_turn


@dataclass(eq=False)
class Place:
    """A page of an evidence call: its rank, and whether its render is its only reading."""

    call: object
    rank: int
    only_render: bool = False
    watchers: list[Callable[[], None]] = field(default_factory=list)

    def key(self, *, urgent: bool) -> tuple[int, ...]:
        return (0 if urgent or self.only_render else 1, self.rank)

    def watch(self, wake: Callable[[], None]) -> Callable[[], None]:
        self.watchers.append(wake)
        return lambda: self.watchers.remove(wake)

    def rendering(self) -> "Place":
        return self


def test_a_better_ranked_render_with_no_plain_reading_goes_before_a_lower_ranked_page() -> None:
    call = object()
    # Result 1's plain request was refused: its render is its only reading.
    first_render = Waiter(urgent=False, place=Place(call, 0, only_render=True))
    sixth_plain = Waiter(urgent=True, place=Place(call, 5))
    waiting = [sixth_plain, first_render]
    assert goes_later(sixth_plain, waiting)
    assert not goes_later(first_render, waiting)


def test_inside_a_call_plain_requests_still_go_before_renders_that_may_be_stood_in_for() -> None:
    call = object()
    # Result 1's plain request is still on its way: its render is a second reading.
    first_render = Waiter(urgent=False, place=Place(call, 0))
    second_plain = Waiter(urgent=True, place=Place(call, 1))
    waiting = [first_render, second_plain]
    assert goes_later(first_render, waiting)
    assert not goes_later(second_plain, waiting)


def test_pages_of_one_call_go_in_rank_order_whoever_arrived_first() -> None:
    call = object()
    third, first = Waiter(True, Place(call, 2)), Waiter(True, Place(call, 0))
    waiting = [third, first]
    assert goes_later(third, waiting) and not goes_later(first, waiting)


def test_between_calls_the_old_rule_holds() -> None:
    mine, theirs = object(), object()
    my_render = Waiter(urgent=False, place=Place(mine, 0, only_render=True))
    their_plain = Waiter(urgent=True, place=Place(theirs, 4))
    single_scrape = Waiter()
    waiting = [single_scrape, their_plain, my_render]
    # A request that is not urgent waits for an urgent one of other work.
    assert goes_later(my_render, waiting) and goes_later(single_scrape, waiting)
    # Rank means nothing across calls.
    assert not goes_later(their_plain, [their_plain, Waiter(True, Place(mine, 0))])
    assert not goes_later(single_scrape, [single_scrape, Waiter(False, Place(mine, 0, True))])


def test_two_calls_never_wait_for_each_other() -> None:
    a, b = object(), object()
    a_plain = Waiter(urgent=True, place=Place(a, 3))
    a_render = Waiter(urgent=False, place=Place(a, 1, only_render=True))
    b_plain = Waiter(urgent=True, place=Place(b, 4))
    b_render = Waiter(urgent=False, place=Place(b, 0, only_render=True))
    waiting = [a_plain, a_render, b_plain, b_render]
    # Each render waits for the other call's plain request; each plain request would rather
    # defer to its own call's render, which is held, so it does not.
    free = [w for w in waiting if not goes_later(w, waiting)]
    assert set(free) == {a_plain, b_plain}


def test_a_better_ranked_render_sets_up_beside_a_lower_ranked_holder_of_the_same_call() -> None:
    call, other = object(), object()
    third = Waiter(place=Place(call, 2, only_render=True))
    first = Waiter(place=Place(call, 0, only_render=True))
    assert bypasses(first, third)
    assert not bypasses(third, first)
    assert not bypasses(first, Waiter(place=Place(other, 5, only_render=True)))
    assert not bypasses(first, Waiter())
    assert not bypasses(first, None)


def test_a_free_turn_goes_to_the_first_waiters_call_and_its_best_page() -> None:
    a, b = object(), object()
    a_fifth = Waiter(place=Place(a, 4))
    b_first = Waiter(place=Place(b, 0))
    a_second = Waiter(place=Place(a, 1))
    assert next_turn([a_fifth, b_first, a_second]) is a_second
    single = Waiter()
    assert next_turn([single, a_second]) is single
    assert next_turn([]) is None


def test_a_render_goes_behind_its_calls_plain_requests_until_it_is_the_pages_only_reading() -> None:
    call = SimpleNamespace(changed=asyncio.Event())
    first, sixth = _Page(call, 0, "https://example.com/a"), _Page(call, 5, "https://example.com/f")
    render = first.rendering()
    # The page's other requests (a trusted host's plain read, an API) go by rank.
    assert first.key(urgent=False) < sixth.key(urgent=True)
    assert render.key(urgent=False) > sixth.key(urgent=True)
    woken: list[int] = []
    first.watch(lambda: woken.append(1))
    first.declined()  # its plain request was refused
    assert woken == [1] and render.key(urgent=False) < sixth.key(urgent=True)
