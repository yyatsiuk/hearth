"""Connect attempts across addresses: a dead family costs seconds, and a good address is kept."""

import httpx
import pytest

from hearth.egress.good_addresses import GoodAddresses
from hearth.egress.guarded import GuardedTransport
from tests.support.engine_defaults import SchemeGate

V6 = ("2001:db8::1", "2001:db8::2")
V4 = ("192.0.2.1", "192.0.2.2")
# A resolver answers IPv6 first, as getaddrinfo does on a dual-stack machine.
MIXED = (*V6, *V4)


class Wire:
    """Fake connections: addresses in `down` do not answer, the rest do; every attempt is kept."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, down: set[str]) -> None:
        self.down = down
        self.attempts: list[tuple[str, object]] = []

        async def handle(_: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
            address = request.url.host
            self.attempts.append((address, request.extensions["timeout"].get("connect")))
            if address in self.down:
                raise httpx.ConnectTimeout("no answer", request=request)
            return httpx.Response(200, content=b"page")

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)

    @property
    def tried(self) -> list[str]:
        return [address for address, _ in self.attempts]


def transport(addresses: tuple[str, ...] = MIXED) -> GuardedTransport:
    async def resolve(host: str) -> tuple[str, ...]:
        return addresses

    return GuardedTransport(SchemeGate(), resolver=resolve)


async def read(
    guarded: GuardedTransport,
    url: str = "https://example.org/",
    limits: httpx.Timeout | None = None,
) -> httpx.Response:
    """One request as the client sends it: its timeouts travel in the request's extensions."""
    sent = (limits or httpx.Timeout(30.0)).as_dict()
    return await guarded.handle_async_request(
        httpx.Request("GET", url, extensions={"timeout": sent})
    )


async def test_families_alternate_and_every_attempt_but_the_last_is_short(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Wire(monkeypatch, down={*V6, V4[0]})
    async with transport() as guarded:
        assert (await read(guarded)).status_code == 200
    # IPv6, IPv4, IPv6, IPv4: the second IPv6 address is not tried before an IPv4 one.
    assert wire.tried == [V6[0], V4[0], V6[1], V4[1]]
    assert [limit for _, limit in wire.attempts] == [2.0, 2.0, 2.0, 30.0]


async def test_a_connect_timeout_falls_through_to_the_next_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Wire(monkeypatch, down=set(V6))
    async with transport() as guarded:
        response = await read(guarded)
    assert response.status_code == 200
    assert wire.tried == [V6[0], V4[0]]


async def test_the_last_address_keeps_the_caller_limit_and_its_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Wire(monkeypatch, down={*V6, *V4})
    async with transport() as guarded:
        with pytest.raises(httpx.ConnectTimeout):
            await read(guarded)
    assert wire.attempts[-1] == (V4[1], 30.0)


async def test_a_shorter_caller_connect_limit_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, down=set(V6))
    async with transport() as guarded:
        await read(guarded, limits=httpx.Timeout(30.0, connect=0.5))
    assert wire.attempts[0][1] == 0.5


async def test_the_address_that_connected_is_tried_first_next_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire = Wire(monkeypatch, down=set(V6))
    async with transport() as guarded:
        await read(guarded)
        wire.attempts.clear()
        await read(guarded)
    assert wire.tried == [V4[0]]


async def test_a_good_address_that_fails_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, down=set(V6))
    async with transport() as guarded:
        await read(guarded)
        wire.down = {V4[0]}
        wire.attempts.clear()
        assert (await read(guarded)).status_code == 200
        # The remembered address failed, so the next read starts from the plain order again.
        wire.down = set()
        wire.attempts.clear()
        await read(guarded)
    assert wire.tried == [V6[0]]


async def test_hosts_do_not_share_a_remembered_address(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, down=set(V6))
    async with transport() as guarded:
        await read(guarded, "https://example.org/")
        wire.attempts.clear()
        await read(guarded, "https://example.com/")
    assert wire.tried == [V6[0], V4[0]]


def test_remembered_hosts_are_bounded_and_least_recently_used_goes_first() -> None:
    memory = GoodAddresses(limit=2)
    for host in ("a.example.org", "b.example.org"):
        memory.worked(host, V4[1])
    memory.order("a.example.org", MIXED)  # a read of "a" makes "b" the oldest
    memory.worked("c.example.org", V4[1])
    assert memory.order("b.example.org", MIXED)[0] == V6[0]
    assert memory.order("a.example.org", MIXED)[0] == V4[1]
    assert memory.order("c.example.org", MIXED)[0] == V4[1]


def test_order_alternates_families_after_the_remembered_address() -> None:
    memory = GoodAddresses()
    memory.worked("example.org", V4[0])
    assert memory.order("example.org", MIXED) == (V4[0], V6[0], V4[1], V6[1])


def test_a_remembered_address_the_resolver_no_longer_returns_is_ignored() -> None:
    memory = GoodAddresses()
    memory.worked("example.org", "192.0.2.99")
    assert memory.order("example.org", MIXED) == (V6[0], V4[0], V6[1], V4[1])


@pytest.mark.parametrize("failed_address", [V4[1], "192.0.2.99"])
def test_only_a_failure_of_the_remembered_address_forgets_the_host(failed_address: str) -> None:
    memory = GoodAddresses()
    memory.worked("example.org", V4[1])
    memory.failed("example.org", failed_address)
    remembered = failed_address != V4[1]
    assert (memory.order("example.org", MIXED)[0] == V4[1]) is remembered
