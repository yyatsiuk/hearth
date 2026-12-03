"""A 401 is an account page only when it shows one (docs/DESIGN.md section 5, Block detection).

On 2026-11-26 Ticketmaster answered an event's short address with a 401 page that asked the
visitor to wait while it verified them, no form and no authentication scheme, while the
event's full address (the one the site links to, with the event's name in it) read. A bare
401 from a site's edge to an automated reader is a refusal. It is a login wall when the page
shows a sign-in form or title, or when the response names an authentication scheme.
"""

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from hearth.engine.snapshot.model import walk
from hearth.models import BlockInfo

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import PageSnapshot

REFUSAL = BlockInfo(
    kind="http_401",
    evidence=(
        "HTTP 401 with no sign-in form and no authentication scheme named: a refusal from the "
        "site's edge, not an account page"
    ),
    suggestion=(
        "The site refused this reader at its edge. The page's full address, the one the site "
        "itself links to (an event or product address with its name in it), may read: try "
        "that once."
    ),
)
# An attribute whose whole value is "password": an input's type or name.
_PASSWORD = re.compile(r"(?:^|\s)password(?:\s|$)")


def bare_401(
    http_status: int | None,
    headers: Mapping[str, str],
    markers: str,
    *,
    sign_in: bool,
    html: bool,
    snapshot: "PageSnapshot | None" = None,
) -> bool:
    """A 401 HTML page with no sign-in title or form and no authentication scheme named."""
    if http_status != 401 or not html or sign_in or headers.get("www-authenticate", "").strip():
        return False
    return not _password_field(markers, snapshot)


def _password_field(markers: str, snapshot: "PageSnapshot | None") -> bool:
    if snapshot is None:
        return _PASSWORD.search(markers) is not None
    return any(
        node.tag == "input" and node.attrs.get("type", "").lower() == "password"
        for node in walk(snapshot.root)
    )
