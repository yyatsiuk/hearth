from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions


def test_prints_each_reels_visible_glyph_and_the_real_separator() -> None:
    window = Rect(0, 100, 12, 20)

    def span(css: str, *children: Node, box: Rect = window) -> Node:
        return Node("span", {"class": css}, children=children, rect=box)

    def txt(value: str) -> Node:
        return Node("#text", text=value, rect=window)

    def reel(digits: str, shown: int) -> Node:
        glyphs = tuple(
            span("odometer-value", txt(d), box=Rect(0, 100 + (i - shown) * 20, 12, 20))
            for i, d in enumerate(digits)
        )
        return span(
            "odometer-digit",
            span("odometer-digit-spacer", txt("8")),
            span("odometer-digit-inner", span("odometer-ribbon-inner", *glyphs)),
        )

    root = Node(
        "main",
        rect=window,
        children=(
            Node("h1", children=(txt("Conveyor rate"),), rect=window),
            Node(
                "p",
                children=(
                    txt("Crates per hour: "),
                    span(
                        "odometer-inside",
                        reel("357", 1),
                        span("odometer-formatting-mark", txt(".")),
                        reel("024", 2),
                    ),
                ),
                rect=window,
            ),
            Node("p", children=(txt("Acceptable rates: 1, 3, 5."),), rect=window),
        ),
    )
    snapshot = PageSnapshot("https://example.org", "https://example.org", root)
    doc = from_snapshot(snapshot, ScrapeOptions())
    assert "Crates per hour: 5.4" in doc.markdown
    assert "Acceptable rates: 1, 3, 5." in doc.markdown
