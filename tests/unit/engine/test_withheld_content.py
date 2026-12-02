"""Report what public fields and sections actually disclose about access."""

import pytest

from tests.unit.engine.test_collapsed_panels import read


def notices(html: str) -> list[str]:
    doc = read(f"<main><h1>Assay handbook</h1><p>Public instructions.</p>{html}</main>")
    return [w for w in doc.diagnostics.warnings if "withheld" in w]


def test_distinct_labelled_fields_with_explicit_placeholders() -> None:
    markers = "<p>Total mass</p><p>obfuscation</p><p>Sample count</p><p>obfuscation</p>"
    assert len(notices(markers)) == 1
    assert not notices(markers.replace("Sample count", "Total mass"))
    assert not notices(f"<pre>{markers}</pre>")
    assert not notices("<p>Obfuscation hides data. Obfuscated values are common.</p>")
    table = (
        "<table><tr><th>Field</th><th>Value</th></tr>"
        "<tr><td>Price</td><td>obfuscated</td></tr>"
        "<tr><td>Revenue</td><td>obfuscated</td></tr></table>"
    )
    assert len(notices(table)) == 1


def test_repeated_placeholder_values_in_one_labelled_section() -> None:
    rows = "<p>First survey</p><p>obfuscation</p><p>Second survey</p><p>obfuscation</p>"
    assert len(notices("<h2>Sample count</h2>" + rows)) == 1
    assert not notices("<h2>Vocabulary</h2>" + rows)
    assert not notices("<h2>Sample count</h2><p>obfuscated</p><h2>Glossary</h2><p>obfuscated</p>")


@pytest.mark.parametrize(
    "body",
    [
        '<h2>Sample history</h2><p><a href="/join">Join to view sample history</a></p>',
        '<h2>Observation history</h2><p>First observation.</p><p><a href="/access">'
        "To view the complete observation history, request access »</a></p>",
    ],
)
def test_access_prompt_replaces_section_or_explicitly_limits_its_preview(body: str) -> None:
    assert len(notices(body + "<h2>References</h2><p>Printed in full.</p>")) == 1


@pytest.mark.parametrize(
    "body",
    [
        '<h2>Sample history</h2><p>First observation.</p><a href="/join">Join to view profile</a>',
        '<h2>Sample history</h2><a href="/login">Sign in</a>',
        '<h2>Resources</h2><a href="/account">Sign in to view your account</a>',
        '<h2>References</h2><a href="https://other.example/data">'
        "To view the complete source dataset, request access</a>",
        '<h2>Discussion</h2><a href="/join">Sign up to join this conversation</a>',
        "<h2>Template</h2><pre>Join to view profile</pre>",
    ],
)
def test_ordinary_links_and_examples_do_not_claim_withheld_content(body: str) -> None:
    assert not notices(body)
