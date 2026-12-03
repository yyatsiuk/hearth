"""A repository homepage reads as facts, README and top-level names (made-up repository)."""

import json
from typing import Any

from hearth.engine.adapters.github_repo import homepage
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, ScrapeOptions
from hearth.output.sections import sections

URL = "https://github.com/acme/widget"
README = "Widget turns plain text into small useful widgets for every page you build."


def n(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    parts = ((Node(tag="#text", text=text, rect=Rect(0, 0, 600, 20)),) if text else ()) + children
    return Node(tag=tag, attrs=attrs, rect=Rect(200, 100, 700, 400), children=parts)


def _payload(**changes: Any) -> dict[str, Any]:
    about = {
        "description": "Small useful widgets",
        "website": "https://widget.example",
        "topics": [{"name": "widgets"}, {"name": "text"}],
        "stargazerCount": 12345,
        "watcherCount": 67,
        "forksCount": 890,
        "sections": {"releases": {"releaseCount": 4, "tagCount": 9}},
        "repo": {
            "isFork": False,
            "isArchived": False,
            "license": {"spdxId": "MIT", "name": "MIT License"},
        },
    }
    about |= changes.pop("about", {})
    files = changes.pop("files", [{"path": "README.md", "preferredFileType": "readme"}])
    return {
        "payload": {
            "codeViewRepoRoute": {
                "refInfo": {"name": "main"},
                "tree": {
                    "items": [
                        {"name": "docs", "path": "docs", "contentType": "directory"},
                        {"name": "pyproject.toml", "path": "pyproject.toml", "contentType": "file"},
                    ],
                    "totalCount": 2,
                },
                "overview": {
                    "commitCount": "321",
                    "overviewFiles": files,
                    "sidebarAboutData": about,
                },
            },
            "codeViewLayoutRoute": {
                "repo": {"defaultBranch": "main", "name": "widget", "ownerLogin": "acme"}
            },
        }
    }


def _page(payload: dict[str, Any] | None, *, readme: bool = True, banner: str = "") -> Node:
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
        n("tr", "", n("td", "", n("a", name, href=f"/acme/widget/{kind}/main/{name}")),
          n("td", "", n("a", message, href="/acme/widget/commit/1")))
        for name, kind, message in (
            ("docs", "tree", "fix a typo in the guide"),
            ("pyproject.toml", "blob", "bump the version"),
        )
    ]  # fmt: skip
    commit = n(
        "div",
        "",
        n("relative-time", "2 days ago", datetime="2026-11-17T10:00:00Z"),
        **{"data-testid": "latest-commit"},
    )
    release = n(
        "a",
        "",
        n("span", "v2.0"),
        n("span", "Latest"),
        n("relative-time", "last month", datetime="2026-10-01T09:00:00Z"),
        href="/acme/widget/releases/tag/v2.0",
    )
    article = n(
        "article",
        "",
        n("h1", "Widget"),
        n("p", README),
        n("h2", "Usage"),
        n("p", "Import the widget module and call render with any text you like."),
        **{"class": "markdown-body entry-content"},
    )
    main = n(
        "main",
        "",
        *((n("div", banner),) if banner else ()),
        commit,
        n("table", "", *rows),
        *((n("div", "", article, **{"class": "SharedMarkdownContent"}),) if readme else ()),
        n("aside", "", release),
    )
    return Node("html", children=(Node("head", children=script), n("body", "", main)))


def _read(root: Node, url: str = URL, options: ScrapeOptions | None = None) -> Document:
    snapshot = PageSnapshot(url=url, final_url=url, root=root, http_status=200, title="acme/widget")
    return from_snapshot(snapshot, options or ScrapeOptions())


def test_homepage_reads_as_facts_then_readme_then_names() -> None:
    doc = _read(_page(_payload()))
    markdown = doc.markdown
    assert markdown.startswith("# acme/widget\n\nSmall useful widgets\n\n- Homepage: ")
    for fact in (
        "- Topics: widgets, text",
        "- License: MIT (MIT License)",
        "- Stars: 12,345 · 890 forks · 67 watching",
        "- Default branch: main · 321 commits · last commit 2026-11-17",
        "- Latest release: [v2.0](https://github.com/acme/widget/releases/tag/v2.0), "
        "2026-10-01 · 4 releases · 9 tags",
    ):
        assert fact in markdown
    # The README follows the header; the names come last, without commit messages.
    assert markdown.index("- Latest release") < markdown.index(README)
    assert markdown.index(README) < markdown.index("# Files at the top level of main")
    assert markdown.endswith(
        "docs/ · pyproject.toml\n\n[Browse the files](https://github.com/acme/widget/tree/main)"
    )
    assert "fix a typo" not in markdown and "bump the version" not in markdown
    assert [s.title for s in sections(markdown)][:3] == ["acme/widget", "Widget", "Usage"]
    assert doc.meta["license"] == "MIT (MIT License)" and doc.meta["repository"] == "acme/widget"


def test_archived_fork_and_missing_release_section() -> None:
    about = {
        "sections": {"releases": False},
        "repo": {"isFork": True, "isArchived": True, "parentRepo": {"url": "/origin/widget"}},
    }
    banner = "This repository was archived by the owner on Mar 3, 2023. It is now read-only."
    markdown = _read(_page(_payload(about=about), banner=banner)).markdown
    assert "- Archived on Mar 3, 2023: read-only" in markdown
    assert "- Fork of [origin/widget](https://github.com/origin/widget)" in markdown
    assert README in markdown


def test_repository_without_readme_says_so() -> None:
    markdown = _read(_page(_payload(files=[]), readme=False)).markdown
    assert "This repository has no README." in markdown
    assert "docs/ · pyproject.toml" in markdown


def test_page_without_payload_or_readme_element_reads_as_before() -> None:
    # No page data: GitHub changed its markup, so the page is read as any other.
    before = _read(_page(None)).markdown
    assert "fix a typo in the guide" in before and README in before
    # The payload names a README the page does not show (and has no rendered copy).
    missing = _read(_page(_payload(), readme=False)).markdown
    assert "fix a typo in the guide" in missing and not missing.startswith("# acme/widget")


def test_payload_readme_is_used_when_the_page_has_no_readme_element() -> None:
    files = [{"path": "README.md", "preferredFileType": "readme", "richText": f"<p>{README}</p>"}]
    markdown = _read(_page(_payload(files=files), readme=False)).markdown
    assert markdown.startswith("# acme/widget") and README in markdown


def test_only_repository_homepages_are_read_this_way() -> None:
    assert homepage(URL) == ("acme", "widget") and homepage(URL + "/") == ("acme", "widget")
    for url in (URL + "/tree/main", URL + "/issues", URL + "?tab=License-1-ov-file"):
        assert homepage(url) is None
    # Another tab reads as any page; the top level at a ref is test_github_tree.py's.
    issues = _read(_page(_payload()), url=URL + "/issues").markdown
    assert "fix a typo in the guide" in issues
    # The whole page was asked for.
    full = _read(_page(_payload()), options=ScrapeOptions(mode="full")).markdown
    assert "fix a typo in the guide" in full


def _plain(page: Node) -> Node:
    """`page` without what GitHub's script draws: the release box and the last commit."""
    head, body = page.children
    main = body.children[0]
    kept = tuple(c for c in main.children if c.tag != "aside" and "data-testid" not in c.attrs)
    bare = Node("main", rect=main.rect, children=kept)
    return Node("html", children=(head, Node("body", rect=body.rect, children=(bare,))))


def test_a_plain_http_read_without_the_release_box_does_not_claim_none() -> None:
    markdown = _read(_plain(_page(_payload()))).markdown
    assert "- Releases: 4 releases · 9 tags" in markdown
    assert "none" not in markdown and "last commit" not in markdown
    counted = _payload(about={"sections": {"releases": {"releaseCount": 0, "tagCount": 3}}})
    assert "- Releases: none · 3 tags" in _read(_plain(_page(counted))).markdown
