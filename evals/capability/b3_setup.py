"""Freeze the benchmark 3 runtime and prepare its Hearth home.

Running this module installs the current commit with pin.install and prints the
browser-access command. It does not turn access on and does not read Chrome.
"""

import argparse
import json
import shlex
import subprocess
from pathlib import Path

from evals.capability import container_lease
from evals.capability.b3_home import SEARCH_CONFIG
from evals.capability.b3_rivals import RIVAL_IMAGES, write_rival_images
from evals.capability.isolation import OWNER, REPO, machine_policy
from evals.capability.pin import install

BENCH = OWNER / ".hearth-bench" / "capability" / "b3"
RUNTIME = BENCH / "runtime"
HOME = BENCH / "home"
TOKEN_FILE = BENCH / "playwright-extension-token"
CHROME = OWNER / "Library/Application Support/Google/Chrome"


def write_home(home: Path) -> None:
    """Create the bench home with the paid fallback off. Policy stays on the machine."""
    target = home.expanduser().resolve()
    if target.is_relative_to(REPO) or target.is_relative_to(OWNER / ".hearth"):
        raise ValueError("benchmark home needs a directory outside the repo and ~/.hearth")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = target / "config.toml"
    config.write_text(SEARCH_CONFIG)
    config.chmod(0o600)


def access_command(hearth: Path, home: Path, chrome: Path) -> str:
    """The exact command the owner runs once, against this home, not ~/.hearth."""
    binary = shlex.quote(str(hearth))
    return (
        f"HEARTH_HOME={shlex.quote(str(home))} {binary} browser access on "
        f"--chrome-user-data-dir {shlex.quote(str(chrome))}"
    )


def current_commit(repo: Path) -> str:
    commit = subprocess.check_output(  # noqa: S603 -- fixed git invocation, no shell
        ["git", "-C", str(repo), "rev-parse", "HEAD"],  # noqa: S607
        text=True,
    ).strip()
    if len(commit) != 40:
        raise ValueError("expected the full commit")
    return commit


def _image_id(tag: str) -> str:
    return container_lease.docker("image", "inspect", tag, "--format", "{{.Id}}")


def pin_images(runtime: Path) -> None:
    """Resolve the local builds once, including for runtimes installed before B3 pins.

    pin.json is rewritten only when an image is new to it: its digest keys the saved grades.
    """
    path = runtime / "pin.json"
    pin = json.loads(path.read_bytes())
    container_lease.local_docker()
    changed = False
    for key, tag in (
        ("wigolo_image", "capbench-claude-wigolo:0.3.6"),
        ("playwright_image", "capbench-claude-playwright:0.0.86"),
    ):
        image = _image_id(tag)
        if pin.get(key) and pin[key] != image:
            raise ValueError(f"pin changed: {key}")
        changed |= pin.get(key) != image
        pin[key] = image
    if changed:
        path.write_text(json.dumps(pin, indent=2) + "\n")
    pin_rival_images(runtime)


def pin_rival_images(runtime: Path) -> Path:
    """Write runtime/pin-rivals.json for cc_tavily and cc_pagesift. pin.json is untouched."""
    container_lease.local_docker()
    return write_rival_images(runtime, {key: _image_id(tag) for key, tag in RIVAL_IMAGES.items()})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--images-only", action="store_true", help="pin builds in an existing runtime"
    )
    parser.add_argument(
        "--rival-images",
        action="store_true",
        help="write runtime/pin-rivals.json for the Tavily and PageSift arms only",
    )
    args = parser.parse_args()
    if args.rival_images:
        print(pin_rival_images(RUNTIME))
        return
    if args.images_only:
        pin_images(RUNTIME)
        return
    if machine_policy() is None:
        raise SystemExit("machine policy ~/.config/hearth/policy.toml is missing")
    hearth = install(RUNTIME, current_commit(REPO))
    pin_images(RUNTIME)
    write_home(HOME)
    print(access_command(hearth, HOME, CHROME))


if __name__ == "__main__":
    main()
