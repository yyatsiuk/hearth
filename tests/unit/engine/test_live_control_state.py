"""A control's live state wins over the attribute that set its default.

A script can clear a box the markup checked, pick another option or empty a field. Chrome's
snapshot says what the page holds now; the attribute is only what it held when it loaded.
"""

from dataclasses import dataclass, field
from typing import Any

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, decode_snapshot, walk
from hearth.models import ScrapeOptions

URL = "https://example.com/tasks"
INTRO = (
    "The review board keeps this checklist for every season. Each line below records one step "
    "and whether it is done, so that anyone joining late can see where the work stands."
)


@dataclass
class El:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["El | str"] = field(default_factory=list)


def _raw(
    body: list[El | str],
    *,
    checked: tuple[str, ...] | None = (),
    selected: tuple[str, ...] | None = (),
    values: dict[str, str] | None = None,
    title: str = "",
) -> dict[str, Any]:
    """A DOMSnapshot reply. `checked`, `selected` and `values` name live state by element id;
    None leaves that column out, as a snapshot with no live state would."""
    strings: dict[str, int] = {"": 0}

    def intern(text: str) -> int:
        return strings.setdefault(text, len(strings))

    names: list[int] = []
    types: list[int] = []
    texts: list[int] = []
    parents: list[int] = []
    attributes: list[list[int]] = []
    ids: list[str] = []

    def add(item: El | str, parent: int) -> None:
        index = len(names)
        parents.append(parent)
        if isinstance(item, str):
            names.append(intern("#text"))
            types.append(3)
            texts.append(intern(item))
            attributes.append([])
            ids.append("")
            return
        names.append(intern(item.tag.upper()))
        types.append(1)
        texts.append(0)
        attributes.append([intern(x) for pair in item.attrs.items() for x in pair])
        ids.append(item.attrs.get("id", ""))
        for child in item.children:
            add(child, index)

    names.append(intern("#document"))
    types.append(9)
    texts.append(0)
    parents.append(-1)
    attributes.append([])
    ids.append("")
    add(El("html", children=[El("body", children=body)]), 0)
    nodes: dict[str, Any] = {
        "parentIndex": parents,
        "nodeType": types,
        "nodeName": names,
        "nodeValue": texts,
        "attributes": attributes,
    }
    if checked is not None:
        nodes["inputChecked"] = {"index": [i for i, name in enumerate(ids) if name in checked]}
    if selected is not None:
        nodes["optionSelected"] = {"index": [i for i, name in enumerate(ids) if name in selected]}
    if values is not None:
        found = [(i, values[name]) for i, name in enumerate(ids) if name in values]
        nodes["inputValue"] = {
            "index": [i for i, _ in found],
            "value": [intern(value) if value else -1 for _, value in found],
        }
    count = len(names)
    return {
        "strings": list(strings),
        "documents": [
            {
                "documentURL": 0,
                "title": intern(title),
                "nodes": nodes,
                "layout": {
                    "nodeIndex": list(range(1, count)),
                    "styles": [[] for _ in range(1, count)],
                    "bounds": [[0, 0, 600, 20] for _ in range(1, count)],
                },
            }
        ],
    }


def _by_id(snapshot: PageSnapshot, name: str) -> Node:
    return next(n for n in walk(snapshot.root) if n.attrs.get("id") == name)


def _box(name: str, *, default: bool, kind: str = "checkbox") -> El:
    return El("input", {"type": kind, "id": name, **({"checked": ""} if default else {})})


def _tasks() -> list[El | str]:
    return [
        El("h1", children=["Season checklist"]),
        El("p", children=[INTRO]),
        El(
            "ul",
            children=[
                El("li", children=[_box("first", default=True), "Review pending"]),
                El("li", children=[_box("second", default=False), "Final scores posted"]),
            ],
        ),
    ]


def _markdown(raw: dict[str, Any], *, read_controls: bool = False) -> str:
    snapshot = decode_snapshot(raw, url=URL, http_status=200, read_controls=read_controls)
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def test_a_checkbox_the_script_cleared_reads_unchecked_and_one_it_set_reads_checked() -> None:
    raw = _raw(_tasks(), checked=("second",))
    for read_controls in (False, True):
        markdown = _markdown(raw, read_controls=read_controls)
        assert "- [ ] Review pending" in markdown
        assert "- [x] Final scores posted" in markdown


def test_a_box_nobody_changed_keeps_its_state() -> None:
    markdown = _markdown(_raw(_tasks(), checked=("first",)))
    assert "- [x] Review pending" in markdown
    assert "- [ ] Final scores posted" in markdown


def test_live_state_decides_for_every_checkable_input_whatever_its_type_is_spelt_like() -> None:
    body: list[El | str] = [
        _box("a", default=True, kind="CheckBox"),
        _box("b", default=False, kind="Radio"),
        _box("c", default=True, kind="radio"),
        El("input", {"id": "d", "type": "text", "checked": ""}),
    ]
    snapshot = decode_snapshot(_raw(body, checked=("b",)), url=URL)
    assert "checked" not in _by_id(snapshot, "a").attrs
    assert "checked" in _by_id(snapshot, "b").attrs
    assert "checked" not in _by_id(snapshot, "c").attrs
    # A field that cannot be checked has no checked state to correct.
    assert "checked" in _by_id(snapshot, "d").attrs


def test_a_snapshot_without_live_state_keeps_the_markup_default() -> None:
    markdown = _markdown(_raw(_tasks(), checked=None))
    assert "- [x] Review pending" in markdown
    assert "- [ ] Final scores posted" in markdown


def _chooser() -> list[El | str]:
    return [
        El(
            "select",
            {"id": "season"},
            [
                El("option", {"id": "winter", "selected": ""}, ["Winter"]),
                El("option", {"id": "spring"}, ["Spring"]),
            ],
        )
    ]


def test_the_option_the_page_holds_is_selected_with_or_without_reading_controls() -> None:
    raw = _raw(_chooser(), selected=("spring",))
    for read_controls in (False, True):
        snapshot = decode_snapshot(raw, url=URL, read_controls=read_controls)
        assert "selected" not in _by_id(snapshot, "winter").attrs
        assert "selected" in _by_id(snapshot, "spring").attrs


def test_options_keep_the_markup_default_when_the_snapshot_has_no_live_state() -> None:
    snapshot = decode_snapshot(_raw(_chooser(), selected=None), url=URL)
    assert "selected" in _by_id(snapshot, "winter").attrs
    assert "selected" not in _by_id(snapshot, "spring").attrs


def _search_page(live: str | None) -> str:
    form = El(
        "form",
        {"role": "search", "id": "find"},
        [
            El("label", children=["Find recipes"]),
            El("input", {"id": "q", "type": "text", "value": "default words"}),
        ],
    )
    body: list[El | str] = [El("h1", children=["Season checklist"]), El("p", children=[INTRO])]
    values = None if live is None else {"q": live}
    raw = _raw([form, *body], values=values, title="Season checklist")
    return _markdown(raw, read_controls=True)


def test_a_search_form_the_script_emptied_is_still_an_empty_search() -> None:
    assert "Find recipes" not in _search_page("")
    assert "Find recipes" in _search_page("new words")
    # With no live reading, the default value in the markup is all there is.
    assert "Find recipes" in _search_page(None)
