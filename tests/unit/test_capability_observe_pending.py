from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from evals.capability.capture_manual import ObservationPending, observe
from evals.capability.network import Reject
from evals.capability.observe_pending import Ui, clipboard_html, read_copy, run, waiting

URL = "https://draw.example/guide/start"
HTML = """<html><body>
<nav><a href="/">Home</a><a href="mailto:team@draw.example">Mail</a></nav>
<h1>Getting <b>started</b></h1>
<p>Install the tool, then <a href="install#steps">read the steps</a>.</p>
<h2>Mark a tile</h2>
<pre><code>tile.mark(3)
</code></pre>
<a href="/">Home again</a>
</body></html>"""


def test_a_copied_page_gives_its_heading_links_and_code_blocks() -> None:
    copied = read_copy(URL, "Getting started\nInstall the tool", HTML)
    assert copied.heading == "Getting started"
    assert copied.links == ("https://draw.example/", "https://draw.example/guide/install#steps")
    assert copied.code == (("Mark a tile", "tile.mark(3)\n"),)


def test_applescript_html_clipboard_is_decoded() -> None:
    hexed = b"<h1>Hi</h1>".hex().upper()
    assert clipboard_html(f"«data HTML{hexed}»\n") == "<h1>Hi</h1>"
    assert clipboard_html("") == ""
    assert clipboard_html("«data HTMLzz»") == ""


def _ui(answers: list[str], copies: list[tuple[str, str]], when: datetime) -> tuple[Ui, list[str]]:
    opened: list[str] = []
    replies: Iterator[str] = iter(answers)
    clips: Iterator[tuple[str, str]] = iter(copies)
    ui = Ui(
        open_private=opened.append,
        clipboard=lambda: next(clips),
        title=lambda: "Start - Draw docs",
        ask=lambda _prompt: next(replies),
        say=lambda _msg: None,
        now=lambda: when,
    )
    return ui, opened


def test_a_saved_observation_is_what_the_capture_accepts(tmp_path: Path) -> None:
    with pytest.raises(ObservationPending):
        observe(tmp_path, URL, True, reason="empty rendered text")
    when = datetime.now(UTC)
    # A stale clipboard, then the page copy; a wrong key is asked again.
    ui, opened = _ui(
        ["x", "r", "", "y"], [("old clip", ""), ("Getting started\nInstall the tool", HTML)], when
    )
    assert run(tmp_path, ui) == 1
    assert opened == [URL]
    assert waiting(tmp_path / "manual") == []
    seen: list[datetime] = []
    data = observe(tmp_path, URL, True, seen=seen.append)
    assert seen == [when]
    assert data["manual_outcome"] == "readable"
    assert data["title"] == "Start - Draw docs"
    assert data["heading"] == "Getting started"
    assert data["code"] == [["Mark a tile", "tile.mark(3)\n"]]


def test_an_unchanged_clipboard_is_not_taken_as_the_page(tmp_path: Path) -> None:
    with pytest.raises(ObservationPending):
        observe(tmp_path, URL, True)
    ui, _ = _ui(
        ["r", "", "", "y"],
        [("old clip", ""), ("old clip", ""), ("Page text", "<h1>Page</h1>")],
        datetime.now(UTC),
    )
    assert run(tmp_path, ui) == 1
    assert observe(tmp_path, URL, True)["text"] == "Page text"


def test_a_login_wall_and_a_declined_save(tmp_path: Path) -> None:
    with pytest.raises(ObservationPending):
        observe(tmp_path, URL, True)
    when = datetime.now(UTC)
    declined, _ = _ui(["l", "", "n"], [("old", ""), ("Sign in to read", "")], when)
    assert run(tmp_path, declined) == 0
    assert len(waiting(tmp_path / "manual")) == 1
    walled, _ = _ui(["l", "", "y"], [("old", ""), ("Sign in to read", "")], when)
    assert run(tmp_path, walled) == 1
    data = observe(tmp_path, URL, True)
    assert (data["manual_outcome"], data["cause"]) == ("walled", "login")


def test_a_visitor_check_needs_no_copy_and_rejects_the_page(tmp_path: Path) -> None:
    with pytest.raises(ObservationPending):
        observe(tmp_path, URL, True)
    ui, _ = _ui(["v", "", "y"], [("old", ""), ("old", "")], datetime.now(UTC))
    assert run(tmp_path, ui) == 1
    with pytest.raises(Reject, match="visitor check"):
        observe(tmp_path, URL, True)
