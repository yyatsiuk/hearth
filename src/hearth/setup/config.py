"""Small, atomic edits of user configuration without exposing existing values."""

import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

import tomlkit
from tomlkit.exceptions import ParseError
from tomlkit.toml_document import TOMLDocument

from hearth.system.files import (
    open_nofollow,
    owned_by_user,
    private_mode,
    replace,
    set_mode,
    unlink,
)

_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class ConfigFile:
    path: Path
    original: bytes | None
    mode: int

    @classmethod
    def read(cls, path: Path) -> "ConfigFile":
        try:
            with os.fdopen(open_nofollow(path, os.O_RDONLY, wait=False), "rb") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or not owned_by_user(info):
                    raise ValueError(f"Use a regular file you own at {path}.")
                return cls(path, f.read(), stat.S_IMODE(info.st_mode))
        except FileNotFoundError:
            return cls(path, None, 0o600)

    def toml(self) -> TOMLDocument:
        try:
            # Windows editors save a byte-order mark that TOML does not accept as text.
            return tomlkit.parse((self.original or b"").decode("utf-8-sig"))
        except (UnicodeError, ParseError):
            raise ValueError(f"Fix invalid TOML in {self.path} and retry.") from None

    def _in_original_style(self, content: bytes) -> bytes:
        """Give new content the file's byte-order mark and line endings, so a diff stays small."""
        original = self.original or b""
        content = content.removeprefix(_BOM)
        # Only a file that ends every line with CRLF is converted; a mixed file is kept as parsed.
        if original.count(b"\n") == original.count(b"\r\n") > 0:
            content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        return _BOM + content if original.startswith(_BOM) else content

    def write(self, content: bytes) -> None:
        if content == self.original:
            return
        content = self._in_original_style(content)
        if content == self.original:
            return
        self.path.parent.mkdir(mode=private_mode(self.path.parent), parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(content)
                set_mode(output.fileno(), self.mode)
            if self.read(self.path) != self:
                raise ValueError(f"{self.path} changed during setup. Run the command again.")
            if self.original is None:
                os.link(temporary, self.path)
            else:
                # An editor can hold the file open on Windows, which then refuses the rename.
                replace(temporary, self.path)
        finally:
            unlink(temporary, missing_ok=True)
