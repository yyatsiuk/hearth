import base64
from dataclasses import replace

import pytest

from hearth.engine.adapters.github import parse_readme, target
from hearth.engine.distill import distill
from hearth.engine.markdown import to_markdown
from hearth.engine.snapshot import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions


def test_readme_links_use_api_file_location_and_keep_requested_url() -> None:
    content = base64.b64encode(b"[Guide](docs/guide.md)").decode()
    doc = parse_readme(
        "https://github.com/owner/repo",
        {
            "name": "README.md",
            "content": content,
            "encoding": "base64",
            "html_url": "https://github.com/owner/repo/blob/main/README.md",
        },
        ScrapeOptions(),
    )
    assert doc.url == "https://github.com/owner/repo"
    assert "https://github.com/owner/repo/blob/main/docs/guide.md" in doc.links


def test_repository_page_is_not_replaced_by_only_its_readme() -> None:
    assert target("https://github.com/owner/repo") is None
    assert target("https://github.com/owner/repo#readme") == (
        "readme",
        "https://api.github.com/repos/owner/repo/readme",
    )


def test_quoted_code_keeps_trailing_whitespace() -> None:
    text = Node("#text", text="a  \n b \n", rect=Rect(1, 1, 100, 100))
    pre = Node("pre", children=(text,), rect=Rect(1, 1, 100, 100))
    root = Node("blockquote", children=(pre,), rect=Rect(1, 1, 100, 100))
    snapshot = PageSnapshot("https://example.com", "https://example.com", root)
    output = to_markdown(distill(snapshot).tree)
    assert "> a  \n>  b \n" in output


def test_snapshot_replays_deep_supported_dom_and_rejects_excessive_nesting() -> None:
    root = Node("#text", text="Deep content", rect=Rect(0, 0, 10, 10))
    for _ in range(100):
        root = Node("div", children=(root,))
    snapshot = PageSnapshot("https://example.com", "https://example.com", root)
    replayed = PageSnapshot.from_json(snapshot.to_json())
    assert replayed == snapshot
    assert "Deep content" in to_markdown(distill(replayed).tree)
    for _ in range(1000):
        root = Node("div", children=(root,))
    with pytest.raises(ValueError, match="nesting limit"):
        replace(snapshot, root=root)
