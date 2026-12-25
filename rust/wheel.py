"""Build the page-read library for one system and put it into hearth's own wheel.

One file serves every Python version (plain C interface, called through ctypes), so the tag is
py3-none-SYSTEM. Needs cargo with the target's standard library, and zig for Linux and Windows.
release.py calls this for every system.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import subprocess
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE / "core"
THIRD_PARTY = HERE / "licenses/THIRD-PARTY.txt"
PLACE = "hearth/engine"  # beside core.py, which looks for the file there
GLIBC = "2.17"  # The oldest glibc of the manylinux wheels hearth's other packages have.
# target: (wheel tag, file name, zig's name of the target)
TARGETS = {
    "aarch64-apple-darwin": ("macosx_11_0_arm64", "libhearth_core.dylib", None),
    "x86_64-apple-darwin": ("macosx_10_13_x86_64", "libhearth_core.dylib", None),
    "x86_64-unknown-linux-gnu": (
        "manylinux_2_17_x86_64.manylinux2014_x86_64",
        "libhearth_core.so",
        f"x86_64-linux-gnu.{GLIBC}",
    ),
    "aarch64-unknown-linux-gnu": (
        "manylinux_2_17_aarch64.manylinux2014_aarch64",
        "libhearth_core.so",
        f"aarch64-linux-gnu.{GLIBC}",
    ),
    "x86_64-pc-windows-gnullvm": ("win_amd64", "hearth_core.dll", "x86_64-windows-gnu"),
}
# What is compiled in besides hearth's own code; the texts are in THIRD-PARTY.txt.
LICENSES = "Apache-2.0 AND MIT AND Unicode-3.0"
ZIG_LICENSES = " AND Apache-2.0 WITH LLVM-exception"
WINDOWS_LICENSES = " AND ZPL-2.1"


def build(target: str) -> bytes:
    _, name, zig = TARGETS[target]
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
    out = Path(os.environ.get("CARGO_TARGET_DIR", CORE / "target")).resolve()
    # Paths of the machine that builds do not belong in a library that others get.
    flags = [f"--remap-path-prefix={home}=cargo", f"--remap-path-prefix={CORE}=hearth-core"]
    env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": "11.0" if "aarch64" in target else "10.13"}
    command = ["cargo", "build", "--profile", "ship", "--locked", "--lib", "--target", target]
    if zig:
        env["ZIG_TARGET"] = zig
        env[f"CARGO_TARGET_{target.upper().replace('-', '_')}_LINKER"] = str(
            HERE / "linkers/zig-cc"
        )
    if "apple" not in target:
        command += ["--config", 'profile.ship.strip="symbols"']
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    subprocess.run(command, cwd=CORE, env=env, check=True)  # noqa: S603 - our own build
    library = out / target / "ship" / name
    if "apple" in target:
        packed = library.with_suffix(".stripped")
        subprocess.run(["strip", "-x", "-o", packed, library], check=True)  # noqa: S603, S607 - Apple's
        # The linker names the file after its place on this machine.
        rename: list[str | Path] = ["install_name_tool", "-id", f"@rpath/{name}", packed]
        subprocess.run(rename, check=True)  # noqa: S603 - Apple's tool, our own file
        # Signed without an identity ("ad hoc"): Apple silicon loads nothing unsigned, and no
        # account is needed.
        sign: list[str | Path] = [
            "codesign",
            "--force",
            "--sign",
            "-",
            "--identifier",
            "hearth-core",
            packed,
        ]
        subprocess.run(sign, check=True)  # noqa: S603 - Apple's tool, our own file
        verify: list[str | Path] = ["codesign", "--verify", "--strict", packed]
        subprocess.run(verify, check=True)  # noqa: S603 - Apple's tool, our own file
        library = packed
    made = library.read_bytes()
    for place in (str(home), str(Path.home()), str(HERE)):
        if place.encode() in made:
            raise SystemExit(f"{library.name} holds a path of this machine")
    if "linux" in target:
        newest = max(
            (tuple(map(int, v.split(b"."))) for v in re.findall(rb"GLIBC_(\d+\.\d+)", made)),
            default=(0, 0),
        )
        if newest > tuple(map(int, GLIBC.split("."))):
            raise SystemExit(f"{library.name} needs glibc {newest}, its tag promises {GLIBC}")
    return made


def pack(plain: Path, target: str, library: bytes, out: Path) -> Path:
    """The plain wheel of hearth with the library, its licences and the system's tag added."""
    tag, name, zig = TARGETS[target]
    with zipfile.ZipFile(plain) as held:
        files = {item: held.read(item) for item in held.namelist()}
    info = next(item for item in files if item.endswith(".dist-info/WHEEL")).rpartition("/")[0]
    del files[f"{info}/RECORD"]
    files[f"{PLACE}/{name}"] = library
    files[f"{info}/licenses/{THIRD_PARTY.name}"] = THIRD_PARTY.read_bytes()
    licenses = LICENSES + ZIG_LICENSES * bool(zig) + WINDOWS_LICENSES * ("windows" in target)
    files[f"{info}/METADATA"] = _swap(
        files[f"{info}/METADATA"],
        {
            "License-Expression: Apache-2.0\n": f"License-Expression: {licenses}\n",
            "License-File: NOTICE\n": f"License-File: NOTICE\nLicense-File: {THIRD_PARTY.name}\n",
        },
    )
    tags = "".join(f"Tag: py3-none-{part}\n" for part in tag.split("."))
    files[f"{info}/WHEEL"] = _swap(
        files[f"{info}/WHEEL"],
        {
            "Root-Is-Purelib: true\n": "Root-Is-Purelib: false\n",
            "Tag: py3-none-any\n": tags,
        },
    )
    record = [f"{item},sha256={digest(data)},{len(data)}\n" for item, data in files.items()]
    files[f"{info}/RECORD"] = "".join([*record, f"{info}/RECORD,,\n"]).encode()
    path = out / plain.name.replace("-any.whl", f"-{tag}.whl")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as packed:
        for item, data in files.items():
            entry = zipfile.ZipInfo(item)  # A fixed date: the same input gives the same file.
            entry.external_attr, entry.compress_type = 0o644 << 16, zipfile.ZIP_DEFLATED
            packed.writestr(entry, data)
    return path


def digest(data: bytes) -> str:
    """As RECORD writes it."""
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def _swap(text: bytes, changes: dict[str, str]) -> bytes:
    for old, new in changes.items():
        if text.count(old.encode()) != 1:
            raise SystemExit(f"the plain wheel does not say {old.strip()!r} once")
        text = text.replace(old.encode(), new.encode())
    return text
