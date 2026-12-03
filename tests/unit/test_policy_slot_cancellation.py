import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from hearth.config import PolicySettings, Settings
from hearth.policy import PolicyGate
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


async def test_policy_change_while_acquiring_host_lock_refuses_slot(tmp_path: Path) -> None:
    gate = PolicyGate()
    lock = ObservedLock()
    gate._conditions[HOST] = asyncio.Condition(lock)

    async def read() -> Admission:
        async with gate.slot(URL, connected=True) as admission:
            return admission

    async with lock:
        task = asyncio.create_task(read())
        await lock.contended.wait()
        (tmp_path / "machine-policy.toml").write_text(f'[[policy]]\nhost="{HOST}"\ndeny=true\n')
    assert not (await task).allowed


async def test_contended_start_refreshes_an_expired_dns_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0
    lookups: list[float] = []

    async def resolve(host: str) -> tuple[str, ...]:
        lookups.append(now)
        return ("93.184.216.34",)

    gate = PolicyGate(resolver=resolve)
    lock = ObservedLock()
    gate._conditions[HOST] = asyncio.Condition(lock)
    monkeypatch.setattr("hearth.policy.time", SimpleNamespace(monotonic=lambda: now))

    async def read() -> None:
        async with gate.slot(URL) as admission:
            assert admission.allowed

    async with lock:
        task = asyncio.create_task(read())
        await lock.contended.wait()
        now += 6
    await task
    assert lookups == [100.0, 106.0]
