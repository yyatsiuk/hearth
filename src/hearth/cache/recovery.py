"""Which cached readings browser recovery cannot change.

The cache keeps a read with browser recovery and one without apart (`document_key`), so that a
remembered block does not stop the attempt. Recovery acts only on a read a bot check blocked
(`engine/challenge/controller.py`), so a page that read fine, or that the site plainly says is
gone, is one answer under both settings. A newer such answer replaces an older one stored under
the other setting, and a read under either setting may use it.
"""

from hearth.models import Document
from hearth.output.warning_text import marked_incomplete

_RECOVERED_TIERS = frozenset({"fallback", "browser_recovery", "browser_http"})
_COPIES = frozenset({"archived_copy", "open_copy", "browser_recovery"})


def same_with_recovery(document: Document) -> bool:
    """A reading taken with recovery off that a read with it on would get unchanged.

    An ok reading of the page itself is the same either way. A block is not: a read without
    recovery leaves the attempt to the next caller.
    """
    return (
        document.ok
        and document.tier not in _RECOVERED_TIERS
        and not set(document.diagnostics.warnings) & _COPIES
        and not document.meta.get("read_instead")
    )


def site_says_gone(document: Document) -> bool:
    """The site's own 404 or 410, which recovery does not try again (hearth's reading of an
    error page is not this: `CacheSettings.ttl_not_found_s`)."""
    return (
        document.status == "not_found"
        and document.http_status in (404, 410)
        and document.tier not in _RECOVERED_TIERS
        and not set(document.diagnostics.warnings) & _COPIES
    )


def recovery_independent(document: Document) -> bool:
    """Both recovery settings would have read this."""
    return same_with_recovery(document) or site_says_gone(document)


def supersedes_other_setting(document: Document) -> bool:
    """A newer reading that replaces what the other recovery setting stored for the page.

    An incomplete one is not enough: the older reading may be the fuller of the two.
    """
    return recovery_independent(document) and not marked_incomplete(document)
