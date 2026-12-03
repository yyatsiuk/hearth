"""Infer the scheme of a web address entered by a caller."""

import re

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)
_BARE_HOST = re.compile(rf"(?:{_LABEL}(?:\.{_LABEL})+\.?|\[[a-f0-9:.]+\])(?::[0-9]+)?", re.I)
_IPV4 = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")


def with_https(value: str) -> str:
    """Infer HTTPS at user entry points. The normal URL and host checks still apply."""
    # A colon after a scheme name is explicit, even for a scheme containing a dot.
    if _SCHEME.match(value):
        return value
    authority, slash, _ = value.partition("/")
    # A bare dotted name is as likely a file as a host (notes.md, main.py, archive.zip are all
    # registrable domains), so only an address that also carries a path is taken for one.
    if not slash or any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in value):
        return value
    try:
        ascii_authority = authority.encode("idna").decode("ascii")
    except UnicodeError:
        return value
    if not _BARE_HOST.fullmatch(ascii_authority):
        return value
    host = ascii_authority.rsplit(":", 1)[0] if not ascii_authority.startswith("[") else ""
    last = host.rstrip(".").rsplit(".", 1)[-1]
    # A version or section directory (v1.2/notes) ends in digits; a host name does not,
    # unless the whole of it is an IP address, which the address guard then judges.
    if host and not (last.isalpha() or last.startswith("xn--") or _IPV4.fullmatch(host)):
        return value
    return "https://" + value
