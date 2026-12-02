"""Contents of inactive tab panels in the document's serialized component tree."""

import json

from tests.unit.engine.test_collapsed_panels import read


def element(kind: str, children: object, **props: object) -> list[object]:
    return ["$", kind, None, {**props, "children": children}]


def group(
    active: str,
    second: object,
    *,
    keys: tuple[str, str] = ("Lift", "Lower"),
    labels: tuple[str, str] = ("Lift", "Lower"),
) -> list[object]:
    return element(
        "$L4",
        [
            element(
                "$L5",
                [element("$L6", label, value=key) for label, key in zip(labels, keys, strict=True)],
            ),
            element("$L7", element("pre", active), value=keys[0]),
            element("$L7", second, value=keys[1]),
        ],
        defaultValue=keys[0],
    )


def markup(key: str, active: str) -> str:
    return f"""
        <div><div role="tablist">
        <button role="tab" aria-controls="{key}1" aria-selected="true">Lift</button>
        <button role="tab" aria-controls="{key}2" aria-selected="false">Lower</button></div>
        <section id="{key}1" role="tabpanel"><pre>{active}</pre></section>
        <section id="{key}2" role="tabpanel" hidden></section></div>"""


def reply(rows: dict[str, object]) -> str:
    data = "".join(f"{ident}:{json.dumps(body)}\n" for ident, body in rows.items())
    return f"<script>self.__next_f.push({json.dumps([1, data])})</script>"


def test_hidden_tabs_use_the_matching_loaded_example_and_leave_click_only_tabs_named() -> None:
    script = reply(
        {
            "a": group("raise bridge", "$Lc"),
            "b": group("raise sail", element("pre", "lower sail")),
            "c": element("pre", element("code", "$d:props:tokens")),
            "d": element("$L1", None, tokens=[element("span", "lower"), " bridge"]),
        }
    )
    doc = read(
        "<html><body><main><h1>Instructions</h1>"
        + markup("s", "raise sail")
        + markup("b", "raise bridge")
        + markup("f", "raise flag")
        + "</main></body></html>"
        + script
    )
    for command in ("lower bridge", "lower sail"):
        assert f"### Lower\n\n```\n{command}\n```" in doc.markdown
    assert doc.markdown.index("lower sail") < doc.markdown.index("raise bridge")
    assert [w for w in doc.diagnostics.warnings if "collapsed" in w] == [
        "incomplete: 1 collapsed section had no text in the captured page (“Lower”)."
    ]


def test_unresolved_refs_and_ambiguous_or_unrelated_page_state_stay_out() -> None:
    script = reply(
        {
            "a": group("show name", "$La"),
            "b": group("show flag", element("pre", "unrelated A")),
            "c": group("show flag", element("pre", "unrelated B")),
        }
    )
    doc = read(
        "<main><h1>Guide</h1>"
        + markup("a", "show name")
        + markup("b", "show flag")
        + "</main>"
        + script
    )
    assert "unrelated" not in doc.markdown
    assert "2 collapsed sections" in doc.diagnostics.warnings[0]


def test_duplicate_rendered_groups_and_hidden_source_children_stay_unloaded() -> None:
    script = reply(
        {
            "a": group("same value", element("p", "one group only")),
            "b": group("visible value", element("span", "hidden value", style={"display": "none"})),
        }
    )
    doc = read(
        "<main><h1>Guide</h1>"
        + markup("a", "same value")
        + markup("b", "same value")
        + markup("c", "visible value")
        + "</main>"
        + script
    )
    assert "one group only" not in doc.markdown and "hidden value" not in doc.markdown
    assert "3 collapsed sections" in doc.diagnostics.warnings[0]


def test_tab_selector_labels_bind_opaque_values_and_exclude_unrelated_groups() -> None:
    groups = {
        "a": group("raise bridge", element("pre", "lower bridge"), keys=("one", "two")),
        "b": group("set flag", element("pre", "wrong flag"), labels=("Start", "Stop")),
    }
    doc = read(
        "<main><h1>Instructions</h1>"
        + markup("x", "raise bridge")
        + markup("y", "set flag")
        + "</main>"
        + reply(groups)
    )
    assert "### Lower\n\n```\nlower bridge" in doc.markdown
    assert "wrong flag" not in doc.markdown
    assert any("1 collapsed section" in w for w in doc.diagnostics.warnings)


def test_tab_examples_in_inert_scripts_do_not_supply_a_panel() -> None:
    state = reply({"a": group("raise bridge", element("pre", "unrelated fixture command"))})
    html = "<html><body><main>" + markup("x", "raise bridge") + "</main></body></html>"
    for inert in (
        state.replace("<script>", '<script type="text/plain">'),
        f"<template>{state}</template>",
    ):
        doc = read(html + inert)
        assert "unrelated fixture command" not in doc.markdown
        assert any("1 collapsed section" in w for w in doc.diagnostics.warnings)
