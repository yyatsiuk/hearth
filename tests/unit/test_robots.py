import pytest

from hearth.daemon.robots import parse_robots


@pytest.mark.parametrize(
    ("rules", "path", "allowed"),
    [
        ("Disallow: /private\nAllow: /private/public", "/private/public/a", True),
        ("Disallow: /x\nAllow: /x", "/x", True),
        ("Disallow: /%70rivate", "/private", False),
        ("Disallow: /caf%C3%A9", "/café", False),
        ("Disallow: /file-%2A", "/file-*", False),
    ],
)
def test_robots_longest_match_allow_ties_and_octets(rules: str, path: str, allowed: bool) -> None:
    policy = parse_robots("User-agent: *\n" + rules)
    assert policy.can_fetch("hearth", "https://example.com" + path) is allowed


def test_specific_agent_groups_merge_without_wildcard_rules() -> None:
    policy = parse_robots(
        "User-agent: *\nDisallow: /\nUser-agent: hearth\nDisallow: /one\n"
        "User-agent: hearth\nDisallow: /two\n"
    )
    assert policy.can_fetch("hearth", "https://example.com/other")
    assert not policy.can_fetch("hearth", "https://example.com/two")
    assert not policy.can_fetch("hearth", "https://example.com/one")


def test_empty_disallow_ends_agent_group() -> None:
    policy = parse_robots("User-agent: hearth\nDisallow:\nUser-agent: otherbot\nDisallow: /\n")
    assert policy.can_fetch("hearth", "https://example.com/")


def test_crawl_delay_uses_specific_groups_and_the_strictest_matching_delay() -> None:
    policy = parse_robots(
        "User-agent: *\nCrawl-delay: 8\n"
        "User-agent: hearth\nCrawl-delay: 0.75\nDisallow: /private\n"
        "User-agent: HEARTH\nCrawl-delay: 1.5\n"
    )
    assert policy.crawl_delay("hearth") == 1.5
    assert policy.crawl_delay("otherbot") == 8
    assert not policy.can_fetch("hearth", "https://example.com/private")


def test_delay_only_group_does_not_absorb_the_next_user_agent() -> None:
    policy = parse_robots(
        "User-agent: hearth\nCrawl-delay: 2\nUser-agent: otherbot\nDisallow: /\nCrawl-delay: 9\n"
    )
    assert policy.can_fetch("hearth", "https://example.com/")
    assert policy.crawl_delay("hearth") == 2
    assert not policy.can_fetch("otherbot", "https://example.com/")


@pytest.mark.parametrize("delay", ["bad", "-1", "NaN", "inf", "", "1e999"])
def test_invalid_crawl_delay_is_ignored_without_merging_groups(delay: str) -> None:
    policy = parse_robots(
        f"User-agent: hearth\nCrawl-delay: {delay}\n"
        "User-agent: otherbot\nDisallow: /\nCrawl-delay: 3\n"
    )
    assert policy.can_fetch("hearth", "https://example.com/")
    assert policy.crawl_delay("hearth") is None


def test_crawl_delay_shared_agents_zero_and_specific_without_delay() -> None:
    policy = parse_robots(
        "User-agent: *\nCrawl-delay: 5\n"
        "User-agent: hearth\nUser-agent: otherbot\nCrawl-delay: 0\n"
        "User-agent: special\nDisallow: /private\n"
    )
    assert policy.crawl_delay("hearth") == 0
    assert policy.crawl_delay("otherbot") == 0
    assert policy.crawl_delay("special") is None
    assert parse_robots("").crawl_delay("hearth") is None
