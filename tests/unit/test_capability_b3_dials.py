from evals.capability import qualify_extreme


def test_the_long_page_dial_is_the_value_fixed_at_the_pilot() -> None:
    # The 2026-12-10 pilot rendered 163 of the frame's articles: none reached 500,000 visible
    # characters (longest 363,129) and 33 reached 200,000. PROTOCOL-3 records the change.
    assert qualify_extreme.LONG_PAGE_MIN_CHARS == 200_000
