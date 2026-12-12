import random

import pytest
from evals.capability import qualify_extreme
from evals.capability.network import Reject
from evals.capability.tasks import VERY_HARD

SERVER = " ".join(
    f"The archive keeps every issue of the society journal from volume {i} onward in print."
    for i in range(40)
)
SCRIPT = (
    "Live standings after the third round show the visiting crew ahead by eleven points "
    "with the harbour race still to come on Sunday afternoon."
)


def _snap() -> dict[str, object]:
    return {"text": SERVER + "\n\n" + SCRIPT, "plain": SERVER, "status": 200}


def _recipe(**extra: str) -> dict[str, object]:
    return {"tier": VERY_HARD, "dial": "B1", **extra}


def test_a_mostly_server_rendered_page_qualifies_by_its_javascript_only_block() -> None:
    data = qualify_extreme.visible("B1", _snap(), random.Random(0), _recipe(js_rule="block"))
    assert data["blocks"][0] == SCRIPT
    assert data["exclude"] == SERVER


def test_without_the_block_rule_the_page_must_be_javascript_as_a_whole() -> None:
    with pytest.raises(Reject, match="plain HTML contains browser text"):
        qualify_extreme.visible("B1", _snap(), random.Random(0), _recipe())


def test_the_block_rule_still_needs_a_javascript_only_block_and_a_real_page() -> None:
    plain_only = {"text": SERVER, "plain": SERVER, "status": 200}
    with pytest.raises(Reject, match="no JS-only block"):
        qualify_extreme.visible("B1", plain_only, random.Random(0), _recipe(js_rule="block"))
    short = {"text": SCRIPT, "plain": "", "status": 200}
    with pytest.raises(Reject, match="short rendered page"):
        qualify_extreme.visible("B1", short, random.Random(0), _recipe(js_rule="block"))
