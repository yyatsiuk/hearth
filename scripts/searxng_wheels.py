"""Write tests/fixtures/searxng_wheels.json: the files PyPI has for the packages of hearth's own
SearXNG, one for each Python and system that `hearth setup` can meet.

    uv run python scripts/searxng_wheels.py

Run it after every change of src/hearth/setup/data/searxng/requirements.txt. That file holds
hashes without file names, so only with this list can a test without network tell that a package
has nothing to install for some Python (tests/unit/test_searxng_wheels.py).
"""

import json
import re
from pathlib import Path

import httpx
from packaging.tags import Tag, compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "src/hearth/setup/data/searxng/requirements.txt"
LIST = ROOT / "tests/fixtures/searxng_wheels.json"
# uv fetches the newest Python where there is none, whatever pyproject.toml names as tested.
PYTHONS = ("3.12", "3.13", "3.14", "3.15")
SYSTEMS = {
    "macOS arm64": tuple(mac_platforms((14, 0), "arm64")),
    "macOS x86_64": tuple(mac_platforms((14, 0), "x86_64")),
    # The C library of the oldest Linux hearth was tested on, Ubuntu 22.04, and all before it.
    **{
        f"Linux {cpu}": (
            *(f"manylinux_2_{minor}_{cpu}" for minor in range(35, 16, -1)),
            f"manylinux2014_{cpu}",
        )
        for cpu in ("x86_64", "aarch64")
    },
}


def locked(text: str) -> dict[str, tuple[str, frozenset[str]]]:
    """Each package with its version and the hashes that may be installed."""
    found = {}
    for entry in re.split(r"\n(?=[a-z])", text):
        if named := re.match(r"([\w.-]+)==([^\s;\\]+)", entry):
            hashes = frozenset(re.findall(r"--hash=sha256:(\w{64})", entry))
            found[named[1]] = (named[2], hashes)
    return found


def accepted(python: str, system: str) -> frozenset[Tag]:
    version = tuple(int(part) for part in python.split("."))
    interpreter = f"cp{python.replace('.', '')}"
    platforms = SYSTEMS[system]
    return frozenset(
        [
            *cpython_tags(version, [interpreter], platforms),
            *compatible_tags(version, interpreter, platforms),
        ]
    )


def fitting(names: list[str], python: str, system: str) -> list[str]:
    tags = accepted(python, system)
    return sorted(name for name in names if parse_wheel_filename(name)[3] & tags)


def main() -> None:
    chosen: dict[str, dict[str, str]] = {}
    for package, (version, hashes) in locked(LOCK.read_text(encoding="utf-8")).items():
        reply = httpx.get(f"https://pypi.org/pypi/{package}/{version}/json", timeout=30)
        wheels = {
            file["filename"]: file["digests"]["sha256"]
            for file in reply.raise_for_status().json()["urls"]
            if file["packagetype"] == "bdist_wheel" and file["digests"]["sha256"] in hashes
        }
        first = {
            found[0]
            for python in PYTHONS
            for system in SYSTEMS
            if (found := fitting(list(wheels), python, system))
        }
        chosen[package] = {name: wheels[name] for name in sorted(first)}
    LIST.write_text(json.dumps(chosen, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
