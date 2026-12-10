"""Build the browser images from the inspected base image id."""

import re
from pathlib import Path


def base_tag(base_id: str) -> str:
    """A local tag named by the image ID. Docker's builder cannot use a bare ID in FROM.

    Run ``docker tag <base_id> <base_tag>`` first, then check the tag still resolves to the ID.
    """
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", base_id):
        raise ValueError("pin the base image by its immutable image ID")
    return f"capbench-claude-base:{base_id.removeprefix('sha256:')[:12]}"


def build_argv(dockerfile: Path, tag: str, base_id: str) -> tuple[str, ...]:
    """docker build from the local tag of the pinned base image. Does not run the build."""
    base = base_tag(base_id)
    if not tag.startswith("capbench-"):
        raise ValueError("expected a capbench image tag")
    return (
        "docker",
        "build",
        "--build-arg",
        f"BASE_IMAGE={base}",
        "-f",
        str(dockerfile),
        "-t",
        tag,
        str(dockerfile.parent),
    )
