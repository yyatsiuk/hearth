"""Work done once while one reply is built.

A batch renders each page up to a dozen times to share one budget, and every rendering
selects from its page more than once. Between those calls only the room and the passages
already shown change, so a function of the page and the query alone need not run again.
Inside `one_reply` a function marked `per_reply` answers a repeated call with its first
result; outside it runs as written. Nothing is kept once the reply is built: a `no-store`
page leaves nothing behind.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, cast

# The most one reply remembers: the characters of the arguments, plus a charge per block and
# per result. Past it a call runs as written, so a very long batch costs time, not memory.
# A batch of 24 long encyclopedia articles (296,000 words) charges 200 M of it.
ROOM = 240_000_000
_PER_RESULT = 200
_PER_BLOCK = 40


@dataclass(slots=True)
class _Memo:
    room: int
    # Each result with the arguments it came from, which keeps an identity key from being
    # reused by a later object at the same address.
    found: dict[object, tuple[tuple[object, ...], Any]] = field(default_factory=dict)


_memo: ContextVar[_Memo | None] = ContextVar("hearth_reply_memo", default=None)


@contextmanager
def one_reply() -> Iterator[None]:
    """Remember `per_reply` results until the block ends. A nested use joins the outer one."""
    if _memo.get() is not None:
        yield
        return
    token = _memo.set(_Memo(ROOM))
    try:
        yield
    finally:
        _memo.reset(token)


def remembering() -> bool:
    """Whether this code runs inside `one_reply`."""
    return _memo.get() is not None


def _recalled[R](memo: _Memo, key: object, args: tuple[object, ...], compute: Callable[[], R]) -> R:
    if (held := memo.found.get(key)) is not None:
        return cast(R, held[1])
    result = compute()
    cost = _PER_RESULT
    for arg in args:
        if isinstance(arg, str):
            cost += len(arg)
        elif isinstance(arg, tuple):
            cost += _PER_BLOCK * len(arg)
    if cost <= memo.room:
        memo.room -= cost
        memo.found[key] = args, result
    return result


def per_reply[**P, R](compute: Callable[P, R]) -> Callable[P, R]:
    """`compute` depends on nothing but its positional arguments, which are compared by value.

    Its result is shared between callers, so none of them may change it.
    """

    @wraps(compute)
    def once(*args: P.args, **kwargs: P.kwargs) -> R:
        memo = _memo.get()
        if memo is None or kwargs:
            return compute(*args, **kwargs)
        return _recalled(memo, (compute, args), args, lambda: compute(*args, **kwargs))

    return once


def per_reply_by_identity[**P, R](compute: Callable[P, R]) -> Callable[P, R]:
    """As `per_reply`, with the items of each tuple argument compared by identity.

    For a page of blocks: hashing one costs more than many of the functions it would save,
    and blocks that compare equal can still differ in the fields equality leaves out.
    """

    @wraps(compute)
    def once(*args: P.args, **kwargs: P.kwargs) -> R:
        memo = _memo.get()
        if memo is None or kwargs:
            return compute(*args, **kwargs)
        key = (compute, *(tuple(map(id, a)) if type(a) is tuple else a for a in args))
        return _recalled(memo, key, args, lambda: compute(*args, **kwargs))

    return once
