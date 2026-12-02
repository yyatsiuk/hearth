"""Make a verified source tree from a local commit (Python 3.12+, Git and uv).

    .venv/bin/python scripts/public_snapshot.py --offers include ../source
    .venv/bin/python scripts/public_snapshot.py --offers exclude --commit origin/main ../core

The release rules in this checkout are applied to the selected commit. Source passages must
match their anchors. An unsupported revision fails before the destination is installed.
Use a reachable search backend for the doctor check (HEARTH_SEARCH__SEARXNG_URL).
"""

import argparse
import os
import subprocess
import sys
import tarfile
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from snapshot_core import project_core
from snapshot_inventory import Inventory
from snapshot_passages import project
from snapshot_verify import verify

REPO = Path(__file__).resolve().parents[1]


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=REPO)  # noqa: S603, S607


def destination(path: Path) -> Path:
    # resolve() alone would accept a dangling link as a new destination.
    if path.is_symlink() or path.exists():
        raise ValueError(f"Output already exists: {path}")
    path = path.resolve()
    roots = [
        Path(os.fsdecode(field.removeprefix(b"worktree "))).resolve()
        for field in git("worktree", "list", "--porcelain", "-z").split(b"\0")
        if field.startswith(b"worktree ")
    ]
    if any(path.is_relative_to(root) for root in roots):
        raise ValueError(f"Output must be outside the repository: {path}")
    return path


def archive(commit: str, root: Path) -> frozenset[str]:
    archive_path = root.parent / "source.tar"
    subprocess.run(  # noqa: S603
        ["git", "archive", "--format=tar", "-o", str(archive_path), commit],  # noqa: S607
        cwd=REPO,
        check=True,
    )
    with tarfile.open(archive_path) as tree:
        paths = frozenset(member.name for member in tree.getmembers() if not member.isdir())
        tree.extractall(root, filter="data")
    # A Git tree cannot have a symlink as a parent directory. Our mixed-file recipes
    # must also never rewrite a link target. The two tracked setup links point to files.
    for path in root.rglob("*"):
        if path.is_symlink() and (
            not path.resolve().is_relative_to(root.resolve()) or not path.is_file()
        ):
            raise ValueError(f"Invalid link in archive: {path.relative_to(root)}")
    return paths


def describe(root: Path, archived: frozenset[str], removed: frozenset[str]) -> None:
    files = [p for p in root.rglob("*") if p.is_file() or p.is_symlink()]
    actual = {p.relative_to(root).as_posix() for p in files}
    difference = actual ^ (archived - removed)
    if difference:
        raise ValueError(f"Unexpected snapshot file difference: {sorted(difference)}")
    size = sum(p.lstat().st_size for p in files)
    lines = sum(len(p.read_bytes().splitlines()) for p in files if p.suffix == ".py")
    print(f"Tree: {len(files)} files, {size:,} bytes, {lines:,} Python lines", flush=True)
    for folder, count in sorted(Counter(str(Path(name).parent) for name in removed).items()):
        print(f"  removed {folder}: {count}", flush=True)


def make_snapshot(path: Path, revision: str, *, include: bool, skip_tests: bool) -> None:
    output = destination(path)
    commit = (
        git("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
    )
    print(f"Archiving {commit} with offers {'included' if include else 'excluded'}", flush=True)
    # Stage on the destination filesystem. New parent directories can wait for verification.
    parent = next(folder for folder in output.parents if folder.exists())
    with TemporaryDirectory(dir=parent, prefix=".snapshot-") as stage:
        root = Path(stage) / "tree"
        archived = archive(commit, root)
        print("PASS git archive", flush=True)
        removed: frozenset[str] = frozenset()
        if not include:
            inventory = Inventory.from_tree(root)
            removed = inventory.removed
            inventory.remove(root)
            project_core(root)
            project(root)
            inventory.check(root)
        describe(root, archived, removed)
        print("PASS snapshot contents", flush=True)
        if not skip_tests:
            verify(root, source=REPO)
        # Reserve the final name exclusively, even if two exporters ran concurrently.
        output.mkdir(parents=True)
        try:
            root.replace(output)
        except OSError:
            output.rmdir()
            raise
    print(f"Created {output}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("output", type=Path, help="New directory outside the repository")
    parser.add_argument("--commit", default="HEAD", help="Local commit or ref (default HEAD)")
    parser.add_argument("--offers", choices=("include", "exclude"), required=True)
    parser.add_argument(
        "--skip-tests", action="store_true", help="Check the tree and omit verification commands"
    )
    args = parser.parse_args()
    try:
        make_snapshot(
            args.output, args.commit, include=args.offers == "include", skip_tests=args.skip_tests
        )
    except (
        OSError,
        ValueError,
        RuntimeError,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"FAIL {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
