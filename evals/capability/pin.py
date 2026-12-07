"""Install one exact Hearth commit in a standalone, frozen uv environment."""

import argparse
import json
import re
import subprocess
from pathlib import Path

from evals.capability.container_lease import local_docker
from evals.capability.containers import SHELL_TAG, search_pin
from evals.capability.isolation import CLAUDE, CODEX, REPO, external, policy_hash


def output(args: list[str]) -> str:
    return subprocess.check_output(args, text=True).strip()  # noqa: S603


def install(runtime: Path, commit: str) -> Path:
    runtime = external(runtime)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("pin the full 40-digit commit")
    cli_versions = {
        "claude_version": output([str(CLAUDE), "--version"]),
        "codex_version": output([str(CODEX), "--version"]),
    }
    if cli_versions != {
        "claude_version": "2.1.318 (Claude Code)",
        "codex_version": "codex-cli 0.170.0",
    }:
        raise ValueError(
            "CLI differs from the measured release; re-probe its controls before pinning"
        )
    checkout = runtime / "source"
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A local clone has no inherited worktree changes and never modifies the original checkout.
    output(["git", "clone", "--no-checkout", "--local", str(REPO), str(checkout)])
    output(["git", "-C", str(checkout), "checkout", "--detach", commit])
    output(["uv", "sync", "--project", str(checkout), "--frozen", "--no-dev", "--no-editable"])
    if output(["git", "-C", str(checkout), "rev-parse", "HEAD"]) != commit:
        raise ValueError("installed source revision differs")
    local_docker()
    pin = {
        **search_pin(checkout),
        "commit": commit,
        **cli_versions,
        "policy_sha256": policy_hash(),
        "codex_model": "gpt-6.2-sol",
        "codex_effort": "low",
        "mode": "live",
        "image": output(["docker", "image", "inspect", SHELL_TAG, "--format", "{{.Id}}"]),
    }
    (runtime / "invalid-runs.jsonl").touch(exist_ok=False)
    (runtime / "pin.json").write_text(json.dumps(pin, indent=2) + "\n")
    return checkout / ".venv/bin/hearth"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("commit")
    args = parser.parse_args()
    print(install(args.runtime, args.commit))
