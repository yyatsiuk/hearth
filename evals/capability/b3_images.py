"""Build the browser images from the inspected base image id."""

import re
from pathlib import Path


def build_argv(dockerfile: Path, tag: str, base_id: str) -> tuple[str, ...]:
    """docker build with the base image pinned by id. Does not run the build."""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", base_id):
        raise ValueError("pin the base image by its immutable image ID")
    if not tag.startswith("capbench-"):
        raise ValueError("expected a capbench image tag")
    return (
        "docker",
        "build",
        "--build-arg",
        f"BASE_IMAGE={base_id}",
        "-f",
        str(dockerfile),
        "-t",
        tag,
        str(dockerfile.parent),
    )
