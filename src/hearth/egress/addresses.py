"""Connect to already admitted addresses, staggering direct TCP attempts across families."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from ipaddress import ip_address
from itertools import zip_longest

from hearth.egress.errors import EgressUnavailable, OriginRefused
from hearth.egress.selection import ResolvedRoute
from hearth.ports import Gatekeeper

type Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]
type Connect = Callable[[ResolvedRoute, str, int, Gatekeeper], Awaitable[Streams]]
type Connected = tuple[str, asyncio.StreamReader, asyncio.StreamWriter]
_DELAY = 0.25


def _interleaved(addresses: tuple[str, ...]) -> deque[str]:
    families: dict[int, list[str]] = {}
    for address in addresses:
        families.setdefault(ip_address(address).version, []).append(address)
    return deque(ip for pair in zip_longest(*families.values()) for ip in pair if ip is not None)


async def open_admitted(
    route: ResolvedRoute,
    addresses: tuple[str, ...],
    port: int,
    gate: Gatekeeper,
    connect: Connect,
) -> Connected:
    candidates = _interleaved(addresses[:1] if route.proxy else addresses)
    if not candidates:
        raise ValueError("No admitted target address")
    if len(candidates) == 1:
        address = candidates[0]
        reader, writer = await connect(route, address, port, gate)
        return address, reader, writer

    opened: list[asyncio.StreamWriter] = []

    async def attempt(address: str) -> Connected:
        reader, writer = await connect(route, address, port, gate)
        opened.append(writer)
        return address, reader, writer

    active: list[asyncio.Task[Connected]] = []
    winner: Connected | None = None
    try:
        try:
            while winner is None:
                if candidates and len(active) < 2:
                    active.append(asyncio.create_task(attempt(candidates.popleft())))
                # A quick refusal starts the next address immediately. A stalled attempt
                # gives the other family a turn after RFC 8305's recommended delay.
                delay = _DELAY if candidates and len(active) == 1 else None
                done, _ = await asyncio.wait(
                    active, timeout=delay, return_when=asyncio.FIRST_COMPLETED
                )
                # Prefer the first candidate if both finish in the same loop turn.
                for task in sorted(done, key=active.index):
                    active.remove(task)
                    try:
                        connection = task.result()
                    except (OriginRefused, EgressUnavailable) as exc:
                        if (
                            isinstance(exc, EgressUnavailable)
                            and exc.diagnostics.get("tunnel_phase") != "connect"
                        ):
                            raise
                        if not active and not candidates and winner is None:
                            raise
                    else:
                        winner = winner or connection
        finally:
            for task in active:
                task.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)
        # Ownership transfers only after cleanup; cancellation while draining a loser
        # must also close a socket whose connect already succeeded.
        opened.remove(winner[2])
        return winner
    finally:
        for writer in opened:
            writer.close()
