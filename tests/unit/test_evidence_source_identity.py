"""A claim belongs to the address that supplied it, and a listing, a request, an archive copy and
a landing page stay distinct (evidence.render; docs/DESIGN.md section 10)."""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.sources import Source, sources
from hearth.models import Document, SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "What is the Luna ferry height in meters?"
RESELLER = "https://reseller.test/advert"
TICKETS = "https://tickets.test/ferry"
SHIPS = "https://luna.test/ships"
SPECS = "https://luna.test/specs"
REVIEW = "https://review.test/report"
TEN = "Luna ferry height is 10 m."
ALSO_TEN = "The Luna ferry has a height of 10 m according to the specifications."
ELEVEN = "Luna ferry height is 11 m."


def _reply(reads: list[tuple[str, str]], landed: dict[str, str] | None = None) -> str:
    landed = landed or {}
    results = tuple(SearchResult(title="Luna ferry", url=url) for url, _ in reads)
    docs = tuple(
        page(url, text=text).model_copy(update={"final_url": landed.get(url, url)})
        for url, text in reads
    )
    return render(
        SearchResponse(query=QUESTION, results=results), docs, QUESTION, 8000, page_limit=len(docs)
    )


def _differ_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("Sources differ"))


def test_a_redirect_onto_the_publisher_credits_the_publisher_not_the_requested_address() -> None:
    text = _reply([(RESELLER, TEN), (REVIEW, ELEVEN)], {RESELLER: SHIPS})
    line = _differ_line(text)
    assert "publisher's own page luna.test" in line
    assert "reseller.test" not in line
    # The page's address leads its header and the requested address stays as the trail.
    assert f"\n{SHIPS}\nRedirected from {RESELLER}\n" in text


def test_two_redirects_onto_one_publisher_are_one_source() -> None:
    text = _reply(
        [(RESELLER, TEN), (TICKETS, ALSO_TEN), (REVIEW, ELEVEN)], {RESELLER: SHIPS, TICKETS: SPECS}
    )
    line = _differ_line(text)
    assert "10 m (1 source [1], publisher's own page luna.test)" in line
    assert "reseller.test" not in line and "tickets.test" not in line


def test_two_redirects_away_from_the_publisher_are_two_sources() -> None:
    text = _reply(
        [(SHIPS, TEN), (SPECS, ALSO_TEN), (REVIEW, ELEVEN)], {SHIPS: RESELLER, SPECS: TICKETS}
    )
    line = _differ_line(text)
    # Two other publishers state 10 m: neither is the one the question names.
    assert "10 m (2 sources [1], [2])" in line
    assert "publisher's own page" not in line
    assert "Redirected from " + SHIPS in text and "Redirected from " + SPECS in text


def test_two_requests_for_one_landing_page_are_one_source_at_that_page() -> None:
    text = _reply(
        [(RESELLER, TEN), (TICKETS, TEN), (REVIEW, ELEVEN)], {RESELLER: SHIPS, TICKETS: SHIPS}
    )
    line = _differ_line(text)
    assert "10 m (1 source [1], publisher's own page luna.test)" in line
    assert f"\n{SHIPS}\nRedirected from {RESELLER}\n" in text


def test_a_direct_read_and_the_same_read_after_a_redirect_agree() -> None:
    direct = _differ_line(_reply([(SHIPS, TEN), (SPECS, ALSO_TEN), (REVIEW, ELEVEN)]))
    redirected = _differ_line(
        _reply(
            [(RESELLER, TEN), (TICKETS, ALSO_TEN), (REVIEW, ELEVEN)],
            {RESELLER: SHIPS, TICKETS: SPECS},
        )
    )
    assert direct == redirected


def test_two_direct_independent_publishers_still_count_twice() -> None:
    line = _differ_line(_reply([(RESELLER, TEN), (TICKETS, ALSO_TEN), (REVIEW, ELEVEN)]))
    assert "10 m (2 sources [1], [2])" in line


def test_a_redirect_within_one_address_is_not_a_trail() -> None:
    text = _reply([(SHIPS, TEN)], {SHIPS: SHIPS + "/"})
    assert "Redirected from" not in text


def _source(doc: Document, url: str, snippet: str = "") -> Source:
    response = SearchResponse(
        query=QUESTION, results=(SearchResult(title="Luna ferry", url=url, snippet=snippet),)
    )
    return sources(response, (doc,), 2000)[0]


def test_a_source_keeps_the_listing_the_final_page_and_the_archive_copy_apart() -> None:
    capture = "https://web.archive.org/web/20261118081835/" + SHIPS
    landed = _source(
        page(RESELLER, text=TEN).model_copy(update={"final_url": SHIPS}),
        RESELLER,
        snippet="Ferry listing",
    )
    archived = _source(page(SHIPS, text=TEN).model_copy(update={"final_url": capture}), SHIPS)
    unread = _source(
        Document(
            url=RESELLER,
            final_url=RESELLER,
            status="error",
            error="timeout",
            fetched_at=page(RESELLER).fetched_at,
        ),
        RESELLER,
        snippet="Ferry listing",
    )
    assert (landed.url, landed.read_url, landed.snippet) == (RESELLER, SHIPS, "Ferry listing")
    # An archive copy is the publisher's page read at the archive's address.
    assert (archived.url, archived.read_url, archived.supplier) == (SHIPS, capture, SHIPS)
    # Nothing read: the listing is all there is, and it is the address of its own snippet.
    assert (unread.read_url, unread.supplier, unread.snippet) == ("", RESELLER, "Ferry listing")


def test_a_snippet_stays_with_the_address_that_listed_it() -> None:
    results = (
        SearchResult(title="Luna ferry", url=RESELLER, snippet="Luna ferry height is 12 m."),
        SearchResult(title="Luna ferry", url=REVIEW, snippet=ELEVEN),
    )
    unread = tuple(
        Document(
            url=r.url,
            final_url=r.url,
            status="error",
            error="timeout",
            fetched_at=page(r.url).fetched_at,
        )
        for r in results
    )
    text = render(SearchResponse(query=QUESTION, results=results), unread, QUESTION, 8000)
    assert "reseller.test" in text and "12 m" in text
