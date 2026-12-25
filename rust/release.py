"""Build every file of a hearth release and check each one; publishes nothing.

    python rust/release.py [--out dist] [--only TARGET ...]

Makes the source package, a wheel that reads in Python, and one wheel with the library inside for
each system of wheel.py. Needs uv, cargo with the targets' standard libraries, and zig. Ends with
what still stands between these files and publishing them, or with the command that does it.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from datetime import date
from pathlib import Path

from packaging.licenses import canonicalize_license_expression
from wheel import CORE, PLACE, TARGETS, THIRD_PARTY, build, digest, pack

ROOT = CORE.parents[1]
REPOSITORY = "https://github.com/yyatsiuk/hearth"
RAW = "https://raw.githubusercontent.com/yyatsiuk/hearth"
PYTHONS = ("3.12", "3.13", "3.14", "3.15")
LARGEST = 100_000_000  # what PyPI takes without asking
# Where in a library, and how, it says which system and processor it is for.
KIND = {
    "aarch64-apple-darwin": (0, b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01"),
    "x86_64-apple-darwin": (0, b"\xcf\xfa\xed\xfe\x07\x00\x00\x01"),
    "x86_64-unknown-linux-gnu": (18, b"\x3e\x00"),
    "aarch64-unknown-linux-gnu": (18, b"\xb7\x00"),
    "x86_64-pc-windows-gnullvm": (None, b"PE\0\0\x64\x86"),  # after a start of any length
}


def run(*command: str | Path, cwd: Path = ROOT) -> str:
    done = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE, text=True, check=False)  # noqa: S603 - our own tools
    if done.returncode:
        raise SystemExit(f"{done.stdout}\nfailed: {' '.join(map(str, command))}")
    return done.stdout


def say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def need(true: object, otherwise: str) -> None:
    if not true:
        raise SystemExit(f"STOP: {otherwise}")


def one(pattern: str, file: str) -> str:
    found = re.findall(pattern, (ROOT / file).read_text(encoding="utf-8"), re.M)
    need(len(found) == 1, f"{file} does not say {pattern} once")
    return str(found[0])


def check_source() -> str:
    """The library's rules are those of the Python page read, and its licences are known."""
    asked = one(r"^INTERFACE = (\d+)$", "src/hearth/engine/core.py")
    given = one(r"^const INTERFACE: u32 = (\d+);", "rust/core/src/ffi.rs")
    need(asked == given, f"core.py asks for interface {asked}, the library has {given}: port first")
    told = run(sys.executable, "in_step.py", cwd=ROOT / "rust/bench").strip()
    need(told == "in step", f"the Python page read changed (rust/README.md): {told}")
    texts = THIRD_PARTY.read_text(encoding="utf-8")
    held = json.loads(run("cargo", "metadata", "--locked", "--format-version", "1", cwd=CORE))
    for work in held["packages"]:
        if work["source"]:  # Everything but the library itself.
            name = f"{work['name']}-{work['version']}"
            need("MIT" in work["license"], f"{name} has licence {work['license']}")
            need(name in texts, f"{THIRD_PARTY.name} has no text for {name}")
    return one(r'^__version__ = "(.+)"$', "src/hearth/__init__.py")


def staged(folder: Path, version: str) -> Path:
    """A copy of the files Git knows or would add. PyPI shows the README without the repository
    around it, so its links and pictures get full addresses."""
    copy = folder / "source"
    for name in run("git", "ls-files", "-z", "-co", "--exclude-standard").split("\0"):
        if name and (ROOT / name).is_file():
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, copy / name)
    readme = copy / "README.md"
    readme.write_text(full_links(readme.read_text(encoding="utf-8"), version), encoding="utf-8")
    return copy


def full_links(text: str, version: str) -> str:
    def full(found: re.Match[str]) -> str:
        opening, target = found[1], found[2]
        picture = target.startswith("assets/")
        return f"{opening}{RAW if picture else REPOSITORY + '/blob'}/v{version}/{target}"

    return re.sub(r'(\]\(|\b(?:src|srcset|href)=")(?![a-z]+:|[#/])([^)"\s]+)', full, text)


def private() -> list[bytes]:
    """What no file may hold: places on this machine and who built it."""
    mail = subprocess.run(["git", "config", "user.email"], cwd=ROOT, capture_output=True, text=True)  # noqa: S607, PLW1510 - none set is fine
    machine = platform.node().split(".")[0]
    said = [str(Path.home()), str(ROOT), tempfile.gettempdir(), mail.stdout.strip(), machine]
    return [word.encode() for word in said if len(word) > 3]


def members(path: Path) -> dict[str, bytes]:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as held:
            return {name: held.read(name) for name in held.namelist()}
    found = {}
    with tarfile.open(path) as packed:
        for entry in packed:
            if (file := packed.extractfile(entry)) is not None:
                found[entry.name] = file.read()
            need(entry.uname in ("", "root"), f"{path.name} names the user {entry.uname}")
    return found


def check_file(path: Path, version: str, target: str | None) -> None:
    files = members(path)
    user = getpass.getuser().encode()
    for name, data in files.items():
        for word in private():
            need(word not in data, f"{name} in {path.name} holds {word.decode()!r}")
        # The account's name is public in the repository's address and nowhere else.
        rest = re.sub(rb"(github(usercontent)?\.com|gh/|repos)/yyatsiuk\b", b"", data)
        if len(user) > 3 and name.startswith("hearth/"):
            need(user not in rest, f"{name} in {path.name} names the user of this machine")
    need(path.stat().st_size < LARGEST, f"{path.name} is too large for PyPI")
    libraries = {name: data for name, data in files.items() if "hearth_core." in name}
    if path.suffix != ".whl":
        need(not libraries, f"{path.name} holds a compiled file")
        return
    info = f"hearth_reader-{version}.dist-info"
    meta = files[f"{info}/METADATA"].decode()
    need(f"\nVersion: {version}\n" in meta, f"{path.name} has another version")
    said = re.findall(r"^License-Expression: (.+)$", meta, re.M)
    need(said and canonicalize_license_expression(said[0]) == said[0], f"licence {said}")
    for name in re.findall(r"^License-File: (.+)$", meta, re.M):
        need(files.get(f"{info}/licenses/{name}"), f"{path.name} has no {name}")
    for line in files.pop(f"{info}/RECORD").decode().splitlines():
        name, seen, size = line.rsplit(",", 2)
        if seen:
            data = files.pop(name)
            need((seen, size) == (f"sha256={digest(data)}", str(len(data))), f"RECORD: {name}")
    need(not files, f"RECORD of {path.name} leaves out {sorted(files)[:3]}")
    if target is None:
        need(not libraries, f"{path.name} holds a compiled file")
        return
    [(name, data)] = libraries.items()
    need(name == f"{PLACE}/{TARGETS[target][1]}", f"the library is at {name}")
    at, kind = KIND[target]
    fits = kind in data[:1024] if at is None else data.startswith(kind, at)
    need(fits, f"{name} in {path.name} is for another system")


def check_reads(path: Path, *, library: bool) -> None:
    """Installed from the file alone, on every Python: reads a page, and like Python."""
    for number in PYTHONS:
        told = run(
            *("uv", "run", "--quiet", "--isolated", "--no-project", "--python", number),
            *("--with", path, "python", "-I", ROOT / "rust/bench/installed_check.py"),
            *(() if library else ("--without",)),
            cwd=path.parent,
        )
        # An older uv offers a test version of the newest Python, with other letter tables perhaps.
        need(re.match(r"Python [\d.]+ on ", told), f"not a released Python, update uv: {told}")
        say(f"      {told.strip()}")


def here() -> str:
    system = {"Darwin": "apple-darwin", "Linux": "unknown-linux-gnu"}.get(platform.system(), "")
    return f"{'aarch64' if platform.machine() in ('arm64', 'aarch64') else 'x86_64'}-{system}"


def left_to_do(version: str) -> list[str]:
    """What the owner has to do before these files may be published."""
    found = []
    if not re.search(
        rf"^## {re.escape(version)} - \d{{4}}-", (ROOT / "CHANGELOG.md").read_text(), re.M
    ):
        found.append(f"give {version} its date in CHANGELOG.md, for example {date.today()}")
    if "uv tool install hearth-reader" not in (ROOT / "README.md").read_text(encoding="utf-8"):
        found.append("change the install commands in README.md and docs/ from Git to PyPI")
    if run("git", "status", "--porcelain"):
        found.append("commit: these files hold changes that are not in Git")
    if f"v{version}" not in run("git", "tag", "--points-at", "HEAD").split():
        found.append(f"tag the commit: git tag -a v{version} -m 'hearth {version}'")
    return found


def main() -> None:
    ask = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ask.add_argument("--out", type=Path, default=ROOT / "dist")
    ask.add_argument("--only", nargs="*", choices=TARGETS, default=list(TARGETS))
    asked = ask.parse_args()
    out = asked.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("hearth_reader-*"):
        old.unlink()
    version = check_source()
    say(f"ok    hearth {version}: the library is in step with the Python page read")
    with tempfile.TemporaryDirectory() as folder:
        run("uv", "build", "--quiet", "--out-dir", out, staged(Path(folder), version))
    plain = out / f"hearth_reader-{version}-py3-none-any.whl"
    made: dict[Path, str | None] = {out / f"hearth_reader-{version}.tar.gz": None, plain: None}
    for target in asked.only:
        made[pack(plain, target, build(target), out)] = target
    for path, target in made.items():
        check_file(path, version, target)
        say(f"ok    {path.name}  {path.stat().st_size:,} bytes")
        if path == plain or target == here():
            check_reads(path, library=target is not None)
    todo = left_to_do(version)
    if set(asked.only) != set(TARGETS):
        todo.append("build every system, without --only")
    if todo:
        say("Not ready to publish:\n" + "\n".join(f"  - {line}" for line in todo))
    else:
        files = os.path.relpath(out)
        say(f"Ready. To publish: uv publish {files}/hearth_reader-{version}*")


if __name__ == "__main__":
    main()
