from unittest.mock import Mock

import pytest
from evals.capability.network import Reject
from evals.capability.pools import LiveSource
from evals.capability.shops_b3 import PageView


def _source(view: PageView) -> LiveSource:
    source = LiveSource.__new__(LiveSource)
    source.net = Mock()
    source.page_view = lambda url: view
    source.gold_observes = True
    return source


def test_the_gold_window_observes_a_rendered_page_without_a_person() -> None:
    text = "Rendered figures appear only after the script runs. " * 30
    view = PageView("https://a.example/app", "App", (), None, None, text=text, links=("x",))
    observed = _source(view)._gold_observation("https://a.example/app")
    assert observed["text"] == text and observed["status"] == 200
    assert observed["manual_outcome"] == "readable" and observed["links"] == ["x"]


@pytest.mark.parametrize(
    "view",
    [
        PageView("https://a.example/", "", (), None, None, text="x", visitor_check=True),
        PageView("https://a.example/", "", (), None, None, text="x", needs_login=True),
        PageView("https://a.example/", "", (), None, None, text="  "),
    ],
)
def test_a_check_a_login_or_a_blank_gold_page_rejects(view: PageView) -> None:
    with pytest.raises(Reject):
        _source(view)._gold_observation("https://a.example/")
