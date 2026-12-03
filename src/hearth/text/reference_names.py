"""Names printed in reference signatures and command-line option declarations."""

import re

from hearth.text.match_text import compatible

_NAME = r"[^\W\d]\w*(?:(?:\.|::)[^\W\d]\w*)*"
_DECLARATION = re.compile(
    rf"^(?:(?:class|classmethod|staticmethod|async|def)\s+)*(?P<call>{_NAME})\("
    rf"|^class\s+(?P<class>{_NAME})\b"
    r"|^(?P<option>--?[a-zA-Z0-9][\w-]*)(?=[\s=,\[]|$)"
)


def declared_name(text: str, *, code: bool = False) -> str:
    text = text.strip()
    match = _DECLARATION.match(text)
    if match and match.lastgroup:
        return match[match.lastgroup]
    if code and re.fullmatch(_NAME, text) and re.split(r"\.|::", text)[-1][0].isupper():
        return text
    return ""


def signature_names(title: str) -> tuple[str, ...]:
    """The exact qualified and short names in a Markdown heading, before its parameters."""
    names: list[str] = []
    for signature in title.split(" · "):
        text = compatible(signature).replace("`", "").replace(r"\_", "_")
        name = declared_name(
            text, code=signature.startswith("`") and signature.endswith("`")
        ).casefold()
        if name.startswith("-"):
            # Short and long spellings are often printed together, e.g. "-v, --verbose".
            names.extend(re.findall(r"(?<!\S)--?[a-zA-Z0-9][\w-]*", text.casefold()))
        elif name:
            names.extend((name, re.split(r"\.|::", name)[-1]))
    return tuple(names)
