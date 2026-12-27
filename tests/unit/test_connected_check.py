"""Which public results a listed site reads again through the person's own browser."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from hearth.config import ConnectedCheckFallbackSettings, Settings, hearth_home
from hearth.connected_browser import quota, status
from hearth.connected_browser.after_check import (
    MET_LOGIN,
    READ,
    UNAVAILABLE,
    AfterCheck,
    listed_origin,
)
from hearth.connected_browser.protocol import Authorize, Capture, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine.detect.checks import PASSABLE_KINDS
from hearth.engine.ladder.signed_in import MET_CHECK
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import RequestBudget
from tests.support.fake_engine import page
from tests.support.platform import needs_connected_browser

ORIGIN = "https://example-forum.com"
OTHER = "https://other.example-forum.com"
URL = ORIGIN + "/products/lamp"
# Baseline fingerprint before connected_check_fallback was added, with an empty machine policy
# and home config (tests/conftest.py).
MAIN_POLICY_HASH = "7c6c84276c4994c8de8f03eac19c87eed2f7137cf287cb76ec9fb8512c829cf4"


def checked(kind: str = "waf_generic", url: str = URL, **update: object) -> Document:
    return page(url, text="").model_copy(
        update={
            "status": "blocked",
            "http_status": 200,
            "block": BlockInfo(kind=kind, evidence="check", suggestion="pass it"),
            **update,
        }
    )


def settings(*origins: str, **extra: object) -> Settings:
    if "connected_product_pages" not in extra:
        extra.setdefault(
            "connected_read_limits", [{"origin": origin} for origin in origins or (ORIGIN,)]
        )
    return Settings(
        connected_check_fallback={"origins": list(origins or (ORIGIN,))},
        **extra,  # type: ignore[arg-type]
    )


def test_checks_eligible_for_connected_fallback() -> None:
    assert {"cloudflare_challenge", "datadome", "perimeterx", "waf_generic"} == PASSABLE_KINDS


@pytest.mark.parametrize("any_site", [False, True])
def test_puzzle_is_ineligible_for_connected_fallback(any_site: bool) -> None:
    config = settings(connected_any_site={"enabled": any_site})
    assert listed_origin(URL, ScrapeOptions(), checked("verification_widget"), config) == ""


@pytest.mark.parametrize("kind", sorted(PASSABLE_KINDS))
def test_a_check_a_person_can_pass_qualifies(kind: str) -> None:
    assert listed_origin(URL, ScrapeOptions(), checked(kind), settings()) == ORIGIN


def test_a_failed_recovery_attempt_leaves_the_check_qualifying() -> None:
    # A failed browser recovery merges its diagnostics into the public result, with an empty
    # `retry_after` when the site asked for no wait (browser_recovery/controller.py). With
    # recovery on, every check reaches this step that way.
    public = checked(meta={"retry_after": "", "recovery_profile": "fresh"})
    assert listed_origin(URL, ScrapeOptions(), public, settings()) == ORIGIN


@pytest.mark.parametrize(
    "public",
    [
        checked("rate_limited", http_status=429),
        checked("http_403", http_status=403),
        checked("akamai"),
        checked("cloudflare_challenge", http_status=429),
        checked("cloudflare_challenge", meta={"retry_after": "30"}),
        page(URL).model_copy(update={"status": "not_found", "http_status": 404}),
        checked("login_required").model_copy(update={"status": "login_wall"}),
        page(URL),
    ],
    ids=["rate-limit", "bare-403", "akamai", "429", "retry-after", "not-found", "login", "ok"],
)
def test_other_results_do_not_qualify(public: Document) -> None:
    assert listed_origin(URL, ScrapeOptions(), public, settings()) == ""


@pytest.mark.parametrize(
    ("configured", "url", "final"),
    [
        ((), URL, URL),  # the default: an empty list
        ((OTHER,), URL, URL),  # another listed site
        ((ORIGIN,), "https://example-forum.com:8443/products/lamp", None),  # another port
        ((ORIGIN,), "http://example-forum.com/products/lamp", None),  # another scheme
        ((ORIGIN,), URL, OTHER + "/challenge"),  # the check ended on another origin
    ],
)
def test_only_an_exactly_listed_origin_qualifies(
    configured: tuple[str, ...], url: str, final: str | None
) -> None:
    config = Settings(connected_check_fallback={"origins": list(configured)})
    public = checked(url=url, final_url=final or url)
    assert listed_origin(url, ScrapeOptions(), public, config) == ""


def test_the_login_list_does_not_grant_the_check_fallback() -> None:
    config = Settings(connected_browser={"login_fallback_origins": [ORIGIN]})
    assert listed_origin(URL, ScrapeOptions(), checked(), config) == ""


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (URL, ORIGIN),
        (ORIGIN + "/products", ORIGIN),
        (ORIGIN + "/orders/7", ""),
        (ORIGIN + "/products-old", ""),
        (URL + "?variant=2", ""),
    ],
)
def test_a_path_limit_narrows_the_fallback(url: str, expected: str) -> None:
    config = settings(connected_read_limits=[{"origin": ORIGIN, "path_prefixes": ["/products"]}])
    assert listed_origin(url, ScrapeOptions(), checked(url=url), config) == expected


@pytest.mark.parametrize("options", [ScrapeOptions(screenshots=True), ScrapeOptions(wait_for="#x")])
def test_options_the_connected_reader_lacks_keep_the_public_result(options: ScrapeOptions) -> None:
    assert listed_origin(URL, options, checked(), settings()) == ""


def test_later_pages_of_a_pdf_behind_a_check_are_read_too() -> None:
    assert listed_origin(URL, ScrapeOptions(first_page=301), checked(), settings()) == ORIGIN


@pytest.mark.parametrize("value", [ORIGIN + "/products", "*.example-forum.com", ORIGIN + "/"])
def test_the_list_takes_exact_origins_only(value: str) -> None:
    with pytest.raises(ValidationError):
        ConnectedCheckFallbackSettings(origins=(value,))


def test_the_list_and_the_limits_leave_the_fingerprint_as_older_code_computes_it() -> None:
    # An MCP server started before these tables existed ignores them and computes this hash
    # whether or not they are set; any other value from the daemon makes it take the daemon
    # for a foreign one and stop it on every call (AGENTS.md traps).
    assert Settings().policy_hash == MAIN_POLICY_HASH
    listed = settings(
        connected_read_limits=[{"origin": ORIGIN, "path_prefixes": ["/products"]}],
        connected_product_pages=[{"origin": OTHER, "layout": "amazon"}],
        connected_session={"idle_minutes": 480},
        connected_startup={"enabled": True},
    )
    assert listed.connected_check_fallback.origins == (ORIGIN,)
    assert listed.connected_startup.enabled
    assert listed.policy_hash == MAIN_POLICY_HASH
    later = {
        "connected_check_fallback",
        "connected_read_limits",
        "connected_product_pages",
        "connected_session",
        "connected_startup",
    }
    assert not later & set(listed.policy_inputs())


def test_the_product_call_opt_in_leaves_the_fingerprint_as_older_code_computes_it() -> None:
    # A key in a `[[connected_shops]]` entry would make an older process fail to load the
    # file (that entry refuses keys it does not know); its own table it ignores. With or
    # without the table, the fingerprint is the one older code computes (AGENTS.md traps).
    shop = '[[connected_shops]]\norigin = "https://www.amazon.com"\n'
    (hearth_home() / "config.toml").write_text(shop, encoding="utf-8")
    without = Settings()
    table = '[connected_offers_search]\norigins = ["https://www.amazon.com"]\n'
    (hearth_home() / "config.toml").write_text(shop + "\n" + table, encoding="utf-8")
    opted = Settings()
    assert opted.connected_offers_search.origins == ("https://www.amazon.com",)
    assert without.policy_hash == opted.policy_hash == MAIN_POLICY_HASH
    assert "connected_offers_search" not in opted.policy_inputs()


def test_the_list_loads_from_config_toml() -> None:
    (hearth_home() / "config.toml").write_text(
        f'[connected_check_fallback]\norigins = ["{ORIGIN}"]\n', encoding="utf-8"
    )
    config = Settings()
    assert config.connected_check_fallback.origins == (ORIGIN,)
    assert not config.connected_browser.login_fallback_origins


def connected(config: Settings, *granted: str) -> ConnectedBrowser:
    browser = ConnectedBrowser(PolicyGate(config))
    browser.connect(Hello(version=1, connected=True, origins=granted or (ORIGIN,)))
    return browser


def deadline(seconds: float = 20) -> float:
    return asyncio.get_running_loop().time() + seconds


async def test_missing_limit_keeps_public_check_and_names_both_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(connected_read_limits=[{"origin": OTHER}])
    browser = connected(config)
    calls = []

    async def read(*args: object, **kwargs: object) -> Document:
        calls.append(args)
        return page(URL)

    monkeypatch.setattr(browser, "scrape", read)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert not calls
    assert note is not None and note.document is None and note.warning == UNAVAILABLE
    assert ORIGIN in note.step
    assert "[[connected_read_limits]]" in note.step and "[[connected_product_pages]]" in note.step


async def test_only_visitor_check_preflight_requires_a_limits_entry() -> None:
    config = settings(
        connected_read_limits=[], connected_browser={"login_fallback_origins": [ORIGIN]}
    )
    browser = connected(config)
    assert await browser._preflight(URL, ScrapeOptions(), False, "login") is None
    assert await browser._preflight(URL, ScrapeOptions(), True, "login") is None
    refused = await browser._preflight(URL, ScrapeOptions(), True, "check")
    assert refused is not None and refused.status == "blocked"


async def test_removing_the_limit_stops_an_in_flight_check_read() -> None:
    browser = ConnectedBrowser(PolicyGate(settings()))
    session = browser.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    read = asyncio.create_task(browser.scrape(URL, ScrapeOptions(), automatic=True, after="check"))
    command = await browser.next_command(session)
    browser.gate.settings = settings(connected_read_limits=[])
    await browser.event(session, Authorize(id=command["id"], request="nav", url=URL, method="GET"))
    decision = await browser.next_command(session)
    await browser.event(session, Capture(id=command["id"], url=URL, final_url=URL, snapshot={}))
    result = await read
    assert decision["allow_filtered"] is False and result.status == "blocked"


@needs_connected_browser
async def test_no_connected_profile_names_how_to_connect() -> None:
    browser = ConnectedBrowser(PolicyGate(settings()))
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.document is None and note.warning == UNAVAILABLE
    assert "hearth browser install" in note.step and "Load unpacked" in note.step
    assert "Open Hearth from Chrome's extensions menu" in note.step and ORIGIN in note.step
    assert browser._commands.empty()


async def test_windows_does_not_advise_a_retry_that_cannot_help(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status, "sys", SimpleNamespace(platform="win32"))
    browser = ConnectedBrowser(PolicyGate(settings()))
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.step == f"For {ORIGIN}: {status.UNSUPPORTED}"


@needs_connected_browser
async def test_a_connected_profile_without_this_site_granted_names_it_too() -> None:
    browser = connected(settings(), OTHER)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.warning == UNAVAILABLE and "allow the site there" in note.step
    assert browser._commands.empty()


async def test_an_unlisted_site_is_not_touched(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = connected(settings(OTHER), ORIGIN)

    async def forbidden(*args: object, **kwargs: object) -> Document:
        raise AssertionError("an unlisted site must never be read with the session")

    monkeypatch.setattr(browser, "scrape", forbidden)
    assert await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline()) is None


async def test_the_connected_read_runs_inside_the_read_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One budget (docs/DESIGN.md section 5): the read used to add 12.5 s past the deadline.
    browser = connected(settings())
    limits: list[float | None] = []

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        limits.append(options.timeout_s)
        return page(URL, text="The lamp, in stock.").model_copy(
            update={"tier": "connected_browser"}
        )

    monkeypatch.setattr(browser, "scrape", read)
    async with RequestBudget(6, exclude_queue=False, ceiling_s=120) as budget:
        before = budget.deadline
        note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), budget.deadline)
        assert budget.deadline == before
    assert note is not None and note.document is not None
    assert limits and limits[0] is not None and limits[0] <= 6 - 0.5


async def test_too_little_time_left_opens_no_tab() -> None:
    browser = connected(settings())
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline(1))
    assert note is not None and note.warning == UNAVAILABLE and not note.step
    assert browser._commands.empty()


@pytest.mark.parametrize(
    ("answer", "warning"),
    [
        (page(URL, text="The lamp, in stock."), READ),
        (checked("waf_generic"), MET_CHECK),
        (checked("login_required").model_copy(update={"status": "login_wall"}), MET_LOGIN),
        (page(URL, text="").model_copy(update={"status": "error", "error": "x"}), UNAVAILABLE),
        (page(URL, text="   "), UNAVAILABLE),
    ],
    ids=["read", "met-check", "met-login", "failed", "empty"],
)
async def test_what_the_connected_tab_showed(
    monkeypatch: pytest.MonkeyPatch, answer: Document, warning: str
) -> None:
    browser = connected(settings())
    calls: list[tuple[str, bool, str]] = []

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        calls.append((url, automatic, after))
        assert options.timeout_s and options.timeout_s > 3
        return answer.model_copy(update={"tier": "connected_browser"})

    monkeypatch.setattr(browser, "scrape", read)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert calls == [(URL, True, "check")]
    assert note is not None
    if warning == READ:
        assert note.document is not None and READ in note.document.diagnostics.warnings
        assert (
            "Your settings let your own Chrome read this page when the public reader could not."
            in render_header(note.document)
        )
    else:
        assert note.document is None and note.warning == warning
        assert ("retry once" in note.step) is (warning in {MET_CHECK, MET_LOGIN})


async def test_a_page_the_connected_tab_was_told_is_gone_is_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = connected(settings())
    gone = page(URL, text="").model_copy(
        update={
            "status": "not_found",
            "http_status": 404,
            "tier": "connected_browser",
            "block": BlockInfo(kind="http_404", evidence="HTTP 404", suggestion="Check the URL."),
        }
    )

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        return gone

    monkeypatch.setattr(browser, "scrape", read)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    # The public reader met a wall; the user's browser was told the page does not exist.
    assert note is not None and note.document is gone


async def test_the_shared_hourly_ceiling_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = connected(settings())

    async def read(url: str, options: ScrapeOptions, *, automatic: bool, after: str) -> Document:
        return page(url, text="").model_copy(
            update={"status": "error", "error": quota.TOTAL_CEILING}
        )

    monkeypatch.setattr(browser, "scrape", read)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.document is None
    assert note.warning == quota.TOTAL_CEILING and "shared hourly ceiling" in note.step


async def test_a_rate_limit_in_the_connected_tab_is_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = connected(settings())
    limited = checked("rate_limited", http_status=429, meta={"retry_after": "60"})

    async def read(*args: object, **kwargs: object) -> Document:
        return limited

    monkeypatch.setattr(browser, "scrape", read)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.document == limited


async def test_one_hourly_ceiling_covers_login_and_check_reads() -> None:
    # One login-fallback attempt already used the only slot of this origin's hour.
    config = Settings(
        connected_read_limits=[{"origin": ORIGIN, "automatic_reads_per_hour": 1}],
        connected_check_fallback={"origins": [ORIGIN]},
        connected_browser={"login_fallback_origins": [ORIGIN]},
    )
    assert quota.reserve(hearth_home() / "connected-reads.sqlite3", ORIGIN, 1)
    browser = connected(config)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.warning == quota.CEILING and "hourly" in note.step
    assert browser._commands.empty()


async def test_a_zero_ceiling_disables_the_fallback() -> None:
    config = settings(connected_read_limits=[{"origin": ORIGIN, "automatic_reads_per_hour": 0}])
    browser = connected(config)
    note = await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline())
    assert note is not None and note.warning == quota.CEILING
    assert browser._commands.empty()


@pytest.mark.parametrize(
    ("lists", "after"),
    [
        ({"connected_browser": {"login_fallback_origins": [ORIGIN]}}, "check"),
        ({"connected_check_fallback": {"origins": [ORIGIN]}}, "login"),
    ],
)
async def test_each_automatic_read_keeps_to_its_own_list(
    lists: dict[str, dict[str, list[str]]], after: str
) -> None:
    browser = connected(Settings(**lists))  # type: ignore[arg-type]
    result = await browser.scrape(URL, ScrapeOptions(), automatic=True, after=after)  # type: ignore[arg-type]
    assert result.status == "blocked" and browser._commands.empty()


async def test_retry_on_block_false_refuses_the_automatic_read(tmp_path: Path) -> None:
    config = settings(policy=[{"host": "example-forum.com", "retry_on_block": False}])
    browser = connected(config)
    result = await browser.scrape(URL, ScrapeOptions(), automatic=True, after="check")
    assert result.status == "blocked" and browser._commands.empty()


@pytest.mark.parametrize(
    "rule",
    [{"connected_browser": False}, {"retry_on_block": False}, {"deny": True}],
)
async def test_a_host_rule_keeps_the_page_public_without_a_connect_line(
    rule: dict[str, bool],
) -> None:
    browser = ConnectedBrowser(PolicyGate(settings(policy=[{"host": "example-forum.com", **rule}])))
    assert await AfterCheck(browser)(URL, ScrapeOptions(), checked(), deadline()) is None


def test_public_url_cleanup_cannot_qualify_a_product_route() -> None:
    config = settings(connected_product_pages=[{"origin": ORIGIN, "layout": "amazon"}])
    clean = ORIGIN + "/dp/B0D1XD1ZV3"
    assert listed_origin(clean, ScrapeOptions(), checked(url=clean), config, clean) == ORIGIN
    # The link as a search result gives it, and the check page the shop served at that link.
    link = ORIGIN + "/Apple-AirPods-Pro/dp/B0D1XD1ZV3/ref=sr_1_3"
    assert listed_origin(link, ScrapeOptions(), checked(url=link), config, link) == ORIGIN
    assert not listed_origin(clean, ScrapeOptions(), checked(url=clean), config, clean + "?utm_x=1")
    assert not listed_origin(clean, ScrapeOptions(), checked(url=ORIGIN + "/orders"), config)
