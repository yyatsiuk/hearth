"""Export and verify the complete source tree, including all priced-offer kinds.

    .venv/bin/python scripts/public_snapshot.py ../source
    .venv/bin/python scripts/public_snapshot.py --commit origin/main ../source

The destination is installed only after verification. The doctor check needs a reachable
search backend (HEARTH_SEARCH__SEARXNG_URL).
"""

import argparse
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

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
    if path.is_relative_to(REPO) or any(path.is_relative_to(root) for root in roots):
        raise ValueError(f"Output must be outside the repository: {path}")
    return path


def archive(commit: str, root: Path) -> None:
    archive_path = root.parent / "source.tar"
    # Historical commits can carry export-ignore or export-subst. Give the archiver
    # its own Git attributes, with the selected commit's object store available read-only.
    archive_repo = root.parent / "archive.git"
    git("init", "--quiet", "--bare", str(archive_repo))
    (archive_repo / "objects/info/alternates").write_bytes(
        git("rev-parse", "--path-format=absolute", "--git-path", "objects")
    )
    (archive_repo / "info/attributes").write_text(
        "* -export-ignore -export-subst\n", encoding="utf-8"
    )
    git(f"--git-dir={archive_repo}", "archive", "--format=tar", "-o", str(archive_path), commit)
    with tarfile.open(archive_path) as tree:
        tree.extractall(root, filter="data")
    # A Git tree cannot have a symlink as a parent directory. The tracked setup links point
    # to files within the export.
    for path in root.rglob("*"):
        if path.is_symlink() and (
            not path.resolve().is_relative_to(root.resolve()) or not path.is_file()
        ):
            raise ValueError(f"Invalid link in archive: {path.relative_to(root)}")


def describe(root: Path, commit: str) -> None:
    files = [p for p in root.rglob("*") if p.is_file() or p.is_symlink()]
    actual = {p.relative_to(root).as_posix() for p in files}
    tracked = {
        os.fsdecode(name)
        for name in git("ls-tree", "-rz", "--name-only", commit).split(b"\0")
        if name
    }
    difference = actual ^ tracked
    if difference:
        raise ValueError(f"Unexpected snapshot file difference: {sorted(difference)}")
    size = sum(p.lstat().st_size for p in files)
    lines = sum(len(p.read_bytes().splitlines()) for p in files if p.suffix == ".py")
    print(f"Tree: {len(files)} files, {size:,} bytes, {lines:,} Python lines", flush=True)


def make_snapshot(path: Path, revision: str, *, skip_tests: bool) -> None:
    output = destination(path)
    commit = (
        git("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
    )
    print(f"Archiving {commit} with all offer kinds", flush=True)
    # Stage on the destination filesystem. New parent directories can wait for verification.
    parent = next(folder for folder in output.parents if folder.exists())
    with TemporaryDirectory(dir=parent, prefix=".snapshot-") as stage:
        root = Path(stage) / "tree"
        archive(commit, root)
        print("PASS git archive", flush=True)
        describe(root, commit)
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
    parser.add_argument("--offers", choices=("include",), help=argparse.SUPPRESS)
    parser.add_argument(
        "--skip-tests", action="store_true", help="Check the tree and omit verification commands"
    )
    args = parser.parse_args()
    try:
        make_snapshot(args.output, args.commit, skip_tests=args.skip_tests)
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
