import asyncio
import gc
import itertools
import weakref
from contextvars import ContextVar

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.policy.gate import PolicyGate
from hearth.text.urls import normalize_url


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


def test_normalization() -> None:
    assert normalize_url("HTTPS://EXAMPLE.COM:443/a?b=2&utm_source=x&a=1&fbclid=y#z") == (
        "https://example.com/a?b=2&a=1"
    )
    assert normalize_url("https://example.com/?q=a%20b&q=c&mc_eid=x") == (
        "https://example.com/?q=a%20b&q=c"
    )
    for url in (
        "file:///etc/passwd",
        "ftp://example.com",
        "http://",
        "http://user:pass@example.com",
        "http://example.com\\@evil.com",
        "http://example.com/\nsecret",
    ):
        with pytest.raises(ValueError):
            normalize_url(url)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",
        "169.254.169.254",
        "169.254.1.1",
        "0.0.0.0",
        "::",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "224.0.0.1",
    ],
)
async def test_private_address_classes(address: str) -> None:
    host = f"[{address}]" if ":" in address else address
    assert not (await PolicyGate(Settings()).allows(f"http://{host}/")).allowed
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    assert (await gate.allows(f"http://{host}/")).allowed


async def test_dns_answers_all_checked_and_longest_rule() -> None:
    async def mixed(host: str) -> tuple[str, ...]:
        return ("93.184.216.34", "127.0.0.1")

    assert not (await PolicyGate(Settings(), resolver=mixed).allows("https://test.example")).allowed
    gate = PolicyGate(
        Settings(
            policy=(
                HostPolicy(host="example.com", deny=True, note="Dedicated reader"),
                HostPolicy(host="docs.example.com", deny_subdomains=("api",), retry_on_block=False),
            )
        ),
        resolver=public_dns,
    )
    assert (await gate.allows("https://example.com")).reason == "Dedicated reader"
    assert not (await gate.allows("https://x.api.docs.example.com")).allowed
    admission = await gate.allows("https://x.docs.example.com")
    assert admission.allowed and not admission.retry_on_block
    assert (await gate.allows("https://notexample.com")).allowed


async def test_a_kept_address_holds_nothing_of_the_call_that_asked_first() -> None:
    # A daemon keeps the last answers of 512 hosts; each once kept its first caller's whole
    # `evidence` call in memory with it.
    class Remembered:
        pass

    held: ContextVar[Remembered | None] = ContextVar("held", default=None)
    gate = PolicyGate(Settings(), resolver=public_dns)

    async def call() -> weakref.ref[Remembered]:
        remembered = Remembered()
        held.set(remembered)
        assert (await gate.allows("https://example.com")).allowed
        return weakref.ref(remembered)

    remembered = await asyncio.create_task(call())
    await asyncio.sleep(0)  # the loop lets the finished call go on its next turn
    gc.collect()
    assert remembered() is None


async def test_concurrent_pacing_and_denied_never_sleeps() -> None:
    now = [0.0]
    starts: list[float] = []
    active = 0
    peak = 0

    async def sleep(delay: float) -> None:
        now[0] += delay
        await asyncio.sleep(0)

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                default_min_interval_s=2,
                default_jitter_s=0.5,
                default_max_concurrency=2,
            ),
            policy=(HostPolicy(host="denied.example", deny=True),),
        ),
        resolver=public_dns,
        clock=lambda: now[0],
        sleep=sleep,
        random=lambda: 1.0,
    )

    async def request() -> None:
        nonlocal active, peak
        async with gate.slot("https://example.com") as admission:
            assert admission.allowed
            starts.append(now[0])
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0)
            active -= 1

    await asyncio.gather(*(request() for _ in range(6)))
    assert peak <= 2
    assert all(b - a >= 2.5 for a, b in itertools.pairwise(starts))
    before = now[0]
    async with gate.slot("https://denied.example") as admission:
        assert not admission.allowed
    assert now[0] == before
