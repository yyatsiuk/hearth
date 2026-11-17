"""Route 1: a paper is identified by an identifier in its URL, never by matching text."""

import json

import pytest

from hearth.engine.recovery.works import Work, identify, open_locations


@pytest.mark.parametrize(
    ("url", "doi"),
    [
        ("https://dl.acm.org/doi/10.1145/1294261.1294281", "10.1145/1294261.1294281"),
        ("https://dl.acm.org/doi/abs/10.1145/3335772.3335934", "10.1145/3335772.3335934"),
        ("https://dl.acm.org/doi/pdf/10.1145/2491245", "10.1145/2491245"),
        ("https://dl.acm.org/doi/fullHtml/10.1145/3313831.3376727", "10.1145/3313831.3376727"),
        ("https://oadoi.org/10.1145/1327452.1327492", "10.1145/1327452.1327492"),
        ("https://doi.org/10.1177/0956797620967261", "10.1177/0956797620967261"),
        ("https://dx.doi.org/10.1002%2Fasi.24750", "10.1002/asi.24750"),
        (
            "https://journals.sagepub.com/doi/full/10.1177/0956797620967261",
            "10.1177/0956797620967261",
        ),
        ("https://onlinelibrary.wiley.com/doi/epdf/10.1002/asi.24750", "10.1002/asi.24750"),
        (
            "https://www.tandfonline.com/doi/abs/10.1080/01621459.2017.1285773",
            "10.1080/01621459.2017.1285773",
        ),
        (
            "https://link.springer.com/article/10.1007/s10994-021-05946-3",
            "10.1007/s10994-021-05946-3",
        ),
        (
            "https://link.springer.com/content/pdf/10.1007/978-3-030-58452-8_13.pdf",
            "10.1007/978-3-030-58452-8_13",
        ),
        # Case and a query string do not change the work.
        ("https://dl.acm.org/doi/10.1145/ABC.123?casa_token=x#sec", "10.1145/abc.123"),
    ],
)
def test_a_doi_in_a_publisher_url_identifies_the_work(url: str, doi: str) -> None:
    assert identify(url) == Work("doi", doi)


@pytest.mark.parametrize(
    "url",
    [
        # A proceedings volume is an index of papers, not the paper a reader wanted.
        "https://dl.acm.org/doi/proceedings/10.1145/1102351",
        "https://dl.acm.org/action/showPublications",
        # No identifier in the URL: identity would rest on a title, which this route refuses.
        "https://www.researchgate.net/publication/123_Some_Title",
        "https://www.semanticscholar.org/paper/Some-Title/0123456789abcdef0123456789abcdef01234567",
        "https://openreview.net/forum?id=nZeVKeeFYf9",
        # Not a publisher this route knows.
        "https://example.com/doi/10.1145/1294261.1294281",
        "https://doi.org/not-a-doi",
    ],
)
def test_urls_without_a_trustworthy_identifier_are_not_identified(url: str) -> None:
    assert identify(url) is None


def _work(doi: str, *locations: dict[str, object], kind: str = "article") -> bytes:
    return json.dumps(
        {
            "id": "https://openalex.org/W1",
            "doi": f"https://doi.org/{doi}",
            "title": "Dynamo",
            "type": kind,
            "locations": list(locations),
        }
    ).encode()


def _location(
    landing: str, pdf: str | None = None, *, oa: bool = True, **extra: object
) -> dict[str, object]:
    return {"is_oa": oa, "landing_page_url": landing, "pdf_url": pdf, **extra}


DOI = Work("doi", "10.1145/1294261.1294281")


def test_open_locations_prefer_arxiv_then_repositories_and_skip_the_publisher() -> None:
    body = _work(
        DOI.value,
        _location("https://doi.org/10.1145/1294261.1294281", "https://dl.acm.org/doi/pdf/x"),
        _location(
            "https://repo.example.edu/item/7",
            "https://repo.example.edu/item/7.pdf",
            version="acceptedVersion",
            source={"display_name": "Repo", "type": "repository"},
        ),
        _location("https://citeseerx.example.org/x", oa=False),
        _location(
            "https://arxiv.org/pdf/2101.00001v2",
            "https://arxiv.org/pdf/2101.00001v2",
            version="submittedVersion",
            source={"display_name": "arXiv", "type": "repository"},
        ),
    )
    found = open_locations(body, DOI, blocked_host="dl.acm.org")
    assert [location.url for location in found] == [
        "https://arxiv.org/abs/2101.00001v2",
        "https://repo.example.edu/item/7.pdf",
    ]
    assert found[0].version == "submittedVersion"


def test_a_payload_for_another_work_yields_nothing() -> None:
    body = _work(
        "10.1145/999", _location("https://repo.example.edu/a", "https://repo.example.edu/a.pdf")
    )
    assert open_locations(body, DOI, blocked_host="dl.acm.org") == ()


def test_a_proceedings_record_yields_nothing() -> None:
    body = _work(
        DOI.value,
        _location("https://repo.example.edu/a", "https://repo.example.edu/a.pdf"),
        kind="paratext",
    )
    assert open_locations(body, DOI, blocked_host="dl.acm.org") == ()


def test_locations_on_any_known_walled_publisher_are_skipped() -> None:
    body = _work(
        DOI.value,
        _location("https://journals.sagepub.com/doi/10.1145/1294261.1294281"),
        _location(
            "https://www.sciencedirect.com/science/article/pii/S1",
            "https://www.sciencedirect.com/x.pdf",
        ),
    )
    assert open_locations(body, DOI, blocked_host="oadoi.org") == ()


def test_an_invalid_payload_is_an_error() -> None:
    with pytest.raises(ValueError):
        open_locations(b"<html>not json</html>", DOI, blocked_host="dl.acm.org")


def test_the_lookup_url_names_the_doi_and_is_a_free_single_entity_call() -> None:
    url = DOI.openalex_url
    assert url.startswith("https://api.openalex.org/works/doi:10.1145/1294261.1294281?")
    # A single-entity lookup costs nothing; a search would spend the keyless daily budget.
    assert "search" not in url and "filter" not in url
