"""A rendered page whose only words say it needs JavaScript or another browser."""

import re

from hearth.engine.content import content_units

_SITE = r"(?:this|our|the)\s+(?:web\s?)?(?:site|page|app|application)"
_BROWSERS = r"(?:google\s+)?(?:chrome|chromium|firefox|safari|(?:microsoft\s+)?edge|opera)"
# A sentence of the notice: a single-page app's own fallback, a framework default, or a
# browser-support wall. It tells the reader to switch something on or speaks for the site
# itself. "A menu that works without JavaScript" and "Please use email or phone" are short
# pages of their own, and an error here costs the reader the page.
_NOTICE = re.compile(
    r"(?:you(?:\s+(?:need|must|have|should)(?:\s+to)?)|please|must|need\s+to)\s+enable\s+javascript"
    r"|^enable\s+javascript\b|\benable\s+javascript\s+(?:and\s+cookies\s+)?to\s+(?:continue|run|use|view)"
    r"|^(?:(?:sorry|oops|notice|warning|error)\W+)?javascript\s+"
    r"(?:(?:is|appears\s+to\s+be|seems\s+to\s+be)\s+(?:required|disabled|not\s+enabled|turned\s+off)"
    r"|must\s+be\s+enabled)"
    rf"|\b{_SITE}\s+(?:requires?|needs?)\s+javascript"
    r"|(?:does\s?n[o'\u2019]?t|does\s+not|won['\u2019]t|will\s+not|can(?:['\u2019]t|not)|may\s+not)\s+"
    r"(?:\w+\s+){1,4}without\s+javascript"
    r"|please\s+enable\s+it\b"
    r"|\b(?:your|this)\s+browser\s+(?:is\s+)?"
    r"(?:not\s+supported|unsupported|no\s+longer\s+supported|out\s*of\s*date|outdated)"
    r"|^unsupported\s+browser|^browser\s+not\s+supported"
    r"|please\s+(?:update|upgrade)\s+(?:to\s+)?[^.!?]{0,40}\bbrowser"
    r"|please\s+(?:use|try|switch\s+to|download)\s+[^.!?]{0,40}"
    rf"(?:\b(?:modern|supported|newer|latest|different|another)\b[^.!?]{{0,30}}\bbrowser|\b{_BROWSERS}\b)",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# Words left once the notice sentences are removed: a site name or a "Learn more" link.
_LEFTOVER_UNITS = 8
# Past this many words the page is more than a fallback line.
_MAX_UNITS = 60


def script_required(text: str, read: int) -> str | None:
    """The notice a page shows instead of its content, or None.

    Every sentence of a short page must be the notice, or so little else remains that the
    page has no content of its own.
    """
    if read >= _MAX_UNITS:
        return None
    sentences = [
        s.strip().lstrip("#*> ")
        for s in _SENTENCE.split(" ".join(text.split()) if "\n" not in text else text)
    ]
    notices = [s for s in sentences if s and _NOTICE.search(s)]
    rest = " ".join(s for s in sentences if s and not _NOTICE.search(s))
    if notices and content_units(rest) <= _LEFTOVER_UNITS:
        return " ".join(notices)[:200]
    return None
