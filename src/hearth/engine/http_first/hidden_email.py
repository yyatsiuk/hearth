"""E-mail addresses a hosting service hides from readers without scripts, shown as a browser does.

The service replaces each address in the response by "[email protected]" and keeps the address in
the element's own `data-cfemail` attribute: hexadecimal bytes, the first of them XORed with every
other. A script of its own puts the address back in Chrome; a plain reading does the same here.
"""

from __future__ import annotations

import re

import lxml.html

_HREF = "/cdn-cgi/l/email-protection#"
_HEX = re.compile(r"(?:[0-9a-fA-F]{2}){4,}")


def shown_address(code: str) -> str | None:
    """The hidden text, or None when the code does not hold an address."""
    if not _HEX.fullmatch(code):
        return None
    key, *hidden = bytes.fromhex(code)
    try:
        text = bytes(byte ^ key for byte in hidden).decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if "@" in text and text.isprintable() else None


def show_addresses(document: lxml.html.HtmlElement) -> None:
    """Put the addresses back into a page's own, freshly parsed tree."""
    for element in document.xpath("//*[@data-cfemail]"):
        address = shown_address(element.get("data-cfemail", "").strip())
        if address is None or element.getparent() is None:
            continue
        for child in list(element):
            element.remove(child)
        element.text = address
        element.drop_tag()  # the script leaves text in the element's place
    for link in document.xpath("//a[contains(@href, $hidden)]", hidden=_HREF):
        address = shown_address(link.get("href").partition(_HREF)[2].strip())
        if address is not None:
            link.set("href", f"mailto:{address}")
