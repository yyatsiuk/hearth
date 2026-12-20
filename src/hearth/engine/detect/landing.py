"""A document address that ended on a front page which never mentions the document.

`home_landing` (text/links.py) needs the same host and a bare `/` path. A publisher that moved
platforms answers its old document addresses with a redirect to another host, and to the
journal's own front page (`/journalx`), so the redirect was read as the paper (2026-12-19: an
old DOI address, read in the recovery browser after a visitor check, returned as `ok` with the
new platform's journal front page). A DOI names one document: a front page that nowhere carries
the DOI the address asked for is not that document's page.
"""

import re
from urllib.parse import unquote, urlsplit

from hearth.models import BlockInfo

# A DOI wherever a publisher's path carries it: /doi/pdf/10.1164/x, /article/10.1007/x,
# a resolver's own /10.1000/x. The suffix is the part that identifies one document; the
# prefix alone is on every page of the publisher.
_DOI = re.compile(r"(?<![0-9a-z])(10\.[0-9]{4,9}/[^\s?#]+)", re.I)
# What a view of the document adds after its DOI.
_VIEW = re.compile(r"(?:\.pdf|/(?:pdf|epdf|full|abs|abstract))$", re.I)


def requested_doi(url: str) -> str | None:
    """The DOI an address's path names, lowercased; None without one."""
    try:
        path = unquote(urlsplit(url).path)
    except ValueError:
        return None
    match = _DOI.search(path)
    return _VIEW.sub("", match[1].rstrip("/.")).lower() if match else None


def lost_document(requested: str, final: str, text: str, markers: str) -> BlockInfo | None:
    """The finding when `final` is a front page that does not mention the DOI `requested` names.

    A front page is a path of at most one segment: a deeper page can be another article, and
    one that never says which document it is stays a reading. `text` and `markers` are the
    page's visible text and attribute values, so a DOI printed on the page or carried by its
    citation metadata or links keeps it a reading.
    """
    doi = requested_doi(requested)
    if doi is None:
        return None
    try:
        path = urlsplit(final).path
    except ValueError:
        return None
    if len([segment for segment in path.split("/") if segment]) > 1:
        return None
    seen = (unquote(final), text, markers, unquote(markers) if "%" in markers else "")
    if any(doi in part.lower() for part in seen):
        return None
    return BlockInfo(
        kind="home_redirect",
        evidence=(
            f"The requested document (DOI {doi}) redirected to the site's front page "
            f"({final}), which does not mention it."
        ),
        suggestion=f"Check the link, or try https://doi.org/{doi}.",
    )
