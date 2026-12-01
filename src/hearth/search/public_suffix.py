"""Publisher labels from the OS's offline ICANN and private suffix snapshot."""

import ctypes
import logging
import sys
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def rules() -> frozenset[str]:
    # Linux publicsuffix or the PSL bundled with the system TLS cookie library (also
    # installed by macOS). Read the data section only. Never run Perl or fetch a list.
    paths = [
        Path("/usr/share/publicsuffix/public_suffix_list.dat"),
        Path("/usr/share/perl5/IO/Socket/SSL/PublicSuffix.pm"),
    ]
    if sys.platform == "darwin":
        paths.extend(
            sorted(
                Path("/System/Library/Perl/Extras").glob("*/IO/Socket/SSL/PublicSuffix.pm"),
                reverse=True,
            )
        )
    for path in paths:
        try:
            data = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except (UnicodeError, OSError) as exc:
            logger.warning("Cannot read system public suffix data: %s", type(exc).__name__)
            continue
        _, begin, rest = data.partition("// ===BEGIN ICANN DOMAINS===")
        records, end, _ = rest.partition("// ===END PRIVATE DOMAINS===")
        if begin and end:
            return frozenset(
                s.strip().lower() for s in records.splitlines() if s and not s.startswith("//")
            )
    if _native() is None:
        logger.warning("No system public suffix list available for publisher alias matching")
    return frozenset()


@lru_cache(maxsize=1)
def _native() -> ctypes.CDLL | None:
    # Minimal Linux images may have only libpsl's compiled-in copy. Its lookup
    # takes a UTF-8 host and returns a suffix of that string, or NULL for a registry.
    if sys.platform != "linux":
        return None
    try:
        lib = ctypes.CDLL("libpsl.so.5")
        lib.psl_builtin.argtypes = []
        lib.psl_builtin.restype = ctypes.c_void_p
        lib.psl_registrable_domain.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.psl_registrable_domain.restype = ctypes.c_char_p
    except (OSError, AttributeError):
        return None
    return lib


def publisher(host: str) -> tuple[str, str] | None:
    """Everything before the public suffix, and the suffix. A suffix has no publisher."""
    if not host or ":" in host or host.rsplit(".", 1)[-1].isdigit():
        return None
    if "xn--" in host:
        try:
            host = host.encode("ascii").decode("idna")
        except UnicodeError:
            return None
    labels = host.split(".")
    known = rules()
    if not known and (lib := _native()) is not None:
        registered: bytes | None = lib.psl_registrable_domain(lib.psl_builtin(), host.encode())
        suffix = registered.decode().partition(".")[2] if registered else ""
        return (host.removesuffix("." + suffix), suffix) if suffix else None
    for i in range(len(labels)):
        suffix = ".".join(labels[i:])
        if "!" + suffix in known:
            return ".".join(labels[: i + 1]), ".".join(labels[i + 1 :])
        if suffix in known or "*." + ".".join(labels[i + 1 :]) in known:
            return (".".join(labels[:i]), suffix) if i else None
    return None
