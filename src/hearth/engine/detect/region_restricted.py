"""A redirect to the site's own page for visitors from a region it refuses."""

import re
from urllib.parse import unquote, urlsplit

# A path segment that names the refusal as a whole: region-ban, geo-blocked,
# not-available-in-your-region. Text on the page is not read: the sites word it in their own
# language, and the address is what the site itself chose to call the page.
_SEGMENT = re.compile(
    r"(?:[\w]+[-_])?(?:region|geo|country)[-_]?(?:ban(?:ned)?|block(?:ed|ing)?|restrict(?:ed|ion)?)"
    r"|(?:not[-_]available|unavailable)[-_]in[-_](?:your[-_])?(?:region|country)",
    re.I,
)
# Words of the refusal page: a sentence and a button or two. A page of this address that is
# an article about the topic is far longer.
_MAX_UNITS = 100


def region_restriction(requested: str, final: str, units: int) -> str | None:
    """The segment that names a region refusal when the read was sent there, or None."""
    asked, landed = urlsplit(requested).path.rstrip("/"), urlsplit(final).path.rstrip("/")
    if units >= _MAX_UNITS or asked.lower() == landed.lower():
        return None
    for segment in unquote(landed).split("/"):
        if _SEGMENT.fullmatch(segment):
            return segment
    return None
