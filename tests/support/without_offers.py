"""Run a Python process as if the priced-offer kinds were not installed.

Importing this module refuses every offer module (docs/OFFERS_BOUNDARY.md) the way a
missing package is refused: ModuleNotFoundError naming it. Import it first, in a process of
its own (`python -c "import tests.support.without_offers; ..."`); the refusal lasts for the
life of that process.
"""

import sys
from collections.abc import Sequence
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec
from types import ModuleType

REFUSED = (
    "hearth.cars",
    "hearth.homes",
    "hearth.jobs",
    "hearth.products",
    "hearth.availability",
    "hearth.offers",
    "hearth.availability_types",
    "hearth.cli_cars",
)
REFUSED_PREFIX = "hearth.daemon.offer_"


def refused(name: str) -> bool:
    return name.startswith(REFUSED_PREFIX) or any(
        name == module or name.startswith(module + ".") for module in REFUSED
    )


class _Refuse(MetaPathFinder):
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        if refused(fullname):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


if loaded := sorted(name for name in sys.modules if refused(name)):
    raise RuntimeError(f"Offer modules were imported before the refusal: {loaded}")
sys.meta_path.insert(0, _Refuse())
