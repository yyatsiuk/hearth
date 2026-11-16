"""Safe failures for a required egress route."""

import re


class EgressUnavailable(ConnectionError):
    def __init__(self, route: str) -> None:
        self.route = route if re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", route) else "configured"
        super().__init__(f"egress_unavailable: route '{self.route}' is unavailable")
