"""Address reference definitions without turning ordinary data labels into sections."""

from hearth.answers.passages.select import select
from hearth.engine.adapters.common import html_tree
from hearth.engine.extract.markdown import to_markdown
from hearth.output.sections import locate, sections


def _reference() -> str:
    html = """<h1>Workshop manual</h1><section><h2>Commands</h2>
    <dl><dt id="tools.bundle">tools.bundle(<em>items</em>, *, strict=False)</dt>
    <dd><p>Collect successive items in pairs. When strict is true a short pair fails.</p>
    <p>Record the partial result before closing the package.</p>
    <pre>raise PairError('incomplete pair')</pre></dd>
    <dt id="tools.Box">class tools.Box</dt><dd><p>Store collected pairs safely.</p>
    <dl><dt id="option-depth"><code>--depth</code> N</dt>
    <dd><p>Limit the number of nested boxes.</p></dd></dl></dd></dl></section>
    <h2>Glossary</h2><dl><dt>Weight (kg)</dt><dd>Gross shipping weight.</dd>
    <dt id="colour">Colour</dt><dd>Blue.</dd></dl>"""
    return to_markdown(html_tree(html, "https://example.org/manual"))


def test_function_class_and_option_have_their_own_section() -> None:
    markdown = _reference()
    for name, description, level in (
        ("bundle", "When strict is true", 3),
        ("Box", "Store collected pairs safely", 3),
        ("--depth", "number of nested boxes", 4),
    ):
        _, section = locate(markdown, name)
        assert section.level == level and description in markdown[section.start : section.end]
    _, function = locate(markdown, "bundle")
    assert "Store collected" not in markdown[function.start : function.end]
    assert all("Weight" not in s.title and "Colour" not in s.title for s in sections(markdown))


def test_named_query_keeps_the_explanation_alongside_the_example() -> None:
    page = (
        _reference()
        + "\n\n## Examples\n\n"
        + "\n\n".join(
            f"Example {i} calls tools.bundle(items, strict=False) to handle an incomplete pair."
            for i in range(40)
        )
    )
    for query in ("bundle", "tools.bundle(items, *, strict=False) PairError incomplete pair"):
        text = select(page, query, 750).text
        assert "tools.bundle(" in text and "When strict is true" in text
        assert "Record the partial result" in text
        assert "Example 0 calls" not in text


def test_short_name_beats_an_earlier_argument_and_links_survive_in_the_signature() -> None:
    page = to_markdown(
        html_tree(
            '<h2>Types</h2><dl><dt>tools.unpack(<a href="/t">Pack</a>)</dt><dd>Unwrap a value.</dd>'
            "<dt><code>tools.Pack</code></dt><dd>The declared container type.</dd>"
            "<dt><code>-d, --depth</code> N</dt><dd>Control recursion.</dd></dl>",
            "https://example.org/manual",
        )
    )
    assert "[Pack](https://example.org/t)" in page
    _, picked = locate(page, "Pack")
    assert "The declared container type" in page[picked.start : picked.end]
    assert "Unwrap a value" not in page[picked.start : picked.end]
    assert "Control recursion" in select(page, "--depth", 100).text


def test_a_linked_signature_is_found_by_its_short_name_in_a_question() -> None:
    md = to_markdown(
        html_tree(
            '<h2>Methods</h2><dl><dt><a href="/all"><code>Promise.all()</code></a></dt>'
            "<dd>Collect the resolved values in their original order.</dd>"
            "<dt>Promise.any()</dt><dd>Return the first successful result.</dd></dl>",
            "https://example.org/manual",
        )
    )
    assert "[`Promise.all()`](https://example.org/all)" in md
    _, section = locate(md, "all")
    assert "Collect the resolved values" in md[section.start : section.end]
    reply = select(md, "all resolved values order", 160).text
    assert "Collect the resolved values in their original order." in reply
    assert "first successful result" not in reply


def test_each_alias_of_a_shared_description_is_addressable() -> None:
    md = to_markdown(
        html_tree(
            "<h2>Methods</h2><dl><dt>tool.write(data)</dt><dt>tool.emit(data)</dt>"
            "<dd>Append a record to the currently open file.</dd>"
            "<dt>tool.close()</dt><dd>Release the file handle.</dd></dl>",
            "https://example.org/manual",
        )
    )
    for name in ("write", "emit"):
        _, section = locate(md, name)
        assert "Append a record" in md[section.start : section.end]
        reply = select(md, name + " behavior", 150).text
        assert "Append a record" in reply and "Release the file" not in reply
