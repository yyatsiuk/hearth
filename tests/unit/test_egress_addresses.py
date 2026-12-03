import asyncio
from unittest.mock import Mock

import pytest

from hearth.egress import addresses as dial
from hearth.egress.errors import EgressUnavailable, OriginRefused
from hearth.egress.selection import ResolvedRoute

IPS = ("2001:db8::1", "2001:db8::2", "192.0.2.1", "192.0.2.2")


async def test_stalled_first_family_yields_to_the_other_before_its_timeout() -> None:
    called = []
    ended = asyncio.Event()
    winner = Mock()

    async def connect(route, ip, port, gate):
        called.append(ip)
        if ip == IPS[0]:
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()
        assert ip == IPS[2]
        return asyncio.StreamReader(), winner

    async with asyncio.timeout(2):
        address, _, writer = await dial.open_admitted(
            ResolvedRoute("direct"), IPS, 443, Mock(), connect
        )
    assert called == [IPS[0], IPS[2]]
    assert ended.is_set() and address == IPS[2] and writer is winner
    winner.close.assert_not_called()


async def test_cancelled_race_closes_late_sockets_and_never_opens_a_third(monkeypatch) -> None:
    monkeypatch.setattr(dial, "_DELAY", 0)
    started = []
    two = asyncio.Event()

    async def connect(route, ip, port, gate):
        writer = Mock()
        started.append(writer)
        if len(started) == 2:
            two.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # A socket may have connected in the same turn as caller cancellation.
            return asyncio.StreamReader(), writer

    race = asyncio.create_task(
        dial.open_admitted(ResolvedRoute("direct"), IPS, 443, Mock(), connect)
    )
    async with asyncio.timeout(2):
        await two.wait()
        race.cancel()
        with pytest.raises(asyncio.CancelledError):
            await race
    assert len(started) == 2
    for writer in started:
        writer.close.assert_called_once_with()


@pytest.mark.parametrize(
    "route", [ResolvedRoute("direct"), ResolvedRoute("office", "http://proxy")]
)
async def test_exhausted_candidates_keep_the_last_connection_error(route) -> None:
    errors = []

    async def connect(route, ip, port, gate):
        error = OriginRefused("refused")
        errors.append((ip, error))
        raise error

    with pytest.raises(OriginRefused) as failure:
        await dial.open_admitted(route, IPS, 443, Mock(), connect)
    expected = [IPS[0]] if route.proxy else [IPS[0], IPS[2], IPS[1], IPS[3]]
    assert [ip for ip, _ in errors] == expected
    assert failure.value is errors[-1][1]


async def test_failed_peer_check_does_not_try_another_address() -> None:
    error = EgressUnavailable("direct")
    error.diagnostics["tunnel_phase"] = "peer_check"
    called = []

    async def connect(route, ip, port, gate):
        called.append(ip)
        raise error

    with pytest.raises(EgressUnavailable) as failure:
        await dial.open_admitted(ResolvedRoute("direct"), IPS, 443, Mock(), connect)
    assert failure.value is error and called == [IPS[0]]


async def test_two_simultaneous_connections_transfer_only_one_socket(monkeypatch) -> None:
    monkeypatch.setattr(dial, "_DELAY", 0)
    started = []
    both = asyncio.Event()

    async def connect(route, ip, port, gate):
        writer = Mock()
        started.append(writer)
        if len(started) == 2:
            both.set()
        await both.wait()
        return asyncio.StreamReader(), writer

    async with asyncio.timeout(2):
        _, _, winner = await dial.open_admitted(ResolvedRoute("direct"), IPS, 443, Mock(), connect)
    assert len(started) == 2 and winner in started
    winner.close.assert_not_called()
    next(writer for writer in started if writer is not winner).close.assert_called_once_with()
