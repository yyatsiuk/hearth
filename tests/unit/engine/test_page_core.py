"""The switch between the Python and the Rust page read (engine/core.py), without the library."""

from __future__ import annotations

import json
import runpy
import sys
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import lxml.etree
import lxml.html
import pytest

from hearth.config import ReadingSettings, Settings
from hearth.engine import core
from hearth.engine.document import assemble
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import _without_xhtml_rules, read_plain
from hearth.engine.snapshot import steps
from hearth.engine.snapshot.page import Node, PageSnapshot, decode_snapshot
from hearth.engine.snapshot.steps import FrameSteps, Steps
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource

RUST = Path(__file__).resolve().parents[3] / "rust"
URL = "https://site.example/story"
READ_AT = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
TEXT = "The harbour bridge opened to walkers again after a winter of repairs. " * 12
PAGE = f"<title> Harbour  bridge </title><main><h1>Harbour bridge</h1><p>{TEXT}</p></main>"
Answer = Callable[[str, bytes], bytes]


class Library:
    """Answers like the shared library and remembers what it was asked."""

    def __init__(self, answer: Answer) -> None:
        self.answer = answer
        self.asked: list[tuple[str, dict[str, object], bytes]] = []

    def call(self, command: str, data: bytes) -> bytes:
        head, _, body = data.partition(b"\n")
        self.asked.append((command, json.loads(head or b"{}"), body))
        return self.answer(command, data)


@pytest.fixture(autouse=True)
def python_again() -> Iterator[None]:
    core.reset_counts()
    yield
    core.use("python")
    core.reset_counts()


@pytest.fixture
def switch(monkeypatch: pytest.MonkeyPatch) -> Callable[[core.Mode, Answer], Library]:
    def on(mode: core.Mode, answer: Answer) -> Library:
        library = Library(answer)
        monkeypatch.setattr(core, "_open", lambda _path: library)
        assert core.use(mode) is None
        return library

    return on


def raw() -> RawResource:
    headers = {"Content-Type": "text/html; charset=utf-8", "Set-Cookie": "login=1"}
    return RawResource(
        url=URL, final_url=URL, status=200, headers=headers, body=PAGE.encode(), fetched_at=READ_AT
    )


def reply(**fields: object) -> Answer:
    held = {"url": URL, "final_url": URL, "status": "ok", "title": "Rust's", **fields}
    return lambda _command, _data: json.dumps(held).encode()


def left(reason: str) -> Answer:
    def refuse(_command: str, _data: bytes) -> bytes:
        raise core.LeftToPythonError(reason)

    return refuse


def fault(_command: str, _data: bytes) -> bytes:
    raise RuntimeError("a fault at src/lists.rs:12")


def chrome_reply() -> dict[str, object]:
    strings = ["HTML", "BODY", "P", "#text", TEXT, URL, "Harbour bridge", "block"]
    rare: dict[str, list[int]] = {"index": [], "value": []}
    nodes = {
        "parentIndex": [-1, 0, 1, 2],
        "nodeType": [1, 1, 1, 3],
        "nodeName": [0, 1, 2, 3],
        "nodeValue": [-1, -1, -1, 4],
        "attributes": [[], [], [], []],
        "backendNodeId": [1, 2, 3, 4],
        "shadowRootType": rare,
        "contentDocumentIndex": rare,
        "inputValue": rare,
        "textValue": rare,
        "inputChecked": {"index": []},
        "optionSelected": {"index": []},
    }
    layout = {
        "nodeIndex": [0, 1, 2, 3],
        "styles": [[7] * 8] * 4,
        "bounds": [[0, 0, 800, 600]] * 4,
    }
    document = {
        "documentURL": 5,
        "title": 6,
        "nodes": nodes,
        "layout": layout,
        "contentWidth": 1280,
        "contentHeight": 900,
    }
    return {"documents": [document], "strings": strings}


def capture(**changes: object) -> PageSnapshot:
    made = decode_snapshot(chrome_reply(), url=URL, http_status=200)
    snapshot = replace(made, captured_at=READ_AT, steps=Steps(chrome_reply(), made.root))
    return replace(snapshot, **changes)  # type: ignore[arg-type]


def test_rust_is_the_default_and_python_reads_until_a_daemon_switches() -> None:
    assert Settings().reading == ReadingSettings(core="rust")
    assert not core.active()
    assert not steps.kept()

    document = read_plain(raw(), ScrapeOptions())

    assert document.title == "Harbour bridge"
    assert "opened to walkers" in document.markdown
    assert core.counts() == {}


def _no_package(monkeypatch: pytest.MonkeyPatch, _folder: Path) -> None:
    monkeypatch.setitem(sys.modules, core.PACKAGE, None)


def _empty_package(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """The wheel for a system without a library, with the module wheel.py packs into it."""
    (folder / core.PACKAGE).mkdir()
    made = runpy.run_path(str(RUST / "wheel.py"))["WITHOUT"]
    (folder / core.PACKAGE / "__init__.py").write_text(made, encoding="utf-8")
    monkeypatch.delitem(sys.modules, core.PACKAGE, raising=False)
    monkeypatch.syspath_prepend(str(folder))


def _a_library_that_does_not_load(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    held = SimpleNamespace(LIBRARY=str(folder / "libhearth_core.dylib"))
    monkeypatch.setitem(sys.modules, core.PACKAGE, held)


def _another_python(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """A Python with other letter tables than the library, as 3.12 and 3.14 have."""
    _a_library_that_does_not_load(monkeypatch, folder)
    made = json.dumps({"interface": core.INTERFACE, "unicode": "3.0.0"}).encode()
    monkeypatch.setattr(core, "Library", lambda _path: Library(lambda _command, _data: made))


@pytest.mark.parametrize(
    "without", [_no_package, _empty_package, _a_library_that_does_not_load, _another_python]
)
def test_the_default_without_a_usable_library_reads_as_python_does_and_logs_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    without: Callable[[pytest.MonkeyPatch, Path], None],
) -> None:
    expected = read_plain(raw(), ScrapeOptions())
    without(monkeypatch, tmp_path)

    assert core.use(Settings().reading.core) is not None
    documents = [read_plain(raw(), ScrapeOptions()) for _ in range(2)]

    assert documents == [expected, expected]
    assert from_snapshot(capture(), ScrapeOptions()).title == "Harbour bridge"
    assert not core.active()
    assert not steps.kept()
    assert core.counts() == {}  # so `hearth stats` has no line about Rust
    [record] = caplog.records
    assert record.getMessage().startswith("The Rust page read is off, Python reads every page")
    assert "\n" not in record.getMessage()
    assert record.exc_info is None
    assert capsys.readouterr().out == ""


def test_an_installation_that_says_python_keeps_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "config.toml").write_text('[reading]\ncore = "python"\n', encoding="utf-8")
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.setattr(core, "_open", lambda _path: pytest.fail("the library was opened"))

    assert Settings().reading.core == "python"
    assert core.use(Settings().reading.core) is None
    assert not core.active()
    assert caplog.records == []


@pytest.mark.parametrize(
    ("made", "expected"),
    [
        ({"interface": core.INTERFACE + 1, "unicode": unicodedata.unidata_version}, "interface"),
        ({"interface": core.INTERFACE, "unicode": "3.0.0"}, "Unicode 3.0.0"),
    ],
)
def test_a_library_that_does_not_fit_is_not_used(
    monkeypatch: pytest.MonkeyPatch, made: dict[str, object], expected: str
) -> None:
    monkeypatch.setitem(sys.modules, core.PACKAGE, SimpleNamespace(LIBRARY="/nowhere/core.dylib"))
    library = Library(lambda _command, _data: json.dumps(made).encode())
    monkeypatch.setattr(core, "Library", lambda _path: library)

    reason = core.use("rust")

    assert reason is not None
    assert expected in reason
    assert not core.active()


def test_rust_reads_a_served_page(switch: Callable[..., Library]) -> None:
    library = switch("rust", reply(markdown="# Rust's", meta={"lang": "en"}, links=["https://a/"]))

    document = read_plain(raw(), ScrapeOptions(mode="full"), linked=(".a{display:none}",))

    assert (document.title, document.markdown) == ("Rust's", "# Rust's")
    assert document.fetched_at == READ_AT
    assert document.links == ("https://a/",)
    # What every plain read says about itself, whoever read it.
    assert document.tier == "direct"
    assert document.meta == {"lang": "en", "html_source": "http_first"}
    [(command, head, body)] = library.asked
    assert command == "read_html"
    assert head["title"] == "Harbour bridge"
    assert head["full"] is True
    assert head["linked"] == [".a{display:none}"]
    assert head["headers"] == {"content-type": "text/html; charset=utf-8"}
    assert head["parts"] == [len(body)]
    assert body.startswith(b"<html>")
    assert core.counts() == {"read": 1}


def test_a_page_rust_leaves_is_read_in_python_and_counted_by_reason(
    switch: Callable[..., Library],
) -> None:
    expected = read_plain(raw(), ScrapeOptions())
    switch("rust", left("a control character"))

    assert read_plain(raw(), ScrapeOptions()) == expected
    read_plain(raw(), ScrapeOptions())

    assert core.counts() == {"left: a control character": 2}


def test_a_fault_is_counted_and_python_reads_the_page(
    switch: Callable[..., Library], caplog: pytest.LogCaptureFixture
) -> None:
    expected = read_plain(raw(), ScrapeOptions())
    switch("rust", fault)

    assert read_plain(raw(), ScrapeOptions()) == expected
    assert core.counts() == {core.FAULT: 1}
    assert "a fault at src/lists.rs:12" in caplog.text


@pytest.mark.parametrize("held", [b"not JSON", b'{"title": 5}', b"[]"])
def test_a_reply_that_is_no_document_is_a_fault_and_never_logged(
    switch: Callable[..., Library], caplog: pytest.LogCaptureFixture, held: bytes
) -> None:
    expected = read_plain(raw(), ScrapeOptions())
    switch("rust", lambda _command, _data: held)

    assert read_plain(raw(), ScrapeOptions()) == expected
    assert core.counts() == {core.FAULT: 1}
    assert "its reply is not a document" in caplog.text
    assert "title" not in caplog.text


def test_compare_answers_with_python_and_counts_the_fields_that_differ(
    switch: Callable[..., Library],
) -> None:
    expected = read_plain(raw(), ScrapeOptions())
    same = expected.model_dump(mode="json", exclude={"fetched_at", "tier"})
    same["meta"] = {k: v for k, v in same["meta"].items() if k != "html_source"}
    switch("compare", reply(**same))
    assert read_plain(raw(), ScrapeOptions()) == expected
    assert core.counts() == {"read": 1, "same": 1}

    core.reset_counts()
    switch("compare", reply(**same | {"title": "Another"}))
    assert read_plain(raw(), ScrapeOptions()) == expected
    assert core.counts() == {"read": 1, "not the same": 1, "different: title": 1}


def test_compare_sees_the_order_of_the_metadata() -> None:
    def document(meta: dict[str, str]) -> Document:
        return Document(url=URL, final_url=URL, status="ok", fetched_at=READ_AT, meta=meta)

    core._compare(document({"a": "1", "b": "2"}), document({"b": "2", "a": "1"}))

    assert core.counts() == {"not the same": 1, "different: meta": 1}


def test_rust_reads_a_capture_from_chromes_reply(switch: Callable[..., Library]) -> None:
    library = switch("rust", reply())
    frame = FrameSteps({"documents": []}, "https://frame.example/", {7: {"opacity": "0"}}, 0, 3)
    snapshot = capture()
    assert snapshot.steps is not None
    held = replace(snapshot.steps, seen=frozenset({4, 2}), frames=(frame,))

    document = from_snapshot(replace(snapshot, steps=held), ScrapeOptions(), 120)

    assert document.title == "Rust's"
    [(command, head, body)] = library.asked
    assert command == "read_capture"
    assert (head["seen"], head["settle_ms"], head["selections"]) == ([2, 4], 120, True)
    assert head["frames"] == [
        {
            "url": "https://frame.example/",
            "hidden": {"7": {"opacity": "0"}},
            "parent": 0,
            "owner": 3,
        }
    ]
    main = json.dumps(chrome_reply()).encode()
    inner = json.dumps({"documents": []}).encode()
    assert head["parts"] == [len(main), len(inner)]
    assert body == main + inner


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"steps": None}, "a tree without Chrome's reply"),
        ({"root": Node("html")}, "a tree changed after its capture"),
    ],
)
def test_a_tree_rust_cannot_rebuild_stays_with_python(
    switch: Callable[..., Library], changes: dict[str, object], reason: str
) -> None:
    library = switch("rust", reply())

    assert from_snapshot(capture(**changes), ScrapeOptions()).title == "Harbour bridge"

    assert library.asked == []
    assert core.counts() == {f"left: {reason}": 1}


def test_a_product_part_or_a_page_hook_stays_with_python(
    switch: Callable[..., Library], monkeypatch: pytest.MonkeyPatch
) -> None:
    library = switch("rust", reply())
    snapshot = capture()

    from_snapshot(snapshot, ScrapeOptions(), product_root=snapshot.root)
    assert library.asked == []
    assert core.counts() == {"left: a product page of the connected browser": 1}

    from_snapshot(snapshot, ScrapeOptions(), page_hooks=True)
    assert len(library.asked) == 1, "a hook that does not own the page changes nothing"

    def own(document: Document, _snapshot: PageSnapshot) -> Document:
        return document.model_copy(update={"meta": {"owned": "yes"}})

    monkeypatch.setattr(assemble, "rewrite", own)
    assert from_snapshot(snapshot, ScrapeOptions(), page_hooks=True).meta["owned"] == "yes"
    assert len(library.asked) == 1
    assert core.counts()["left: a page with a hook"] == 1


def test_the_same_page_reads_the_same_with_or_without_its_steps() -> None:
    assert from_snapshot(capture(), ScrapeOptions()) == from_snapshot(
        capture(steps=None), ScrapeOptions()
    )
    assert capture() == capture(steps=None)


def test_an_xhtml_page_is_handed_over_as_it_was_parsed() -> None:
    doctype = (
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">'
    )
    page = '<html><head><title>Ferry</title></head><body><a name="pier">Pier</a><br></body></html>'

    trees = [
        lxml.etree.tostring(_without_xhtml_rules(lxml.html.document_fromstring(start + page)))
        for start in (doctype, "<!DOCTYPE html>")
    ]

    assert trees[0] == trees[1]
    assert b"xmlns" not in trees[0]
