"""Small, atomic edits of user configuration without exposing existing values."""

import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

import tomlkit
from tomlkit.exceptions import ParseError
from tomlkit.toml_document import TOMLDocument


@dataclass(frozen=True)
class ConfigFile:
    path: Path
    original: bytes | None
    mode: int

    @classmethod
    def read(cls, path: Path) -> "ConfigFile":
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    raise ValueError(f"Use a regular file you own at {path}.")
                return cls(path, f.read(), stat.S_IMODE(info.st_mode))
        except FileNotFoundError:
            return cls(path, None, 0o600)

    def toml(self) -> TOMLDocument:
        try:
            return tomlkit.parse((self.original or b"").decode())
        except (UnicodeError, ParseError):
            raise ValueError(f"Fix invalid TOML in {self.path} and retry.") from None

    def write(self, content: bytes) -> None:
        if content == self.original:
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(content)
                os.fchmod(output.fileno(), self.mode)
            if self.read(self.path) != self:
                raise ValueError(f"{self.path} changed during setup. Run the command again.")
            if self.original is None:
                os.link(temporary, self.path)
            else:
                Path(temporary).replace(self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)
