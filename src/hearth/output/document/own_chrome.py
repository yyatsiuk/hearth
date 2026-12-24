"""The one line that tells a person their own Chrome could read a page."""

from typing import Literal
from urllib.parse import urlsplit

from hearth.models import Document
from hearth.output.reply_text import _line

type OfferKind = Literal["refused", "empty"]
# Set at reply time by connected_browser/offer.py, never cached.
OFFER = "own_chrome_offer"
COMMAND = "hearth browser access on"


def own_chrome_line(doc: Document) -> list[str]:
    """Nothing unless this reply carries the offer."""
    kind = doc.meta.get(OFFER)
    if not kind:
        return []
    host = _line(urlsplit(doc.url).hostname or "This site")
    happened = (
        f"{host} gave hearth's own browser an almost empty page"
        if kind == "empty"
        else f"{host} refused hearth's own browser"
    )
    return [
        f"For the user: {happened}. Such pages often open in a person's own Chrome. To let "
        f"hearth read through yours, run `{COMMAND}` in a terminal. "
        "(Agent: pass this on; the user decides, do not run it.)"
    ]
