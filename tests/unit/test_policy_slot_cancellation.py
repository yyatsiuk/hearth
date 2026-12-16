import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from hearth.config import PolicySettings, Settings
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

HOST = "example-forum.com"
URL = f"https://{HOST}/"


class ObservedLock(asyncio.Lock):
    """Signal when a second task tries to acquire the occupied host lock."""

    def __init__(self) -> None:
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self) -> bool:
        if self.locked():
            self.contended.set()
        return await super().acquire()


async def test_cancelling_paced_start_leaves_other_owners_lock_held() -> None:
    sleeping, resume = asyncio.Event(), asyncio.Event()
    now = 0.0

    async def pace(delay: float) -> None:
        nonlocal now
        sleeping.set()
        await resume.wait()
        now += delay

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(default_min_interval_s=1, default_jitter_s=0)),
        clock=lambda: now,
        sleep=pace,
    )
    lock = ObservedLock()
    gate._conditions[HOST] = asyncio.Condition(lock)

    async def read() -> None:
        async with gate.slot(URL, connected=True) as admission:
            assert admission.allowed

    await read()
    pending = asyncio.create_task(read())
    await sleeping.wait()
    await lock.acquire()
    try:
        resume.set()
        await lock.contended.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert lock.locked(), "cancelled start released the other owner's lock"
    finally:
        if lock.locked():
            lock.release()
    assert HOST not in gate._queued
    await read()


async def test_admission_recheck_leaves_host_lock_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = PolicyGate()
    check_started, resume = asyncio.Event(), asyncio.Event()
    original = gate.allows_connected

    async def check(url: str) -> Admission:
        if HOST in gate._queued:
            check_started.set()
            await resume.wait()
        return await original(url)

    monkeypatch.setattr(gate, "allows_connected", check)

    async def read() -> None:
        async with gate.slot(URL, connected=True) as admission:
            assert admission.allowed

    task = asyncio.create_task(read())
    await check_started.wait()
    try:
        assert not gate._conditions[HOST].locked(), "admission check occupied the host lock"
    finally:
        resume.set()
        await task


async def test_cancelled_slot_exit_returns_capacity_and_pending_dispatch() -> None:
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        )
    )
    lock = ObservedLock()
    gate._conditions[HOST] = asyncio.Condition(lock)
    admitted, finish = asyncio.Event(), asyncio.Event()

    async def read() -> None:
        async with gate.network_slot(URL) as lease:
            assert lease.admission.allowed
            admitted.set()
            await finish.wait()

    task = asyncio.create_task(read())
    await admitted.wait()
    async with lock:
        finish.set()
        await lock.contended.wait()
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (gate._active[HOST], HOST in gate._pending_dispatch) == (0, False)
    await read()


async def _slot_across_change(
    gate: PolicyGate,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[], None],
    *,
    connected: bool,
) -> tuple[Admission, list[bool]]:
    lock = ObservedLock()
    gate._conditions[HOST] = asyncio.Condition(lock)
    checked, resume = asyncio.Event(), asyncio.Event()
    decisions: list[bool] = []
    original = gate.allows_connected if connected else gate.allows

    async def observe(url: str) -> Admission:
        decision = await original(url)
        if HOST in gate._queued:  # Observe _start's checks, after slot's initial preflight.
            decisions.append(decision.allowed)
            if len(decisions) == 1:
                checked.set()
                await resume.wait()
        return decision

    monkeypatch.setattr(gate, "allows_connected" if connected else "allows", observe)

    async def read() -> Admission:
        async with gate.slot(URL, connected=connected) as admission:
            return admission

    task = asyncio.create_task(read())
    try:
        async with asyncio.timeout(5):
            await checked.wait()
            assert decisions == [True]
            assert not lock.locked(), "slot admission finished while holding the host lock"
            async with lock:
                resume.set()
                await lock.contended.wait()
                change()
            return await task, decisions
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_policy_change_while_acquiring_host_lock_refuses_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny_host() -> None:
        (tmp_path / "machine-policy.toml").write_text(
            f'[[policy]]\nhost="{HOST}"\ndeny=true\n', encoding="utf-8"
        )

    admission, checks = await _slot_across_change(
        PolicyGate(), monkeypatch, deny_host, connected=True
    )
    assert checks == [True, False]
    assert not admission.allowed


async def test_contended_start_refreshes_an_expired_dns_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0
    lookups: list[float] = []

    async def resolve(host: str) -> tuple[str, ...]:
        lookups.append(now)
        return ("93.184.216.34",)

    monkeypatch.setattr("hearth.policy.gate.time", SimpleNamespace(monotonic=lambda: now))

    def expire_answer() -> None:
        nonlocal now
        assert lookups == [100.0]
        now += 6

    admission, checks = await _slot_across_change(
        PolicyGate(resolver=resolve), monkeypatch, expire_answer, connected=False
    )
    assert checks == [True, True]
    assert lookups == [100.0, 106.0]
    assert admission.allowed
