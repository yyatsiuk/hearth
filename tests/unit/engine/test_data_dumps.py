"""A huge JSON or markup string shown as text is replaced by one line saying what it was."""

import html as htmllib
import json

import pytest

from hearth.engine.extract.markdown import to_markdown
from hearth.engine.html import html_markdown, html_tree
from hearth.models import ScrapeOptions

BASE = "https://example.org/page"


PROSE = "<p>" + "The page says something about its subject in a few plain words. " * 4 + "</p>"


def md(markup: str) -> str:
    return html_markdown(markup, BASE)


def big_object(items: int = 120) -> str:
    return json.dumps(
        {f"key{n}": {"id": n, "name": f"item number {n}", "tags": ["a", "b"]} for n in range(items)}
    )


def test_a_json_object_in_a_visible_element_is_left_out_with_its_length() -> None:
    payload = big_object()
    out = md(f"<p>Intro text.</p>{PROSE}<div>{payload}</div><p>After.</p>")
    assert "Intro text." in out and "After." in out
    assert "key5" not in out and "item number" not in out
    assert f"{len(payload):,} characters" in out and "JSON object with 120 keys" in out
    assert len(out) < 500


def test_a_json_array_is_left_out_too() -> None:
    payload = json.dumps([{"id": n, "name": f"row {n}", "note": "x" * 20} for n in range(100)])
    out = md(f"<h1>Rows</h1>{PROSE}<div><span>{payload}</span></div>")
    assert "JSON array of 100 items" in out and "row 5" not in out


def test_json_inside_code_pre_or_textarea_is_kept() -> None:
    payload = big_object()
    assert "key5" in md(f"<pre>{payload}</pre>")
    assert "key5" in md(f"<p><code>{payload}</code></p>")
    assert "key5" in md(f"<p>Config</p><textarea>{payload}</textarea>")


def test_short_json_and_prose_with_braces_are_kept() -> None:
    assert md('<p>{"a": 1, "b": [1, 2, 3]}</p>') == '{"a": 1, "b": \\[1, 2, 3\\]}'
    prose = "Sets are written {like this} and lists [like this]. " * 60
    assert "Sets are written" in md(f"<p>{prose}</p>")
    broken = "[1, 2, " + big_object()[:-1]
    assert "key5" in md(f"<div>{broken}</div>")


def test_markup_source_shown_as_text_is_left_out() -> None:
    source = '<div class="row"><a href="/x">link</a><span>t</span></div>' * 80
    out = md(f"<p>Before.</p>{PROSE}<div>{htmllib.escape(source)}</div>")
    assert "Before." in out and "class=" not in out
    assert f"{len(source):,} characters" in out and "markup" in out


def test_a_page_that_is_one_json_document_is_not_changed() -> None:
    payload = big_object()
    assert "key5" in md(f"<h1>Data</h1><div>{payload}</div>")


def test_a_json_response_cut_off_by_the_page_is_left_out_too() -> None:
    cut = big_object()[:-40]
    out = md(f"<h1>Rows</h1>{PROSE}<div>{cut}</div>")
    assert "JSON data (cut off)" in out and "key5" not in out


def test_full_mode_keeps_the_dump_and_the_line_says_so() -> None:
    markup = f"<p>Intro text.</p>{PROSE}<div>{big_object()}</div>"
    assert "mode full keeps it" in md(markup)
    full = to_markdown(html_tree(markup, BASE), ScrapeOptions(mode="full"))
    assert "item number 5" in full and "Left out" not in full


@pytest.mark.parametrize(
    "payload", ["[" * 60_000 + "]" * 60_000, '{"a":' * 30_000 + "1" + "}" * 30_000]
)
def test_json_nested_past_the_parser_does_not_break_the_read(payload: str) -> None:
    out = md(f"<p>Intro text.</p>{PROSE}<div>{payload}</div><p>After.</p>")
    assert "Intro text." in out and "After." in out
    assert len(out) < 600 and "JSON data nested" in out


def test_a_long_record_is_not_called_nested_for_its_many_brackets() -> None:
    payload = "[" + ",".join(['{"a":[1]}'] * 9_000) + "]"
    assert "a JSON array of 9,000 items" in md(f"<p>Intro text.</p>{PROSE}<div>{payload}</div>")
