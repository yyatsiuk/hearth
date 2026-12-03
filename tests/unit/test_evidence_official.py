from hearth.answers.evidence.official import with_companion
from hearth.models import SearchOptions, SearchResponse, SearchResult


def test_company_landing_and_filing_agree_despite_a_different_company_at_rank_one() -> None:
    wrong = "https://www.sec.gov/Archives/edgar/data/2/000000000226000001/report.htm"
    right = "https://www.sec.gov/Archives/edgar/data/1/000000000126000003/report.htm"
    browse = "https://www.sec.gov/edgar/browse/?CIK=1"
    response = SearchResponse(
        query="annual filing report",
        results=tuple(SearchResult(url=url, title=url) for url in (wrong, browse, right)),
    )
    site = SearchOptions(site="sec.gov")
    unmatched = response.model_copy(update={"query": "annual report"})
    for primary in (True, False):
        assert with_companion(unmatched, site, primary=primary) == unmatched
    sources = with_companion(response, site)
    assert sources.results[0] == response.results[0]
    assert sources.results[1].url == right.replace("report.htm", "0000000001-26-000003-index.htm")
    assert with_companion(sources, site) == sources
    search = with_companion(response, site, primary=True)
    assert search.results[1].url == sources.results[1].url
    assert search.results[1].title.startswith("[Primary source] SEC filing index")
    flat = SearchResult(
        url="https://www.sec.gov/Archives/edgar/data/1/0000000001-26-000003-index.html",
        title="Filing detail",
    )
    indexed = response.model_copy(update={"results": (*response.results, flat)})
    assert with_companion(indexed, site) == indexed
    ambiguous = response.model_copy(update={"results": (response.results[0], response.results[2])})
    assert with_companion(ambiguous, site) == ambiguous
    assert with_companion(response, SearchOptions(site="example.org")) == response
    assert with_companion(response, SearchOptions(time_range="month")) == response


def test_vehicle_overview_kept_alongside_distinct_recall_endpoint() -> None:
    url = "https://www.nhtsa.gov/vehicle/2018/FORD/ESCAPE"
    response = SearchResponse(
        query="what does the recall agency report?",
        results=(SearchResult(url=url, title="Vehicle"),),
    )
    pair = with_companion(response, SearchOptions(site="nhtsa.gov"))
    assert pair.results[0].url == url and pair.results[1].url.endswith(
        "make=FORD&model=ESCAPE&modelYear=2018"
    )
    assert with_companion(response, SearchOptions(site="www.nhtsa.gov")) == response
    search = with_companion(response, SearchOptions(), primary=True)
    assert search.results[1].url == pair.results[1].url
    assert search.results[1].title.startswith("[Primary source] NHTSA recall campaigns")
