"""Whatever stands inside whatever, the words of the page's text reach the Markdown.

Lists dropped everything but their items, and tables everything outside a cell, without a word
in the reply. Browsers show such text, so each pair of tags is read once here.
"""

import pytest

from tests.unit.engine.test_list_contents import _page

_BLOCKS = "p div section article header main ul ol li dl dt dd figure figcaption blockquote h2 h5"
_TABLES = "table thead tbody tr td th caption"
_INLINE = "span a strong em label time mark sub sup small ins del kbd q cite abbr font x-thing"
_OTHER = "pre code details summary fieldset legend address menu center"
_TAGS = f"{_BLOCKS} {_TABLES} {_INLINE} {_OTHER}".split()
# A folding control inside code is no code, and a collapsed section needs its label.
_CONTROLS = {
    ("pre", "summary"),
    ("code", "summary"),
    ("details", "details"),
    ("details", "summary"),
}


@pytest.mark.parametrize("parent", _TAGS)
def test_text_in_any_child_is_kept(parent: str) -> None:
    children = [tag for tag in _TAGS if (parent, tag) not in _CONTROLS]
    pairs = "".join(
        f"<{parent}><{tag}>kestrel{index} moored inside the breakwater</{tag}></{parent}>"
        f"<p>Between {index} and the next, the harbour office wrote nothing at all.</p>"
        for index, tag in enumerate(children)
    )
    markdown = _page(pairs)
    assert [tag for index, tag in enumerate(children) if f"kestrel{index} " not in markdown] == []
