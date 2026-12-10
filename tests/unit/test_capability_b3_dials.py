from evals.capability import qualify_extreme
from evals.capability.network import Rules, plain_interval


def test_the_long_page_dial_is_the_value_fixed_at_the_pilot() -> None:
    # The 2026-12-10 pilot rendered 163 of the frame's articles: none reached 500,000 visible
    # characters (longest 363,129) and 33 reached 200,000. PROTOCOL-3 records the change.
    assert qualify_extreme.LONG_PAGE_MIN_CHARS == 200_000


def test_github_searches_stay_under_the_unauthenticated_minute_limit() -> None:
    # GitHub allows 10 unauthenticated searches a minute (403 with a rate-limit header past it).
    # The R7 frame partitions its search, so back-to-back pages must stay under that rate.
    # Other clients on the same address share the limit (2 of 10 were in use on 2026-12-10).
    assert 60 / plain_interval("api.github.com", Rules.read(())) <= 8
