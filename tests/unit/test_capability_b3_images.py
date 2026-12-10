from pathlib import Path

import pytest
from evals.capability.b3_images import base_tag, build_argv

BASE = "sha256:" + "e504d9549ffa" + "0" * 52


def test_the_base_is_a_local_tag_named_by_its_image_id() -> None:
    argv = build_argv(
        Path("evals/capability/Dockerfile.wigolo"), "capbench-claude-wigolo:0.3.6", BASE
    )
    assert f"BASE_IMAGE={base_tag(BASE)}" in argv
    assert base_tag(BASE) == "capbench-claude-base:e504d9549ffa"
    assert not any(part.endswith(BASE) for part in argv)


def test_a_mutable_tag_is_refused_as_the_base() -> None:
    with pytest.raises(ValueError, match="image ID"):
        build_argv(Path("Dockerfile"), "capbench-x:1", "capbench-claude:2.1.318")
