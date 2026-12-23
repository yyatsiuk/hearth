"""Made-up cases for rules of the parcel `signs` that no recorded page reaches. Invented words
only.

Records the parcel's own functions alone into `tests/signs-corners.case.zst`, so no other parcel
gets a case.
usage: py.sh signs_cases.py
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from typing import Any

import pages
import record
import source_map
import zstandard

from hearth.engine.content import ContentNode
from hearth.engine.http_first import extract  # noqa: F401 - loads every module of the page read
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect

WORD = "alder "


def of(name: str) -> Any:
    return importlib.import_module(f"hearth.{name}")


def node(
    tag: str,
    *kids: Node,
    text: str = "",
    styles: dict[str, str] | None = None,
    box: tuple[int, ...] | None = (0, 0, 100, 20),
    **attrs: str,
) -> Node:
    held = {k.rstrip("_").replace("_", "-"): v for k, v in attrs.items()}
    return Node(tag, held, text, Rect(*box) if box else None, styles or {}, tuple(kids))


def t(text: str) -> Node:
    return node("#text", text=text)


def page(
    *kids: Node, title: str = "Alder", url: str = "https://site.example/a", status: int = 200
) -> PageSnapshot:
    return PageSnapshot(
        url,
        url,
        node("body", *kids),
        status,
        {},
        title,
        captured_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def previews_and_banners() -> None:
    """A preview notice in one and in two pieces; a cookie banner by its words."""
    subscription = of("engine.detect.subscription")
    consent = of("engine.detect.consent_dialog")
    notice = "You have a preview of this article while we are checking your access."
    for box in ("div", "p"):
        subscription.subscription_preview(page(node(box, t(notice))), 50)
        subscription.subscription_preview(
            page(node("article", node(box, t(notice[:20]), node("b", t(notice[20:]))))), 50
        )

    for message, label in (
        ("We use a cookie.", "Accept cookie"),
        ("Cookie privacy", "Accept"),
        ("cookie", "Accept"),
        ("cookies", "Later"),
    ):
        banner = node("div", t(message), node("button", t(label)), role="dialog")
        consent.without_consent(page(banner, t("kept")), (banner,))


def visitor_checks() -> None:
    """A check's words in pages of several lengths."""
    forms = of("engine.detect.form_checks")
    widget = of("engine.detect.verification_widget")
    for count in (0, 5, 20, 50, 60):
        words = WORD * count
        form = node("form", node("button", t("Go")), action="/challenge")
        forms.visitor_check_prompt(
            page(t(f"{words}Press to continue"), form), f"{words}Press to continue"
        )

    for count in (1, 5, 6, 7, 23, 24, 25, 40):
        held = [t("Verify you are human"), node("div", node("input", type="range"))]
        region = node(
            "div", *held, node("p", t("Verify you are human " + WORD * count)), class_="captcha"
        )
        widget.timed_check(page(region), "Verify you are human")
        for tag in ("p", "h1"):
            region = node(
                "div",
                t("Verify you are human"),
                node("span", t("9 s"), role="timer"),
                node(tag, t("© 2026 " + WORD * count)),
            )
            widget.timed_check(page(region), "Verify you are human")
    for label in ("time left 9 s", "expires in 30 seconds", "remaining" + " " * 12 + "30s"):
        region = node("div", t(label), node("input", type="checkbox"), class_="captcha")
        widget.timed_check(page(region), label)
        widget.timed_check(
            page(node("div", t("Verify you are human"), t(label))), "Verify you are human"
        )


def empty_pages() -> None:
    """A covered article, a locator without results, a page that is one file."""
    app = of("engine.document.empty_app")
    article = of("engine.document.empty_article")
    cover = node("div", node("progress"), styles={"position": "fixed"}, box=(0, 0, 1280, 900))
    for count in (0, 2, 4, 25, 30, 31):
        story = node("article", t(WORD * count), node("h1", t("Alder title")))
        article.unrendered_article(
            page(cover, node("main", story)),
            ContentNode("div", children=(ContentNode("h1", "Alder"),)),
            10,
        )

    for count in (1, 3, 10, 30):
        app.empty_app(
            page(url="https://site.example/store-locator"), "No results " + WORD * count, 20
        )
        of("engine.extract.document_link").document_link(
            f"[File {count} MB](https://site.example/f.pdf)", "https://site.example/a", count * 13
        )


def written_text() -> None:
    """Abstracts, chapters and withheld figures in the finished Markdown."""
    for count in (2, 3, 4, 8, 29, 30):
        body = (
            "## Abstract\n\n"
            + WORD * count
            + (
                "\n\n## Access the full article\n\nView all access options to continue reading "
                "this article."
            )
        )
        of("output.abstract_preview").abstract_warnings(body)
    for level in (4, 5, 6):
        marks = "#" * level
        of("output.sections").sections(
            f"{marks} Chapter 1\n\ntext\r\n{marks} Subchapter 2\n\n"
            f"\u0442\u0435\u043a\u0441\u0442\u2028{marks} Part 3\n"
        )
    withheld = of("output.withheld_content")
    for values in (1, 2, 3):
        withheld.access_warnings("## Total funding\n\n" + "Obfuscated\n\n" * values)
    withheld.access_warnings("| Revenue | **obfuscated** |\n| Valuation | obfuscation |")
    withheld.access_warnings(
        "## Sample history\n\nSome words.\n\n[Join to view sample history](https://site.example/j)"
    )
    withheld.access_warnings("## This & that\n\nOpen.\n\nTo view the full this and that, sign in →")


def main() -> None:
    source_map.recorded = lambda names, of=source_map.recorded: of(("signs",))
    recorder = record.Recorder()
    record.EACH = 1000
    recorder.install()
    recorder.page = record.Page()
    for part in (previews_and_banners, visitor_checks, empty_pages, written_text):
        part()

    folder = pages.HOME / "tests"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "signs-corners.case.zst").write_bytes(
        zstandard.ZstdCompressor(level=3).compress(recorder.page.bytes())
    )
    print(
        f"recorded {sum(recorder.kept.values())} cases of {len(recorder.kept)} functions; "
        f"lost {dict(recorder.lost)}"
    )


if __name__ == "__main__":
    main()
