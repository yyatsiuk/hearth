"""Keep seller contact data outside the public vehicle evidence contracts."""

import re
from collections.abc import Iterable
from unicodedata import normalize
from urllib.parse import unquote

_PERSON = re.compile(
    r"(?:private seller|seller|(?:vehicle )?owner|buyer|contact)(?: name)?\s*(?::\s*(.*))?",
    re.I,
)
_NAME = re.compile(r"[^\W\d_]+(?:[ .\u2019'-]+[^\W\d_]+){0,5}")
_PHONE = re.compile(r"(?<!\d)(?:\+?1[ ._/-]?)?\(?\d{3}\)?[ ._/-]+\d{3}[ ._/-]+\d{4}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[\w.-]+-at-[\w.-]+-dot-[a-z]{2,}\b", re.I)
_CONTACT_SLUG = re.compile(
    r"(?:^|[-_/.])(?:call|text|e-?mail|contact|phone|sms|whatsapp)(?:[-_/.]|$)", re.I
)


def has_contact(text: str) -> bool:
    return bool(_PHONE.search(text) or _EMAIL.search(text))


def contact_path(path: str) -> bool:
    text = normalize("NFKC", unquote(path))
    return has_contact(text) or bool(_CONTACT_SLUG.search(text))


def private_names(lines: Iterable[str]) -> frozenset[str]:
    """Collect names from private-person fields, including flattened label/value pairs."""
    names = set()
    pending = False
    for line in lines:
        first = line.split(" · ", 1)[0].strip()
        if not first:
            continue
        label = _PERSON.fullmatch(first)
        raw = (label[1] or "") if label else first if pending else ""
        pending = bool(label and not raw)
        # A state or a contact channel can follow the name on the same visible line.
        candidate = re.split(r"[,|•]|\s+\d|\s+\(", raw, maxsplit=1)[0].strip()
        if _NAME.fullmatch(candidate):
            names.add(candidate.casefold())
    return frozenset(names)


def mentions_private_name(text: str, names: frozenset[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text.casefold()) for name in names)
