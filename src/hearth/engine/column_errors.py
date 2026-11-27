"""The next step when a data interface rejects a column it does not know."""

import re
from urllib.parse import unquote, urlsplit, urlunsplit

# How services word it: Socrata "No such column: issued_date", SQL-backed APIs
# "Unknown column 'x'" or "column x does not exist".
_UNKNOWN = re.compile(
    r"no such column:?\s*[`'\"]?(?P<a>[\w.:@-]+)"
    r"|unknown (?:column|field):?\s*[`'\"]?(?P<b>[\w.:@-]+)"
    r"|column\s+[`'\"]?(?P<c>[\w.:@-]+)[`'\"]?\s+does not exist",
    re.I,
)
# A Socrata dataset address: /resource/<four>-<four>(.json|.csv|.geojson|.xml).
_SOCRATA = re.compile(r"/resource/[a-z0-9]{4}-[a-z0-9]{4}(?:\.(?:json|csv|geojson|xml))?", re.I)


def column_step(url: str, message: str) -> str | None:
    """Say how to see the columns: the service's own reply did not list them.

    Austin's permits answered "No such column: issued_date" (the column is issue_date),
    and the next step only said to check the parameters (2026-11-26 civic re-run).
    """
    found = _UNKNOWN.search(message)
    if not found:
        return None
    column = next(name for name in found.groups() if name)
    parts = urlsplit(url)
    socrata = bool(_SOCRATA.fullmatch(parts.path)) or any(
        unquote(pair).startswith("$") for pair in parts.query.split("&")
    )
    if socrata:
        one = urlunsplit((parts.scheme, parts.netloc, parts.path, "$limit=1", ""))
        return (
            f"The service has no column named {column}. Read one record to see its column "
            f"names: {one}, then ask again with a name it shows."
        )
    return (
        f"The service has no column named {column}. Read one record without the column "
        "parameters to see the names it uses, then ask again with one of them."
    )
