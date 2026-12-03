"""Maintenance feedback protects real address deadlines and backs off gradually."""

import asyncio

import pytest

from hearth.config import PolicySettings, Settings
from hearth.policy.gate import PolicyGate

ROOT = "https://example-forum.com/"
OTHER = "https://other.example-forum.com/"


async def test_widespread_maintenance_needs_nine_distinct_replies_to_wait_over_five_minutes() -> (
    None
):
    now = 0.0

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        clock=lambda: now,
        sleep=sleep,
        random=lambda: 0,
    )
    expected = [2, 4, 8, 16, 32, 64, 128, 256, 512]
    for index, seconds in enumerate(expected):
        address = ROOT + str(index)
        async with gate.slot(address):
            assert now == sum(expected[:index])
            gate.record_cooldown(address, "3600", http_status=503)
        # Check the next sibling with a budget shorter than this step of the backoff.
        deadline = asyncio.get_running_loop().time() + 1
        pause = gate.cooldown_past(ROOT + "sibling", deadline)
        assert pause and pause.address is None and f"in {seconds} s" in pause.block.evidence


async def test_backoff_is_capped_by_the_latest_unexpired_address_deadline() -> None:
    now = 0.0
    gate = PolicyGate(clock=lambda: now)
    gate.record_cooldown(ROOT + "first", "3", http_status=503)
    now = 2
    gate.record_cooldown(ROOT + "second", "2", http_status=503)
    pause = gate.cooldown_past(ROOT + "sibling", asyncio.get_running_loop().time() + 1)
    assert pause and "in 2 s" in pause.block.evidence


@pytest.mark.parametrize("operation", ["read", "cooldown"])
def test_another_host_clears_expired_addresses(operation: str) -> None:
    now = 0.0
    gate = PolicyGate(clock=lambda: now)
    gate.record_cooldown(ROOT + "old", "60", http_status=503)
    now = 60
    if operation == "read":
        assert gate.cooldown_past(OTHER, 1) is None
    else:
        gate.record_cooldown(OTHER, "1", http_status=429)
    assert not gate._throttle._address_pauses


async def test_full_address_table_preserves_active_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.policy.throttle._ADDRESS_PAUSE_LIMIT", 1, raising=False)
    now = 0.0
    gate = PolicyGate(clock=lambda: now)
    gate.record_cooldown(ROOT + "first", "3600", http_status=503)
    gate.record_cooldown(OTHER + "second", "3600", http_status=503)
    now += 10
    deadline = asyncio.get_running_loop().time() + 30
    first = gate.cooldown_past(ROOT + "first", deadline)
    assert first and first.address == ROOT + "first"
    assert gate.cooldown_past(ROOT + "sibling", deadline) is None
    # With no free slot, keep the overflowing address protected by its own host's pause.
    second = gate.cooldown_past(OTHER + "second", deadline)
    assert second and second.address is None and "3590 s" in second.block.evidence
    assert len(gate._throttle._address_pauses) == 1
    gate.record_cooldown(OTHER + "healthy", None, http_status=200)
    assert gate.cooldown_past(OTHER + "second", deadline)


async def test_in_flight_success_cannot_clear_429() -> None:
    gate = PolicyGate(clock=lambda: 0)
    gate.record_cooldown(ROOT + "maintenance", "3600", http_status=503)
    gate.record_cooldown(ROOT + "quota", "60", http_status=429)
    gate.record_cooldown(ROOT + "healthy", None, http_status=200)
    pause = gate.cooldown_past(ROOT + "sibling", asyncio.get_running_loop().time() + 30)
    assert pause and pause.address is None and "60 s" in pause.block.evidence


async def test_in_flight_success_wakes_a_sibling_waiting_for_the_host() -> None:
    waiting = asyncio.Event()

    async def sleep(seconds: float) -> None:
        assert seconds == 2
        waiting.set()
        await asyncio.Future[None]()

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        ),
        clock=lambda: 0,
        sleep=sleep,
    )

    async def read_sibling() -> None:
        async with gate.slot(ROOT + "sibling") as admission:
            assert admission.allowed

    async with gate.slot(ROOT + "healthy"):
        gate.record_cooldown(ROOT + "maintenance", "3600", http_status=503)
        async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
            tasks.create_task(read_sibling())
            await waiting.wait()
            gate.record_cooldown(ROOT + "healthy", None, http_status=200)
