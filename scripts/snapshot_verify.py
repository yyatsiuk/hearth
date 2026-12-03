"""Verify a tree export in a disposable copy, including its packaged resources."""

import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path


def _run(
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    *,
    data: bytes | None = None,
    quiet: bool = False,
) -> bytes:
    label = shlex.join([Path(args[0]).name, *args[1:]])
    print(f"Run  {label}", flush=True)
    result = subprocess.run(  # noqa: S603 - argument lists; no shell
        args, cwd=cwd, env=env, input=data, stdout=subprocess.PIPE, check=False
    )
    if result.returncode or not quiet:
        print(result.stdout.decode(errors="replace").rstrip(), flush=True)
    if result.returncode:
        raise RuntimeError(f"{label} exited {result.returncode}")
    print(f"Pass {label}", flush=True)
    return result.stdout


def _environment(tmp: Path) -> dict[str, str]:
    # Child processes get their own HOME (including agent registrations), cache and temp files.
    home, temp = tmp / "home", tmp / "tmp"
    home.mkdir()
    temp.mkdir()
    allowed = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "SSL_CERT_FILE", "PLAYWRIGHT_BROWSERS_PATH")
    return {
        **{key: os.environ[key] for key in allowed if key in os.environ},
        "HOME": str(home),
        "HEARTH_HOME": str(tmp / "h"),
        "TMPDIR": str(temp),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "UV_PROJECT_ENVIRONMENT": str(tmp / "venv"),
        "UV_CACHE_DIR": str(tmp / "uv-cache"),
        "MYPY_CACHE_DIR": str(tmp / "mypy-cache"),
        "RUFF_CACHE_DIR": str(tmp / "ruff-cache"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }


def _indexed_environment(
    tree: Path, source: Path, tmp: Path, env: dict[str, str]
) -> dict[str, str]:
    """Let repository rules list the export and resolve commit IDs in the original object store."""
    git_dir = _run(["git", "rev-parse", "--absolute-git-dir"], source, env, quiet=True)
    indexed = {
        **env,
        "GIT_DIR": os.fsdecode(git_dir).strip(),
        "GIT_WORK_TREE": str(tree),
        "GIT_INDEX_FILE": str(tmp / "index"),
    }
    names = {
        os.fsencode(p.relative_to(tree)) for p in tree.rglob("*") if p.is_file() or p.is_symlink()
    }
    # Only write the temporary index. --info-only prevents adding blobs to the source repository.
    _run(
        [
            "git",
            "-c",
            "core.hooksPath=" + os.devnull,
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.splitIndex=false",
            "update-index",
            "--add",
            "--info-only",
            "-z",
            "--stdin",
        ],
        tree,
        indexed,
        data=b"\0".join(sorted(names)) + b"\0",
    )
    listed = _run(["git", "ls-files", "-z"], tree, indexed, quiet=True)
    if not names or set(listed.split(b"\0")[:-1]) != names:
        raise RuntimeError("Repository rules would not inspect every exported path")
    print(f"Indexed {len(names)} exported paths for repository rules", flush=True)
    return indexed


def _packages(root: Path, dist: Path) -> None:
    expected = {
        p.relative_to(root / "src").as_posix(): p.read_bytes()
        for p in (root / "src/hearth").rglob("*")
        if p.is_file()
    }
    (wheel,) = dist.glob("*.whl")
    with zipfile.ZipFile(wheel) as zipped:
        members = [m for m in zipped.infolist() if not m.is_dir()]
        packaged = {m.filename: zipped.read(m) for m in members if m.filename.startswith("hearth/")}
        _compare_package(wheel, len(members), expected, packaged)
    (sdist,) = dist.glob("*.tar.gz")
    with tarfile.open(sdist) as archived:
        # The legacy catalog path is a link in the sdist. Compare its target bytes too.
        files = [m for m in archived.getmembers() if m.isfile() or m.issym()]
        contents = {}
        prefix = sdist.name.removesuffix(".tar.gz") + "/src/"
        for member in files:
            if member.name.startswith(prefix + "hearth/"):
                stream = archived.extractfile(member)
                if stream is None:
                    raise RuntimeError(f"Unreadable sdist member {member.name}")
                with stream:
                    contents[member.name.removeprefix(prefix)] = stream.read()
        _compare_package(sdist, len(files), expected, contents)
    data = sorted(name for name in expected if not name.endswith((".py", ".pyi")))
    print(f"Package data in both distributions ({len(data)} files):", *data, sep="\n", flush=True)


def _pytest(args: list[str], tree: Path, indexed: dict[str, str]) -> bytes:
    # Some tests require a checkout as well as git ls-files. Expose the Git directory
    # only in the disposable test copy, with all Git index writes redirected.
    gitfile = tree / ".git"
    with gitfile.open("x", encoding="utf-8") as f:
        f.write(f"gitdir: {indexed['GIT_DIR']}\n")
    try:
        return _run(args, tree, indexed)
    finally:
        gitfile.unlink()


def _compare_package(
    archive: Path, file_count: int, expected: dict[str, bytes], actual: dict[str, bytes]
) -> None:
    problems = sorted(
        name for name in actual.keys() | expected if actual.get(name) != expected.get(name)
    )
    if problems:
        raise RuntimeError(f"{archive.name} package differs from export: {', '.join(problems)}")
    print(
        f"Pass {archive.name}: {archive.stat().st_size} bytes, {file_count} files, "
        f"{len(actual)} under hearth/",
        flush=True,
    )


def _smoke(tree: Path, env: dict[str, str], hearth: str) -> None:
    _run([hearth, "--help"], tree, env, quiet=True)
    try:
        _run([hearth, "doctor", "--quick"], tree, env)
        url = "https://example.com"
        args = [hearth, "scrape", url, "--fresh", "--no-fallback", "--json"]
        result = json.loads(_run(args, tree, env, quiet=True))
        if (
            result["status"] != "ok"
            or result["final_url"].rstrip("/") != url
            or "documentation examples" not in result["markdown"].lower()
        ):
            raise RuntimeError(
                f"Unexpected example.com read: {result['status']}, "
                f"{result['final_url']}, {result['markdown'][:160]!r}"
            )
        print(
            f"Pass example.com content: {result['status']}, {len(result['markdown'])} characters",
            flush=True,
        )
    finally:
        _run([hearth, "daemon", "stop"], tree, env)


def verify(root: Path, *, source: Path, search_url: str | None = None) -> None:
    """Run the archive's checks. Only the tracked-file tests need the source Git repository."""
    # The daemon binds a Unix socket beneath HEARTH_HOME, so keep its absolute path short.
    with tempfile.TemporaryDirectory(prefix="ht-check-", dir="/tmp") as directory:
        tmp = Path(directory)
        env = _environment(tmp)
        tree = Path(shutil.copytree(root, tmp / "tree", symlinks=True))
        indexed = _indexed_environment(tree, source, tmp, env)
        _run(["uv", "sync", "--frozen"], tree, env)
        bins = Path(env["UV_PROJECT_ENVIRONMENT"]) / "bin"
        pytest = [str(bins / "pytest"), "-q", "-x", "-p", "no:cacheprovider"]
        rule_files = ["tests/unit/test_repo_rules.py"]
        wording = "tests/unit/test_repo_wording.py"
        if (tree / wording).is_file():
            rule_files.append(wording)
        rules = _pytest([*pytest, *rule_files], tree, indexed)
        if re.search(rb"\b[1-9]\d* skipped\b", rules):
            raise RuntimeError("A repository-rule test skipped the export")
        _run([str(bins / "ruff"), "check", "."], tree, env)
        _run([str(bins / "ruff"), "format", "--check", "."], tree, env)
        _run([str(bins / "mypy")], tree, env)
        dist = tmp / "dist"
        _run(["uv", "build", "--out-dir", str(dist)], tree, env)
        _packages(root, dist)
        _pytest([*pytest, "tests/unit"], tree, indexed)
        url = search_url or os.environ.get("HEARTH_SEARCH__SEARXNG_URL")
        smoke_env = {**env, "HEARTH_SEARCH__SEARXNG_URL": url} if url else env
        _smoke(tree, smoke_env, str(bins / "hearth"))
