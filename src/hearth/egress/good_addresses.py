"""Which address last connected for a host, and the order to try a host's addresses in."""

from collections import OrderedDict

from hearth.egress.addresses import interleaved

# A daemon reads from a few hundred hosts in a session; older ones are asked again.
_MAX_HOSTS = 256


class GoodAddresses:
    """A bounded, least-recently-used memory of the address that last worked for a host.

    A host whose IPv6 does not answer cost the whole OS connect timeout (about 75 s on macOS)
    on every read before this memory and the short attempts that use it (guarded.py).
    """

    def __init__(self, limit: int = _MAX_HOSTS) -> None:
        self._limit = limit
        self._good: OrderedDict[str, str] = OrderedDict()

    def order(self, host: str, addresses: tuple[str, ...]) -> tuple[str, ...]:
        """The address that last worked first, then the two families alternating (RFC 8305)."""
        good = self._good.get(host)
        if good is None or good not in addresses:
            return tuple(interleaved(addresses))
        self._good.move_to_end(host)
        return (good, *interleaved(tuple(a for a in addresses if a != good)))

    def worked(self, host: str, address: str) -> None:
        """Remember the address that connected."""
        self._good[host] = address
        self._good.move_to_end(host)
        while len(self._good) > self._limit:
            self._good.popitem(last=False)

    def failed(self, host: str, address: str) -> None:
        """Forget the host when the address remembered for it did not connect."""
        if self._good.get(host) == address:
            del self._good[host]
