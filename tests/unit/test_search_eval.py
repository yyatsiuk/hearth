from evals.tools.search_eval import first_hit


def test_a_bare_domain_is_not_a_hit_unless_the_case_accepts_the_front_page() -> None:
    urls = ["https://example.org/x", "https://github.com/", "https://github.com/pallets/flask"]
    assert first_hit(urls, ["github.com"]) == 3
    assert first_hit(urls, ["github.com"], root_ok=True) == 2
    assert first_hit(["https://github.com/?tab=repositories"], ["github.com"]) == 1
    assert first_hit(["https://serde.rs"], ["serde.rs"]) is None
