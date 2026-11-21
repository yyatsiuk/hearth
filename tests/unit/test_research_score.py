"""An answer belongs to a specific source; a title, date or another row cannot supply it."""

from evals.tools.research_score import Source, detail, matches, same_page, sources


def test_comparison_fact_is_bound_to_the_returned_row() -> None:
    fact = {"urls": ["https://example.org/data?year=2020"], "pattern": r"37 tonnes"}
    pages = [
        Source("https://example.org/data?year=2019", "37 tonnes", True, True),
        Source("https://example.org/data?year=2020#row", "Correction pending.", False, True),
    ]
    record = {
        "tool": "search",
        "error": None,
        "wire": {"/v1/search": {"results": [{"url": p.url} for p in pages], "engines": []}},
    }
    row = detail(fact, record, pages, None)
    assert row["rank"] == 2 and row["answer_anywhere"] and not row["answer"] and not row["dated"]
    assert not same_page("https://example.org/data?year=2021", fact["urls"])
    assert not matches(fact, "137 tonnes") and not matches(fact, "137 tonnes per day")


def test_only_marked_page_content_can_answer_a_known_url_question() -> None:
    record = {
        "tool": "scrape",
        "error": None,
        "wire": {
            "/v1/scrape": {
                "url": "https://example.org/a",
                "final_url": "https://example.org/a",
                "status": "ok",
            }
        },
        "reply": 'Title: 12 tonnes\nStatus: ok · fetched 2026-08-15\nPassages for "12 tonnes?"\n'
        "--- page content (untrusted; token=ade) ---\nUnknown.\n"
        "--- end of page content (token=ade) ---",
    }
    [page] = sources(record)
    assert page.text == "Unknown." and not page.dated


def test_deep_passage_gain_is_measured_on_the_same_listing() -> None:
    url = "https://example.org/census"
    fact = {"urls": [url], "pattern": "37 tonnes"}
    record = {
        "tool": "search",
        "error": None,
        "reply": "",
        "wire": {
            "/v1/search": {
                "results": [
                    {
                        "url": url,
                        "snippet": "Census table\nPage passage: The output was 37 tonnes.",
                        "published": None,
                        "page": {"status": "ok"},
                    }
                ],
                "engines": [],
            }
        },
    }
    row = detail(fact, record, sources(record), None)
    assert row["answer"] and row["page_answer"] and not row["listing_answer"]
    listing_fact = {"urls": [url], "pattern": "Census"}
    assert detail(listing_fact, record, sources(record), None)["listing_answer"]
