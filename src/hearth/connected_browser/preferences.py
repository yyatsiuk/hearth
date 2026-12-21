"""Short-lived routing hints for one connected profile. No page URLs or content."""

import asyncio
from collections import OrderedDict

# Periodically sample the public reader again even if Chrome keeps succeeding.
_PUBLIC_PROBE_S = 30 * 60
_MAX_ORIGINS = 256


class Preferences:
    def __init__(self) -> None:
        self._until: OrderedDict[str, float] = OrderedDict()

    def prefers(self, origin: str) -> bool:
        if self._until.get(origin, 0) > asyncio.get_running_loop().time():
            return True
        self.forget(origin)
        return False

    def remember(self, origin: str) -> None:
        if self.prefers(origin):
            return
        self._until[origin] = asyncio.get_running_loop().time() + _PUBLIC_PROBE_S
        if len(self._until) > _MAX_ORIGINS:
            self._until.popitem(last=False)

    def forget(self, origin: str) -> None:
        self._until.pop(origin, None)
