"""Can the check fail? Changes one thing at a time in a copy of the ported code, builds it and
runs the check on it.

Every change must be caught. One that is not shows a rule that no recorded case reaches: add a
piece to made_up.py.
usage: prove.py PARCEL [PARCEL ...] [--only TEXT [--only TEXT]]      The changes for a parcel are
                              in prove_changes.py; a builder adds five for his own.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from prove_changes import CHANGES

CORE = Path(__file__).resolve().parents[1] / "core"
QUICK = {"CARGO_PROFILE_RELEASE_OPT_LEVEL": "1", "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "64"}


def caught(core: Path, parcel: str, target: Path) -> bool:
    """On the small pages of the set `tests` first: most changes show there, and it takes
    seconds."""
    return run(core, parcel, target, "--set", "tests") != 0 or run(core, parcel, target) != 0


def run(core: Path, parcel: str, target: Path, *more: str) -> int:
    env = {**os.environ, "HEARTH_RUST_CORE": str(core), "CARGO_TARGET_DIR": str(target), **QUICK}
    done = subprocess.run(  # noqa: S603 - our own check.py
        [sys.executable, "-P", Path(__file__).with_name("check.py"), parcel, *more],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if "does not build" in done.stderr:
        raise SystemExit(done.stderr[-2000:])
    return done.returncode


def main() -> None:
    with tempfile.TemporaryDirectory() as home:
        copy, target = Path(home) / "core", Path(home) / "target"
        shutil.copytree(CORE, copy, ignore=shutil.ignore_patterns("target"))
        missed = 0
        names, *only = " ".join(sys.argv[1:]).split("--only ")
        for parcel in names.split():
            print(
                f"{parcel} as it is: {'passes' if run(copy, parcel, target) == 0 else 'FAILS'}",
                flush=True,
            )
            for name, old, new in CHANGES[parcel]:
                if only and not any(part.strip() in old for part in only):
                    continue
                file = copy / "src" / name
                text = file.read_text()
                if text.count(old) < 1:
                    raise SystemExit(f"{name} no longer holds {old!r}")
                file.write_text(text.replace(old, new, 1))
                found = caught(copy, parcel, target)
                missed += not found
                print(
                    f"  {'caught' if found else 'MISSED'}  {name}: {old}  ->  {new or '(nothing)'}",
                    flush=True,
                )
                file.write_text(text)
    sys.exit(1 if missed else 0)


if __name__ == "__main__":
    main()
