from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions
from tests.support.shop_page import reading

LOCATOR = "https://pharmacy.example/storelocator/24-hour-pharmacy/denver-co"
LINE = (
    "This page is a search app: it shows results only after a search is entered, and hearth "
    'entered nothing, so its "No locations within 50 miles of "denver, co" match your search." '
    "line is not an answer. Next: read a store or location page of this site, or another source."
)


def locator(message: str, url: str = LOCATOR, extra: str = "") -> str:
    return (
        "<html><head><title>24 Hour Pharmacy Near Denver, CO</title></head><body><main>"
        f"<h1>Stores near <b>DENVER, CO</b></h1><p>{message}</p><h2>Tips</h2><ul>"
        "<li>Check for spelling mistakes or typos</li><li>Clear any search filters</li></ul>"
        f"{extra}</main></body></html>"
    )


def test_a_locator_that_shows_no_results_says_it_is_an_app_first() -> None:
    message = 'No locations within 50 miles of <b>"denver, co"</b> match your search.'
    doc = reading(locator(message), url=LOCATOR)
    assert doc.ok and doc.markdown.startswith(LINE + "\n\n# Stores near")
    assert "empty_search_app" in doc.diagnostics.warnings


def test_a_long_page_a_typed_search_and_an_ordinary_page_are_not_apps() -> None:
    message = "No result found"
    many = "".join(f"<p>Store {n} at {n} Main Street is open every day.</p>" for n in range(60))
    assert "search app" not in reading(locator(message, extra=many), url=LOCATOR).markdown
    typed = "https://shop.example/search?q=lamp+shade"
    assert "search app" not in reading(locator(message), url=typed).markdown
    article = "https://news.example/2026/11/no-results-yet-in-the-recount"
    assert "search app" not in reading(locator(message), url=article).markdown


def test_a_map_app_with_a_location_field_says_nothing_was_searched() -> None:
    screen = Rect(0, 0, 2560, 1800)

    def box(tag: str, *children: Node, rect: Rect = screen, **attrs: str) -> Node:
        return Node(tag, attrs=attrs, children=children, rect=rect)

    field = box("input", rect=Rect(150, 300, 1000, 80), type="search", placeholder="Enter location")
    root = box(
        "body",
        box("h1", Node("#text", text="QuickMap interactive map", rect=screen)),
        box("form", field, role="search"),
        box("canvas", rect=Rect(0, 272, 2560, 1355)),
        box("p", Node("#text", text="Road information: 1-800-555-7623", rect=screen)),
    )
    url = "https://quickmap.example/"
    snapshot = PageSnapshot(
        url, url, root, http_status=200, title="QuickMap", viewport=(2560, 1800)
    )
    doc = from_snapshot(snapshot, ScrapeOptions())
    assert doc.markdown.startswith("This page is a map app: it shows results only after a ")
    assert "Next: read a location page of this site, or another source." in doc.markdown


def test_a_booking_app_that_shows_nothing_before_a_choice_says_so() -> None:
    # visit.exploratorium.edu, 2026-11-26: "Select tickets", "Select a date", "You have no
    # items in your cart" and no price read as a successful page with nothing to give.
    booking = (
        "<html><head><title>Daytime Admission</title></head><body><main><h1>Daytime "
        "Admission</h1><p>Tickets are valid only for the date you select.</p>"
        "<h2>Select tickets</h2><h2>Select a date</h2><p>Which day would you like to "
        "visit?</p><h2>Your cart</h2><p>You have no items in your cart.</p></main></body></html>"
    )
    url = "https://visit.museum.example/events/1c07"
    doc = reading(booking, url=url)
    assert doc.markdown.startswith("This page is a booking app: it shows dates, times or ")
    # A listing that states its times or prices is a page, not an empty app.
    times = booking.replace("Your cart", "Today at 10:00 am and 2:00 pm, $25")
    assert "booking app" not in reading(times, url=url).markdown
