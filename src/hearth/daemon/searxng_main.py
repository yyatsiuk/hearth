"""Run by SearXNG's own Python, not by hearth's: confine this process, then start it.

usage: python -I searxng_main.py SOURCE CONTROL WRITABLE HOME...
It may read CONTROL, where hearth keeps the settings; what hearth trusts is never in a folder
that this process can write to.
Standard library only. Standard input is a pipe that only the daemon holds open. The system
closes it when the daemon ends in any way, a crash included, and this process then leaves.
"""

import ctypes
import json
import os
import platform
import runpy
import struct
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

# In CONTROL after a start without the sandbox: the reason.
UNCONFINED = "unconfined"


def _leave_with_daemon() -> None:
    while os.read(0, 4096):
        pass
    os._exit(0)


def sandbox_profile(writable: Path, readable: Sequence[Path], private: Sequence[Path]) -> str:
    """macOS rules: what a page that takes this process over could not do.

    It may not start programs, write outside its folder, read the person's files, signal or
    look into other processes, or reach the services of this computer (Docker, SSH agent,
    keychain, a browser's debugging port). It keeps the rest of the network.
    """

    def folders(paths: Sequence[Path]) -> str:
        quoted = (json.dumps(str(path), ensure_ascii=False) for path in paths)
        return " ".join(f"(subpath {path})" for path in quoted)

    # The environment of another process is refused only with both process-info and sysctl-read
    # denied: the kernel asks for either (macOS 27, 2026-12-24). Port 53 is a local name server.
    # The writable folder itself stays as hearth made it: not removed, not turned into a link.
    return f"""(version 1)
(allow default)
(deny process-exec) (deny process-fork) (deny appleevent-send)
(deny file-write*) (allow file-write* {folders([writable])} (literal "/dev/null"))
(deny file-write* (literal {json.dumps(str(writable), ensure_ascii=False)}))
(deny file-read-data {folders(private)})
(allow file-read-data {folders([writable, *readable])})
(deny signal) (allow signal (target self))
(deny process-info*) (allow process-info* (target self))
(deny sysctl-read) (allow sysctl-read (sysctl-name-prefix "hw."))
(deny network-outbound (remote unix-socket) (remote ip "localhost:*"))
(allow network-outbound (remote ip "localhost:53"))
(allow network-outbound (literal "/private/var/run/mDNSResponder"))
(deny mach-lookup)
(allow mach-lookup (global-name "com.apple.SystemConfiguration.configd")
  (global-name "com.apple.SystemConfiguration.DNSConfiguration"))
"""


def python_folders(base: Path) -> list[Path]:
    """Where this Python's own files are. Homebrew's loads libraries from beside its folder."""
    return [base, *(folder.parent for folder in base.parents if folder.name == "Cellar")]


def _confine_macos(profile: str) -> None:
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    # A daemon that is itself in a sandbox cannot add one.
    if library.sandbox_init(profile.encode(), ctypes.c_uint64(0), ctypes.byref(ctypes.c_char_p())):
        raise OSError("macOS refused it")


# Where Linux keeps what a Python program loads. Landlock allows by name and refuses the rest,
# so the home folder stays out by not being here.
_LINUX_READABLE = (
    "/usr", "/lib", "/lib32", "/lib64", "/etc", "/nix/store",
    "/etc/resolv.conf", "/dev/urandom",
)  # fmt: skip
_EXECUTE, _WRITE, _READ, _LIST = 1, 1 << 1, 1 << 2, 1 << 3
_WEB_PORTS = (443, 80, 53)


def _checked(result: int, step: str) -> int:
    if result < 0:
        raise OSError(f"{step}: {os.strerror(ctypes.get_errno())}")
    return result


def _confine_linux(writable: Path, readable: Sequence[Path]) -> None:
    """The same limits from the kernel: Landlock (Linux 5.13) for files, seccomp for the rest.

    Both bind only the calling thread and what it starts, so this runs before any other thread.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    create, add_rule, restrict = (ctypes.c_long(number) for number in (444, 445, 446))
    zero = ctypes.c_ulong(0)
    abi = _checked(libc.syscall(create, ctypes.c_void_p(None), zero, ctypes.c_uint(1)), "Landlock")
    _filter_calls(libc)
    rights = (1 << (13 if abi < 2 else 14 if abi < 3 else 15 if abi < 5 else 16)) - 1
    # Linux 6.7 adds TCP connections by port, 6.12 abstract sockets and signals.
    asked = struct.pack("=QQQ", rights, 2, 3)[: 8 if abi < 4 else 16 if abi < 6 else 24]
    size = ctypes.c_ulong(len(asked))
    rules = _checked(libc.syscall(create, asked, size, ctypes.c_uint(0)), "Landlock rules")

    def allow(kind: int, rule: bytes) -> None:
        added = libc.syscall(add_rule, ctypes.c_int(rules), ctypes.c_int(kind), rule, zero)
        _checked(added, "Landlock rule")

    for port in _WEB_PORTS if abi >= 4 else ():
        allow(2, struct.pack("=QQ", 2, port))
    reading = [(path, _READ | _LIST) for path in (*map(Path, _LINUX_READABLE), *readable)]
    own = [(writable, rights & ~_EXECUTE), (Path("/dev/null"), _READ | _WRITE)]
    for path, wanted in (*reading, *own):
        if path.exists():
            place = os.open(path, os.O_PATH | os.O_CLOEXEC)  # type: ignore[attr-defined,unused-ignore]
            fitting = wanted if path.is_dir() else wanted & (_READ | _WRITE)
            allow(1, struct.pack("=Qi", fitting, place))
            os.close(place)
    _checked(libc.syscall(restrict, ctypes.c_int(rules), zero), "Landlock")
    os.close(rules)


# What Landlock leaves open: starting a program, truncating a file by its path (before Linux
# 6.2), signals (before 6.12), and io_uring, which goes around this filter. By machine: the
# audit number, then the calls `socket`, `socketpair`, `sendto`, `sendmsg`, `sendmmsg`,
# `prlimit64`, `fcntl`, then the refused ones:
# execve, execveat, truncate, io_uring_setup, pidfd_send_signal, kill, tkill, tgkill,
# rt_sigqueueinfo, rt_tgsigqueueinfo.
_LINUX_CALLS = {
    "x86_64": (
        0xC000003E,
        (41, 53, 44, 46, 307, 302, 72),
        (59, 322, 76, 425, 424, 62, 200, 234, 129, 297),
    ),
    "aarch64": (
        0xC00000B7,
        (198, 199, 206, 211, 269, 261, 25),
        (221, 281, 45, 425, 424, 129, 130, 131, 138, 240),
    ),
}


def _call_filter(machine: str) -> bytes:
    """A seccomp program. Sockets are IPv4, IPv6 or netlink (name lookup) only: behind Unix
    sockets listen Docker, D-Bus and SSH agents, and one of a datagram pair can be sent to them.
    Protocols other than TCP and UDP, and a connection made by sending (TCP fast open), would go
    around Landlock's ports. Limits (prlimit64) are its own, and a file sends no other process a
    signal (fcntl)."""
    audit, checked, refused = _LINUX_CALLS[machine]
    new_socket, pair, sendto, sendmsg, sendmmsg, prlimit, fcntl = checked
    load, equal, at_least, any_bit, mask, answer = 0x20, 0x15, 0x35, 0x45, 0x54, 0x06
    # label, operation, value, then where to go if it holds and if not ("" is the next line)
    lines = [
        ("", load, 4, "", ""),
        ("", equal, audit, "", "refuse"),  # another machine's calls have other numbers
        ("", load, 0, "", ""),
        ("", at_least, 0x40000000, "refuse", ""),  # x86's second set of numbers
        *(("", equal, call, "refuse", "") for call in refused),
        ("", equal, new_socket, "socket", ""),
        ("", equal, pair, "pair", ""),
        ("", equal, prlimit, "prlimit", ""),
        ("", equal, fcntl, "fcntl", ""),
        ("", equal, sendmsg, "third", ""),
        ("", equal, sendto, "fourth", ""),
        ("", equal, sendmmsg, "fourth", "allow"),
        ("socket", load, 16, "", ""),
        ("", equal, 16, "protocol", ""),  # netlink
        ("", equal, 2, "protocol", ""),
        ("", equal, 10, "protocol", "refuse"),
        ("protocol", load, 32, "", ""),
        ("", equal, 0, "allow", ""),
        ("", equal, 6, "allow", ""),  # TCP
        ("", equal, 17, "allow", "refuse"),  # UDP
        ("pair", load, 24, "", ""),
        ("", mask, 0xF, "", ""),
        ("", equal, 2, "refuse", "allow"),  # SOCK_DGRAM
        ("prlimit", load, 16, "", ""),
        ("", equal, 0, "allow", "refuse"),  # this process
        ("fcntl", load, 24, "", ""),
        ("", equal, 8, "refuse", ""),  # F_SETOWN
        ("", equal, 10, "refuse", ""),  # F_SETSIG
        ("", equal, 15, "refuse", "allow"),  # F_SETOWN_EX
        ("third", load, 32, "", ""),
        ("", any_bit, 0x20000000, "refuse", "allow"),  # MSG_FASTOPEN
        ("fourth", load, 40, "", ""),
        ("", any_bit, 0x20000000, "refuse", "allow"),
        ("allow", answer, 0x7FFF0000, "", ""),
        ("refuse", answer, 0x00050001, "", ""),  # EPERM
    ]
    at = {label: place for place, (label, *_) in enumerate(lines) if label}

    def jump(place: int, label: str) -> int:
        return at[label] - place - 1 if label else 0

    return b"".join(
        struct.pack("=HBBI", operation, jump(place, yes), jump(place, no), value)
        for place, (_, operation, value, yes, no) in enumerate(lines)
    )


def _filter_calls(libc: ctypes.CDLL) -> None:
    if platform.machine() not in _LINUX_CALLS:
        raise OSError(f"no system call filter for {platform.machine()}")
    code = _call_filter(platform.machine())
    held = ctypes.create_string_buffer(code)
    program, zero = struct.pack("@HP", len(code) // 8, ctypes.addressof(held)), ctypes.c_ulong(0)
    _checked(libc.prctl(38, ctypes.c_ulong(1), zero, zero, zero), "no new privileges")
    _checked(libc.prctl(22, ctypes.c_ulong(2), program, zero, zero), "system call filter")


def confine(writable: Path, readable: Sequence[Path], private: Sequence[Path]) -> None:
    """Raise OSError where the system offers no such limits."""
    if sys.platform == "darwin":
        _confine_macos(sandbox_profile(writable, readable, private))
    else:
        _confine_linux(writable, readable)


def main() -> None:
    writable = Path(sys.argv.pop(3))
    if writable.resolve() != writable:
        raise SystemExit("SearXNG's folder is a link")
    os.chdir(writable)
    source, control, *homes = (Path(argument).resolve() for argument in sys.argv[1:])
    try:
        readable = [source.parent, control, *python_folders(Path(sys.base_prefix).resolve())]
        confine(writable, readable, homes)
    except OSError as exc:
        # Search still works, as it does on a system without a sandbox; hearth doctor says so.
        (control / UNCONFINED).write_text(str(exc), encoding="utf-8")
    threading.Thread(target=_leave_with_daemon, daemon=True).start()
    sys.path.insert(0, str(source))
    sys.argv = ["searx.webapp"]
    runpy.run_module("searx.webapp", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
