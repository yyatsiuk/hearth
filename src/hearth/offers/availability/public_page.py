"""Small projections of public travel cards. Never persist vendor scripts or opaque redirects."""

import re
from urllib.parse import urlsplit

from pydantic import TypeAdapter

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.models import Document
from hearth.offers.availability.airports import metro_state
from hearth.offers.availability.calendar import calendar_state
from hearth.offers.availability.flex_calendar import flex_state
from hearth.offers.availability.google import google_state
from hearth.offers.availability.hotel_prices import site_minder_state
from hearth.offers.availability.hotel_site import official_booking, requested_hotel
from hearth.offers.availability.rentals import rental_state
from hearth.offers.availability.room_state import CardPlace, card_places, room_state


def _bags(root: Node) -> dict[str, str]:
    by_id = {}
    for node in walk(root):
        if not re.fullmatch(r"Result item \d+", node.attrs.get("aria-label", "")):
            continue
        ids = set()
        labels = []
        for el in walk(node):
            if el.tag == "a":
                href = el.attrs.get("href", "")
                if m := re.match(
                    r"(?:https://www\.kayak\.com)?/flights/[^?#]+/details/([a-zA-Z0-9_-]+)(?:\?|$)",
                    href,
                ):
                    ids.add(m[1])
            label = el.attrs.get("aria-label", "")
            if re.fullmatch(
                r"(?:\d+ (?:carry-on|checked) bags?(?:, not)? included in price"
                r"|(?:carry-on|checked) bag fee unknown)",
                label,
            ):
                if label.endswith("fee unknown"):
                    continue
                labels.append(
                    label.replace("0 checked bags, not included in price", "checked bag extra")
                    .replace("0 carry-on bags, not included in price", "carry-on extra")
                    .replace(" included in price", " incl.")
                )
        if len(ids) == 1 and labels:
            by_id["fare_bags_" + ids.pop()] = ", ".join(dict.fromkeys(labels))
        if len(by_id) >= 100:
            break
    return by_id


def _flight_state(snapshot: PageSnapshot) -> dict[str, str]:
    if urlsplit(snapshot.final_url).path.endswith("-flexible-3days"):
        return {"travel_flex_calendar": flex_state(snapshot.root, snapshot.final_url)}
    return _bags(snapshot.root) | metro_state(snapshot.root, snapshot.final_url)


def _requested_hotel_page(doc: Document, snapshot: PageSnapshot) -> Document:
    selection = requested_hotel.get()
    if not selection or selection[0] != doc.url:
        return doc
    _, trip = selection
    url = urlsplit(snapshot.final_url)
    if url.netloc == "direct-book.com" and url.path.startswith("/properties/"):
        extra = {"travel_direct_rooms": site_minder_state(snapshot.root, trip)}
    else:
        extra = {"travel_hotel_booking": official_booking(snapshot.root, snapshot.final_url, trip)}
    return doc.model_copy(update={"meta": doc.meta | extra})


def with_public_travel(doc: Document, snapshot: PageSnapshot) -> Document:
    if not doc.ok:
        return doc
    url = urlsplit(snapshot.final_url)
    if url.scheme != "https" or url.netloc != urlsplit(snapshot.url).netloc:
        return doc
    if requested_hotel.get() is not None:
        return _requested_hotel_page(doc, snapshot)
    extra = {}
    if url.netloc == "www.alaskaair.com" and url.path == "/search/calendar":
        extra["travel_calendar"] = calendar_state(snapshot.root, snapshot.final_url)
    elif url.netloc == "www.google.com" and url.path in {
        "/travel/flights",
        "/travel/flights/search",
    }:
        extra["travel_google"] = google_state(snapshot.root, doc.markdown)
    elif url.netloc == "www.booking.com" and url.path == "/searchresults.html":
        extra["travel_places"] = (
            TypeAdapter(dict[str, CardPlace]).dump_json(card_places(snapshot.root)).decode()
        )
        if rooms := room_state(snapshot.root):
            extra["travel_rooms"] = rooms.model_dump_json()
    elif (
        url.netloc == "www.airbnb.com"
        and url.path.startswith("/s/")
        and url.path.endswith("/homes")
    ):
        extra["travel_rentals"] = rental_state(snapshot.root)
    elif url.netloc == "www.kayak.com" and url.path.startswith("/flights/"):
        extra = _flight_state(snapshot)
    elif not (
        (url.netloc == "www.kayak.com" and url.path.startswith("/cars/"))
        or (url.netloc == "www.eurostar.com" and url.path == "/search/uk-en")
    ):
        return doc
    if url.netloc == "www.kayak.com" and _only_price_alert_loading(snapshot.root):
        extra["travel_loading_widget"] = "price_alert"
    for node in walk(snapshot.root):
        if node.attrs.get("id") == "hiddenAlertContainer" and re.search(
            r"\b(?:\d{1,2}% complete|0 partners|loading)\b", text_content(node), re.I
        ):
            extra["travel_pending"] = "true"
            break
        if (
            node.rect
            and node.rect.width > 1
            and node.rect.height > 1
            and node.styles.get("visibility") != "hidden"
            and node.attrs.get("aria-hidden") != "true"
            and (
                node.attrs.get("aria-busy") == "true"
                or node.attrs.get("aria-label", "").rstrip(".…").lower() in {"loading", "spinner"}
                or (
                    node.attrs.get("role") == "progressbar"
                    and node.attrs.get("aria-valuenow") != node.attrs.get("aria-valuemax", "100")
                )
            )
        ):
            extra["travel_pending"] = "true"
            break
    return doc.model_copy(update={"meta": doc.meta | extra}) if extra else doc


def _only_price_alert_loading(root: Node) -> bool:
    nodes = tuple(walk(root))
    if not any(
        n.attrs.get("id") == "hiddenAlertContainer" and text_content(n).strip() == "Results ready."
        for n in nodes
    ):
        return False
    loading = {
        id(n)
        for n in nodes
        if n.tag == "#text" and n.text.strip().rstrip(".…").lower() == "loading"
    }
    if not loading:
        return False
    # On HND the finished flight list shared the page with an unfinished price-alert widget.
    return loading.issubset(
        id(n)
        for region in nodes
        if region.attrs.get("role") == "region"
        and re.fullmatch(r"Loading[. …]*Track prices", text_content(region).strip(), re.I)
        for n in walk(region)
    )
