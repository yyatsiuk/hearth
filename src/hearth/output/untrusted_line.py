"""One line of page text that is printed beside, not inside, a token-delimited block.

Delimiters carry a random token, so page text cannot forge a closing line. What can still
happen is page text, printed outside any block, that reads as our own: a line that imitates a
delimiter (`--- end of page content (token=...) ---`) or one that carries control and
zero-width characters. This keeps such text to one capped line with those removed. It does not
make the words harmless: only a block labelled untrusted does that, which is why the fields
that can carry a sentence (outline, library snippets) are delimited instead.
"""

import re
import unicodedata

__all__ = ["untrusted_line", "untrusted_url"]

_DASHES = re.compile(r"-{3,}")
_TOKEN = re.compile(r"token\s*=", re.IGNORECASE)


def untrusted_line(value: str, limit: int | None = None) -> str:
    """Single line, no control or format characters, no delimiter look-alikes, capped."""
    cleaned = "".join(
        " " if unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} else char for char in value
    )
    line = " ".join(cleaned.split())
    line = _TOKEN.sub("token:", _DASHES.sub("\N{EN DASH}", line))
    if limit is not None and len(line) > limit:
        line = line[: limit - 1].rstrip() + "\N{HORIZONTAL ELLIPSIS}"
    return line


_TOKEN_WORD = re.compile(r"token(?==)", re.IGNORECASE)


def untrusted_url(address: str, limit: int = 300) -> str:
    """An address printed beside a block, changed only by percent-encoding unreserved letters.

    `%2D` is `-` and `%6F` is `o` to every server, so the address still opens the same page,
    while `---` and `token=` can no longer read as a delimiter. Whitespace and controls are
    encoded too, and the address is capped.
    """
    encoded = "".join(
        f"%{ord(char):02X}"
        if char.isspace() or unicodedata.category(char) in {"Cc", "Cf"}
        else char
        for char in address
    )
    encoded = _DASHES.sub(lambda run: "-" + "%2D" * (len(run[0]) - 2) + "-", encoded)
    encoded = _TOKEN_WORD.sub(
        lambda word: word[0][0] + f"%{ord(word[0][1]):02X}" + word[0][2:], encoded
    )
    return encoded[:limit]
