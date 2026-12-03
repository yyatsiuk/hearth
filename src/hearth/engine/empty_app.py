"""A search or map app read before anything was searched says so in its first line.

Store locators and map apps show results only after a search is entered. Read as they
load, they show a "no results" line or only their controls, and that read as an answer:
walgreens.com's 24-hour locator for Denver said "No locations within 50 miles of "denver,
co" match your search." and cvs.com's said "No result found", and a tester nearly
reported that Denver has no 24-hour pharmacy; quickmap.dot.ca.gov read as its menu and
legend (2026-11-26). The read stays successful; its first line says what the page is.
"""

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit

from hearth.engine.snapshot.model import Node, PageSnapshot, walk

WARNING = "empty_search_app"
_NO_RESULTS = re.compile(
    r"\b(?:no (?:results?|locations?|stores?|matches|listings?|offices?|clinics?|pharmacies|"
    r"branches|places|providers|doctors|dealers)\b|0 results\b|nothing (?:matched|found)\b|"
    r"(?:did not|didn't|does not) match any\b)[^\n]{0,120}",
    re.I,
)
_LOCATOR = re.compile(
    r"(?:store|location|branch|office|clinic|pharmacy|dealer|provider)s?[-_]?"
    r"(?:locator|finder|search)|locator|/find-an?-",
    re.I,
)
# A search the address already carries was entered; its "no results" can be the answer.
_TYPED = frozenset({"q", "query", "search", "keyword", "keywords", "term", "s", "text"})
# A field for a place, not a site-wide search box ("Search by keyword or item number").
_PLACE_FIELD = re.compile(r"location|address|zip|postal|city|\bnear\b", re.I)
# A control that asks for a choice before anything is shown ("Select a date").
_CHOOSE = re.compile(
    r"\b(?:select|choose|pick)\s+(?:a|an|your)?\s*(?:date|day|time|showtime|theat(?:er|re)|"
    r"location|store|seats?|tickets?|performance)\b",
    re.I,
)
_STATED_VALUE = re.compile(r"[$€£]\s?\d|\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b", re.I)
_MAP_SHARE = 0.25
_MAX_WORDS = 200
_MAX_MAP_WORDS = 150


@dataclass(frozen=True, slots=True)
class EmptyApp:
    line: str


def _typed_search(url: str) -> bool:
    return any(k.lower() in _TYPED and v.strip() for k, v in parse_qsl(urlsplit(url).query))


def _shown(node: Node) -> bool:
    return node.rect is not None and node.rect.width > 0 and node.rect.height > 0


def _place_field(nodes: list[Node]) -> bool:
    return any(
        n.tag == "input"
        and _shown(n)
        and n.attrs.get("type", "text").lower() in {"text", "search", ""}
        and _PLACE_FIELD.search(
            " ".join(n.attrs.get(k, "") for k in ("placeholder", "aria-label", "name", "type"))
        )
        for n in nodes
    )


def _map_widget(nodes: list[Node], snapshot: PageSnapshot) -> bool:
    width, height = snapshot.viewport
    return any(
        n.tag in {"canvas", "iframe"}
        and n.rect is not None
        and n.rect.width * n.rect.height >= _MAP_SHARE * width * height
        for n in nodes
    )


def _quoted(line: str) -> str:
    text = " ".join(line.replace("**", "").replace("\\", "").split())
    return text[:117] + "..." if len(text) > 120 else text


def empty_app(snapshot: PageSnapshot, markdown: str, words: int) -> EmptyApp | None:
    """What a little-text locator or map app is, or None for any other page."""
    url = snapshot.final_url
    if words >= _MAX_WORDS or _typed_search(url):
        return None
    nodes = list(walk(snapshot.root))
    found = _NO_RESULTS.search(markdown)
    if found and (_LOCATOR.search(urlsplit(url).path) or _place_field(nodes)):
        return EmptyApp(
            "This page is a search app: it shows results only after a search is entered, and "
            f'hearth entered nothing, so its "{_quoted(found[0])}" line is not an answer. '
            "Next: read a store or location page of this site, or another source."
        )
    if (choice := _CHOOSE.search(markdown)) and not _STATED_VALUE.search(markdown):
        # visit.exploratorium.edu's ticketing page: "Select tickets", "Select a date" and
        # no price or time (2026-11-26). On 984 stored snapshots this fired on no other page.
        return EmptyApp(
            "This page is a booking app: it shows dates, times or prices only after a choice "
            f'is made ("{_quoted(choice[0])}"), and hearth made none, so its text is the '
            "app's controls, not an answer. Next: read the site's prices or visit page, or "
            "another source."
        )
    if words < _MAX_MAP_WORDS and _map_widget(nodes, snapshot) and _place_field(nodes):
        return EmptyApp(
            "This page is a map app: it shows results only after a location is entered, and "
            "hearth entered nothing, so its text is the app's controls, not an answer. "
            "Next: read a location page of this site, or another source."
        )
    return None
