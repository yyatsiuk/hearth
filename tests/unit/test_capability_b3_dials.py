from evals.capability import network, qualify_extreme
from evals.capability.design_b3 import B3, B3_PILOT
from evals.capability.network import Rules, plain_interval
from evals.capability.sample import FULL, HARD


def test_the_long_page_dial_is_the_value_fixed_at_the_pilot() -> None:
    # The 2026-12-10 pilot rendered 163 of the frame's articles: none reached 500,000 visible
    # characters (longest 363,129) and 33 reached 200,000. PROTOCOL-3 records the change.
    assert qualify_extreme.LONG_PAGE_MIN_CHARS == 200_000


def test_github_searches_stay_under_the_unauthenticated_minute_limit() -> None:
    # GitHub allows 10 unauthenticated searches a minute (403 with a rate-limit header past it).
    # The R7 frame partitions its search, so back-to-back pages must stay under that rate.
    # Other clients on the same address share the limit (2 of 10 were in use on 2026-12-10).
    assert 60 / plain_interval("api.github.com", Rules.read(())) <= 8


def test_a_slow_but_steady_file_download_finishes() -> None:
    # Pilot 2026-12-10: a 7,467,700-byte NIST PDF arrived at 78,616 bytes a second (95 s). With a
    # 45 s cap every long NIST PDF failed, the very files the 100-page dial looks for.
    seconds = 7_467_700 / 78_616
    assert 2 * seconds <= network.MAX_TRANSFER_S
    assert network.MIN_SPEED_BPS < 78_616
    # tsapps.nist.gov sent a PDF's first byte after 61 s, then all 1.3 MB in 11 s (2026-12-10).
    # A stalled transfer still fails well inside the 300 s cap.
    assert 2 * 61 <= network.STALL_S <= 180


def test_benchmark_three_draws_nist_special_publications_and_benchmark_two_does_not() -> None:
    for plan in (B3, B3_PILOT):
        families = {f for row in ("R2", "T1") for f in plan[row]}
        assert "nist" not in families
    assert "nist-sp" in set(B3["R2"]) and "nist-sp" in set(B3["T1"])
    for plan in (FULL, HARD):
        assert all("nist-sp" not in families for families in plan.values())


def test_the_code_page_dial_is_the_value_fixed_at_the_pilot() -> None:
    # The 2026-12-10 pilot rendered 298 documentation pages: 4 met 60,000 characters with a block
    # past 30,000, and its one R6 slot was kept at attempt 169 of 200. 21 met 20,000 and 10,000.
    assert qualify_extreme.CODE_PAGE_MIN_CHARS == 20_000
    assert qualify_extreme.CODE_MIN_OFFSET == 10_000
