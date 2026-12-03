"""A folder page reads as its names and README; the top level at a ref as a homepage.

The repository, its folders, files and README are made up.
"""

import json
from typing import Any

from hearth.engine.adapters.github_page import folder_page
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, ScrapeOptions

REPO = "https://github.com/acme/widget"
FOLDER = REPO + "/tree/main/src/widget"
README = "The widget package holds the renderer and the small helpers it needs."


def n(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    parts = ((Node(tag="#text", text=text, rect=Rect(0, 0, 600, 20)),) if text else ()) + children
    return Node(tag=tag, attrs=attrs, rect=Rect(200, 100, 700, 400), children=parts)


def _items(count: int) -> list[dict[str, str]]:
    folders = [{"name": "render", "path": "src/widget/render", "contentType": "directory"}]
    files = [
        {"name": f"part_{index:04}.py", "path": f"src/widget/part_{index:04}.py"}
        for index in range(count - 1)
    ]
    return folders + [item | {"contentType": "file"} for item in files]


def _payload(
    items: list[dict[str, str]], total: int | None = None, readme: object = None, **route: Any
) -> dict[str, Any]:
    return {
        "payload": {
            "codeViewTreeRoute": {
                "path": "src/widget",
                "refInfo": {"name": "main", "refType": "branch", "currentOid": "0123456789abcdef"},
                "tree": {
                    "items": items,
                    "totalCount": len(items) if total is None else total,
                    "readme": readme,
                },
            }
            | route,
            "codeViewLayoutRoute": {
                "repo": {"defaultBranch": "main", "name": "widget", "ownerLogin": "acme"}
            },
        }
    }


def _page(payload: dict[str, Any] | None, *, readme: bool = False) -> Node:
    script = (
        (
            Node(
                "script",
                {"type": "application/json", "data-target": "react-app.embeddedData"},
                children=(Node("#text", text=json.dumps(payload)),),
            ),
        )
        if payload is not None
        else ()
    )
    rows = [
        n("tr", "", n("td", "", n("a", name, href=f"/acme/widget/{kind}/main/src/widget/{name}")),
          n("td", "", n("a", message, href="/acme/widget/commit/1")))
        for name, kind, message in (
            ("render", "tree", "split the renderer out"),
            ("part_0000.py", "blob", "add the first part"),
        )
    ]  # fmt: skip
    article = n(
        "article",
        "",
        n("h1", "widget"),
        n("p", README),
        **{"class": "markdown-body entry-content"},
    )
    main = n(
        "main",
        "",
        n("h2", "Latest commit"),
        n("table", "", *rows),
        *((article,) if readme else ()),
    )
    return Node("html", children=(Node("head", children=script), n("body", "", main)))


def _read(root: Node, url: str = FOLDER, options: ScrapeOptions | None = None) -> Document:
    snapshot = PageSnapshot(url=url, final_url=url, root=root, http_status=200, title="widget")
    return from_snapshot(snapshot, options or ScrapeOptions())


def test_folder_reads_as_header_names_then_readme() -> None:
    readme = {"displayName": "README.md", "richText": None}
    doc = _read(_page(_payload(_items(3), readme=readme), readme=True))
    markdown = doc.markdown
    assert markdown.startswith(
        "# acme/widget/src/widget\n\n"
        "- Folder `src/widget` in [acme/widget](https://github.com/acme/widget)\n"
        "- Branch main, commit 0123456"
    )
    # Folders are marked and the page's order is kept; no commit messages.
    assert "# Files in src/widget\n\nrender/ · part_0000.py · part_0001.py\n\n" in markdown
    assert "https://github.com/acme/widget/blob/main/src/widget/<name>" in markdown
    assert "split the renderer out" not in markdown and "Latest commit" not in markdown
    assert markdown.index("# Files in") < markdown.index(README)
    assert doc.meta["folder"] == "src/widget" and doc.meta["ref"] == "main"


def test_a_large_folder_lists_the_cap_and_says_what_was_left_out() -> None:
    # The page lists 1,000 of 8,582 entries (DefinitelyTyped's types folder, 2026-11-19).
    markdown = _read(_page(_payload(_items(1000), total=8582))).markdown
    names = markdown.split("# Files in src/widget\n\n")[1].split("\n\n")[0]
    assert len(names.split(" · ")) == 201
    assert names.endswith("part_0198.py · and 8,382 more")
    assert (
        "The page lists 1,000 of this folder's 8,582 entries; the other 7,582 are not on it."
        in markdown
    )
    assert "This folder has no README." in markdown


def test_readme_from_page_data_or_read_as_before() -> None:
    rich = {"displayName": "README.md", "richText": f"<p>{README}</p>"}
    assert README in _read(_page(_payload(_items(2), readme=rich))).markdown
    # A README the page data names but the page does not show, without a copy.
    named = {"displayName": "README.md", "richText": None}
    before = _read(_page(_payload(_items(2), readme=named))).markdown
    assert "split the renderer out" in before and not before.startswith("# acme/widget")
    # No page data, or a whole-page read: as before.
    assert "split the renderer out" in _read(_page(None)).markdown
    full = _read(_page(_payload(_items(2))), options=ScrapeOptions(mode="full")).markdown
    assert "split the renderer out" in full


def test_top_level_at_a_ref_reads_as_the_homepage_at_that_ref() -> None:
    overview = {
        "commitCount": "5,173",
        "overviewFiles": [{"path": "README.md", "preferredFileType": "readme"}],
        "sidebarAboutData": {"description": "Small useful widgets"},
    }
    route = {"path": "/", "refInfo": {"name": "v2.0", "refType": "tag"}, "overview": overview}
    items = [{"name": "src", "path": "src", "contentType": "directory"}]
    markdown = _read(_page(_payload(items, **route), readme=True), url=REPO + "/tree/v2.0").markdown
    assert markdown.startswith("# acme/widget\n\nSmall useful widgets\n\n")
    # The commit count is the tag's, not the default branch's.
    assert "- Default branch: main\n- Showing tag v2.0: 5,173 commits" in markdown
    assert "# Files at the top level of v2.0\n\nsrc/" in markdown
    assert "[Browse the files](https://github.com/acme/widget/tree/v2.0)" in markdown
    assert README in markdown and "split the renderer out" not in markdown


def test_folder_page_urls() -> None:
    assert folder_page(FOLDER) == ("acme", "widget")
    assert folder_page(REPO + "/tree/feature/x/docs") == ("acme", "widget")
    for url in (REPO, REPO + "/tree", REPO + "/blob/main/a.py", FOLDER + "?plain=1"):
        assert folder_page(url) is None
