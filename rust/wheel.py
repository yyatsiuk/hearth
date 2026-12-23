"""Build the library for one platform and pack it as a wheel; `none` packs a wheel without one.

    python wheel.py aarch64-apple-darwin [--out dist]

One file serves every Python version (plain C interface, called through ctypes), so the tag is
py3-none-PLATFORM. The wheel without a library, py3-none-any, is what an installer picks on any
other platform: importing it says so and hearth reads pages in Python. Needs cargo with the
target's standard library, and zig for Linux and Windows.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE / "core"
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
WITH = '''"""The page read of hearth as a shared library; hearth loads it (engine/core.py)."""

from pathlib import Path

LIBRARY = str(Path(__file__).with_name("{file}"))
'''
WITHOUT = '''"""hearth's page read has no library for this system; hearth reads pages in Python."""

raise ImportError("hearth-core has no library for this system")
'''


def version() -> str:
    """The first number is the interface: hearth asks the library for it before the first page."""
    made: str = tomllib.loads((CORE / "Cargo.toml").read_text())["package"]["version"]
    found = re.search(r"const INTERFACE: u32 = (\d+);", (CORE / "src/ffi.rs").read_text())
    if found is None or found[1] != made.split(".", 1)[0]:
        raise SystemExit(
            f"Cargo.toml has version {made}, ffi.rs has INTERFACE {found and found[1]}"
        )
    return made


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


def pack(tag: str, module: dict[str, bytes], out: Path) -> Path:
    number, info = version(), f"hearth_core-{version()}.dist-info"
    tags = [f"Tag: py3-none-{part}" for part in tag.split(".")]
    notices = {
        f"{info}/licenses/{f.name}": f.read_bytes() for f in sorted((HERE / "licenses").iterdir())
    }
    head = [
        "Metadata-Version: 2.4",
        "Name: hearth-core",
        f"Version: {number}",
        "Summary: The page read of hearth as a ready-made library",
        "Project-URL: Repository, https://github.com/yyatsiuk/hearth",
        "License-Expression: Apache-2.0 AND MIT",
        *(f"License-File: {Path(name).name}" for name in notices),
        "Requires-Python: >=3.12",
        "Description-Content-Type: text/markdown",
        "",
        "The page read of [hearth](https://github.com/yyatsiuk/hearth) as a ready-made library.",
        "hearth installs it by itself; there is nothing here to use without hearth.",
    ]
    wheel = [
        "Wheel-Version: 1.0",
        "Generator: hearth",
        f"Root-Is-Purelib: {str(tag == 'any').lower()}",
        *tags,
    ]
    files = {
        **{f"hearth_core/{name}": data for name, data in module.items()},
        **notices,
        f"{info}/METADATA": ("\n".join(head) + "\n").encode(),
        f"{info}/WHEEL": ("\n".join(wheel) + "\n").encode(),
    }
    record = [
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(d).digest()).rstrip(b'=').decode()},{len(d)}"
        for n, d in files.items()
    ]
    files[f"{info}/RECORD"] = ("\n".join([*record, f"{info}/RECORD,,"]) + "\n").encode()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"hearth_core-{number}-py3-none-{tag}.whl"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as packed:
        for name, data in files.items():
            entry = zipfile.ZipInfo(name)  # A fixed date: the same input gives the same file.
            entry.external_attr, entry.compress_type = 0o644 << 16, zipfile.ZIP_DEFLATED
            packed.writestr(entry, data)
    return path


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("target", choices=[*TARGETS, "none"])
    ask.add_argument("--out", type=Path, default=HERE / "dist")
    asked = ask.parse_args()
    if asked.target == "none":
        path = pack("any", {"__init__.py": WITHOUT.encode()}, asked.out)
    else:
        tag, name, _ = TARGETS[asked.target]
        module = {"__init__.py": WITH.format(file=name).encode(), name: build(asked.target)}
        path = pack(tag, module, asked.out)
    sys.stdout.write(f"{path.name}  {path.stat().st_size:,} bytes\n")


if __name__ == "__main__":
    main()
