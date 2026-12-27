"""Settings and filesystem layout.

Precedence: constructor arguments, then ``HEARTH_*`` environment variables (nested fields
use a double underscore, for example ``HEARTH_BROWSER__MODE=headless``), then
``$HEARTH_HOME/config.toml``, then the defaults below.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from hearth.config.child import configured_path
from hearth.config.child import hearth_home as hearth_home
from hearth.config.connected_browser.limits import (
    ConnectedProductPages,
    ConnectedReadLimit,
    ConnectedShop,
    SiteLimit,
)
from hearth.config.connected_browser.protected import AnySiteSettings
from hearth.config.egress import EgressRouteSettings, RouteName, RoutingSettings
from hearth.config.fallback import FallbackSettings
from hearth.config.policy_files import (
    HostPolicy,
    PolicyError,
    PolicyIdentity,
    PolicySettings,
    PolicySource,
    file_changed,
    file_stamp,
    load_policy,
    machine_policy_path,
    policy_document,
    policy_token,
)
from hearth.config.tuning import TuningSection, log_once
from hearth.origin import normalize_origin
from hearth.tools.sets import DEFAULT_TOOL_SET, ToolSet

__all__ = [
    "HostPolicy",
    "PolicyError",
    "PolicyIdentity",
    "PolicySettings",
    "PolicySource",
    "policy_token",
]


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BrowserSettings(_Section):
    # "auto" and "hidden": a real Chrome window that nobody sees, on macOS and, where Xvfb is
    # installed, on Linux; headless elsewhere. "headless": no window anywhere.
    mode: Literal["auto", "hidden", "headless"] = "auto"
    chrome_app: Path | None = None
    # Chrome's own sandbox. Off only where the system refuses it and something else, such as
    # a container, keeps a hostile page away from the person's files (docs/LINUX.md).
    sandbox: bool = True
    max_tabs: int = Field(default=8, ge=1, le=16)
    # Seconds an owned Chrome is kept after its last operation; 0 quits it at once. A read
    # that finds Chrome running skips the launch and the teardown (docs/DESIGN.md section 5).
    idle_close_s: int = Field(default=120, ge=0)
    viewport_width: int = 1280
    viewport_height: int = 900

    @field_validator("chrome_app")
    @classmethod
    def locate_chrome(cls, path: Path | None) -> Path | None:
        return configured_path(path) if path is not None else None


class BrowserRecoverySettings(_Section):
    # Both halves met the decision rule in docs/evals/browser-recovery-2026-11-20.md.
    # The hash uses a fixed value while unset (_LEGACY_DEFAULTS).
    enabled: bool = True
    timeout_s: float = Field(default=40.0, ge=5, le=90)
    profile: Literal["fresh", "persistent"] = "fresh"


class BrowserHTTPSettings(_Section):
    enabled: bool = False
    public_html: bool = False
    timeout_s: float = Field(default=8, ge=1, le=30)


class HTTPFirstSettings(_Section):
    """Plain HTTP for hosts whose pages read the same over HTTP as in the browser.

    Not part of the policy fingerprint: it changes how a page is read, not what may be
    asked, and a running session must keep working when it is switched (AGENTS.md traps).
    See the replay on stored reads in docs/DESIGN.md section 5, HTTP first.
    """

    enabled: bool = True
    # Agreeing comparisons in a row before a host's pages are read over HTTP.
    agreements: int = Field(default=3, ge=1, le=50)
    # Every Nth HTTP read of a trusted host is also read in the browser and compared.
    spot_check_every: int = Field(default=10, ge=1, le=1000)
    timeout_s: float = Field(default=5, ge=1, le=30)


class HTTPRescueSettings(_Section):
    """A browser read that runs out of time, answered with the page's plain HTTP reading.

    Applies where HTTP first applies. A separate section lets clients ignore unfamiliar
    settings without adding a key to the strictly validated `[http_first]` table.
    """

    # A browser read still running this long after it began also asks the page over plain
    # HTTP; if Chrome then runs out of time, that reading is the reply. 0 turns it off.
    # In the 2026-11-18 measurement, 15% of successful browser reads exceeded 20 s and
    # 58% of timed-out pages passed the plain checks (docs/DESIGN.md section 5, HTTP first, Rescue).
    after_s: float = Field(default=8, ge=0, le=120)


class EvidenceSettings(_Section):
    """The page reads of one `evidence` call (docs/DESIGN.md section 10, Evidence for a question).

    Outside the policy fingerprint: this controls which reading represents a page.
    """

    # A page asked over plain HTTP starts in Chrome only when that request ends without a
    # reading, or this long after the host's queue let it go; a reading that passes first is
    # the page's, and Chrome is not started. 0 starts both at once. Over 80 calls each way
    # (2026-12-22) 0.8 s cut Chrome's page loads from 402 to 148; the calls took as long.
    render_after_s: float = Field(default=0.8, ge=0, le=30)
    # A glance render back this long after the call began is the page's reading. After it, a
    # plain HTTP reading that passed the checks stands in for a page still rendering. With
    # spare reads, 1 s against 3 s side by side (2026-11-19): 2.50 s against 3.15 s at the
    # median on 59 general questions and 2.30 s against 3.14 s on 48 site questions, as many
    # answers and gold pages, 91% of pages read plain against 70% (docs/DESIGN.md section 10).
    prefer_render_s: float = Field(default=1.0, ge=0, le=30)


class EvidenceSparesSettings(TuningSection):
    """The results below an `evidence` call's first `pages` (docs/DESIGN.md section 10).

    A read that ends without a usable reading gives its place to the next result, and a page
    with nothing in hand after `after_s` and no plain reading to come gets the next result
    read beside it as a spare; the call returns once it holds `pages` readings. Only a client
    that says it quotes every reading gets spares (`tools/requests.SPARES_HEADER`); a call
    without it reads the first `pages`. Host admission and pacing apply to spares.
    """

    # A page still without a reading this long after its read began, and with no plain
    # reading to come (refused, thin, not asked), gets a spare beside it; 0 starts none
    # beside such pages (failed pages are still replaced).
    after_s: float = Field(default=1.5, ge=0, le=30)
    # A page still without a reading this long after its read began, with its plain request
    # still on its way, gets a spare beside it too; 0 waits for such a page.
    pending_after_s: float = Field(default=3.0, ge=0, le=30)
    # Reads beyond `pages` running at once in one call.
    running: int = Field(default=2, ge=0, le=5)
    # Results started beyond `pages` in one call; 0 reads only the first `pages`.
    extra: int = Field(default=3, ge=0, le=9)
    # The first this many results are never given up before the deadline while their read
    # runs, and get no spare. 2 against 0, side by side (2026-11-19): as many answers and
    # first results, as many gold pages read as main on the site questions (0 read three
    # fewer in the first round), 0.1 s slower at the median (docs/DESIGN.md section 10).
    keep_first: int = Field(default=2, ge=0, le=5)


class EvidenceEnoughSettings(TuningSection):
    """When an `evidence` call has read enough (docs/DESIGN.md section 10, Enough readings).

    The call returns once it holds `readings` usable readings and its first results
    (`[evidence_spares] keep_first`) and primary listings have ended or had their time below;
    the results not read by then speak through their search snippets. Only a client that
    says it renders such a reply gets this (`tools/requests.ENOUGH_HEADER`); a call without
    it returns at `pages` readings.
    """

    readings: int = Field(default=3, ge=1, le=5)
    # With `readings` in hand, a result after the first among `[evidence_spares] keep_first`
    # is waited for at most this long into its read; 0 waits for it until the deadline.
    later_kept_s: float = Field(default=2.5, ge=0, le=30)
    # The same for the first result and primary listings; 0 waits for them until the
    # deadline, as a call whose caller set `wait_s` does. A first result that is no primary
    # listing also waits for the second and third to end. 56 recorded calls replayed
    # (2026-12-21): the 90th percentile of the time to the end of the reads fell from 5.9 to
    # 4.6 s and every page that held an answer was still read; the latest such page arrived
    # 3.0 s into its read.
    first_kept_s: float = Field(default=3.5, ge=0, le=30)


class EvidenceExtendSettings(TuningSection):
    """Waiting past an `evidence` call's deadline for its first results (docs/DESIGN.md
    section 10, Waiting for the first results; read_window.py).

    With fewer readings in hand than `pages` asks for, a call whose caller left `wait_s` at
    its default waits up to `extra_s` more for those of its first three results still being
    read or waiting for a host or a reader, and ends the others at the deadline. 0 turns it
    off. This affects only when a call stops reading.
    """

    extra_s: float = Field(default=6.0, ge=0, le=6)


class EvidenceReplySettings(TuningSection):
    """Post-search grace for a general question with enough of its highest-ranked pages in hand."""

    after_s: float = Field(default=0.6, ge=0, le=30)  # zero disables the shorter wait


class EvidenceEarlySettings(TuningSection):
    """Reading while the search runs (`/v1/evidence`; docs/DESIGN.md section 10).

    Once a page is within the first `top` results of `engines` of the engines that have
    answered, its read begins, at most `most` such pages a call; the final order decides
    which of them keep their place. The same host admission and pacing apply.
    """

    enabled: bool = True
    top: int = Field(default=3, ge=1, le=10)
    engines: int = Field(default=2, ge=1, le=5)
    most: int = Field(default=5, ge=1, le=5)
    # Asked ahead (engine/http_first/ahead.py): as each engine answers, the plain requests of
    # the first `ahead_top` pages of the order so far are sent, one a host and at most `ahead`
    # a call; none is parsed or rendered before the order is settled. 0 sends none.
    ahead: int = Field(default=5, ge=0, le=12)
    ahead_top: int = Field(default=3, ge=1, le=10)
    # The order that this many engines' answers give is read as if it were final: its first
    # `pages` begin to be read in full, and once its first three are read the search waits for
    # no other engine. 0 waits for the final order.
    settled: int = Field(default=3, ge=0, le=5)
    # Pick passages from each page as it arrives (compose.begin_picking), not from all at the end.
    # Off: it adds about 4% to a call's work (0.16 of 3.7 G instructions, 79 calls, 2026-12-22).
    pick: bool = False


class EarlyAnswersSettings(TuningSection):
    """A `scrape` with a query answers once the passage it would answer with stands.

    The page goes on loading behind the reply and its finished reading is cached
    (docs/DESIGN.md section 5, Early answers). `enabled = false` waits for the finished page.
    """

    enabled: bool = True


class AdBlockingSettings(_Section):
    """Requests to listed ad and tracker hosts are refused in the reader's own Chrome.

    See `src/hearth/engine/browser/ad_hosts.txt` and docs/DESIGN.md section 5, Ad hosts.
    This setting controls which requests a page loads. `enabled = false` loads them all.
    """

    enabled: bool = True


class MCPSettings(_Section):
    """What `hearth mcp` lists (tool_sets.py; docs/DESIGN.md section 8, Tool sets).

    `hearth mcp --tools` and `HEARTH_MCP__TOOLS` override it per agent configuration.
    """

    tools: ToolSet = DEFAULT_TOOL_SET


def _exact_origins(values: tuple[str, ...]) -> tuple[str, ...]:
    for value in values:
        if normalize_origin(value) != value:
            raise ValueError("Use a canonical HTTP(S) origin with no trailing slash or path")
    return tuple(dict.fromkeys(values))


class ConnectedBrowserSettings(_Section):
    allow_mcp: bool = False
    login_fallback_origins: tuple[str, ...] = Field(default=(), max_length=100)
    # Click the Cloudflare Turnstile checkbox in the person's own Chrome, automatically and
    # without a person: the one browser where the check can pass. Never in hearth's own
    # browser (docs/DESIGN.md section 5, Explicit connected browser).
    click_checks: bool = True

    @field_validator("login_fallback_origins")
    @classmethod
    def exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _exact_origins(values)


class ConnectedCheckFallbackSettings(_Section):
    """Sites read once through the connected profile after a visitor check a person can pass
    (connected_browser/after_check.py).

    Login walls and visitor checks have separate grants. The list has its own table
    so clients can ignore it without changing the schema of `[connected_browser]`.
    """

    origins: tuple[str, ...] = Field(default=(), max_length=100)

    @field_validator("origins")
    @classmethod
    def exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _exact_origins(values)


class ConnectedOffersSearchSettings(_Section):
    """Shops whose search page a product call may run as the signed-in user
    (`offers product`, products/owner.py), each also in `[[connected_shops]]`.

    Off by default: a `[[connected_shops]]` entry alone lets automatic reads open product
    pages only. Listing a shop here means a product call may run that shop's search in the
    user's account, within the shop's hourly allowance. Each query enters the account's
    history. Only the daemon applies this table, outside the policy fingerprint.
    """

    origins: tuple[str, ...] = Field(default=(), max_length=100)

    @field_validator("origins")
    @classmethod
    def exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _exact_origins(values)


class ConnectedStartupSettings(_Section):
    """Opt in this installation to connecting a loaded profile at startup or reload."""

    enabled: bool = Field(default=False, strict=True)


class ConnectedKeepaliveSettings(_Section):
    """Keep a startup-opted-in profile available between reads."""

    enabled: bool = Field(default=False, strict=True)


class ConnectedSessionSettings(_Section):
    """How long a connected profile stays connected without an explicit connected read.

    The default suits a person who connects for one task. An automatic fallback
    (`login_fallback_origins`, `[connected_check_fallback]`) is only available while the
    profile is connected. A user can extend the limit for a working day.
    Only the daemon applies this table, outside the policy fingerprint.
    """

    idle_minutes: int = Field(default=15, ge=1, le=1440, strict=True)


class SettleSettings(TuningSection):
    max_s: float = 8.0
    challenge_max_s: float = 15.0
    sample_ms: int = 250
    stable_samples: int = 3
    scroll_max_steps: int = 12
    scroll_max_s: float = 4.0
    virtual_scroll_max_steps: int = 32
    virtual_scroll_max_s: float = 8.0


class CacheSettings(_Section):
    ttl_html_s: int = 24 * 3600
    ttl_file_s: int = 7 * 24 * 3600
    ttl_blocked_s: int = 600
    # A 404 or 410 is the site's own answer; it is remembered this long so a caller that
    # asks for a dead URL again and again does not turn every call into a request.
    ttl_not_found_s: int = 600
    ttl_search_s: int = 900
    max_bytes: int = 300 * 1024 * 1024
    # A page whose response forbids storing it (Cache-Control: no-store) stays in memory, so
    # the next question about it does not load it again (cache/open_pages.py). Seconds after
    # the page was read, not extended by use. 0 turns the hold off, as does 0 for either bound.
    open_page_s: int = Field(default=300, ge=0, le=3600)
    # How many such pages are held, and the memory they may take together; the oldest goes
    # first. A 94,500-word page with 1,500 links took 693 KiB.
    open_pages: int = Field(default=8, ge=0, le=64)
    open_pages_bytes: int = Field(default=32 * 1024 * 1024, ge=0)


class CrawlSettings(_Section):
    workers: int = Field(default=8, ge=1, le=32)
    max_host_concurrency: int = Field(default=4, ge=1, le=16)
    min_host_interval_s: float = Field(default=0.25, ge=0.25, allow_inf_nan=False)


# The extra engine hearth asks itself, first (search/primary.py). `search.disabled_engines`
# turns it off like any other.
KEENABLE_ENGINE = "keenable"


class SearchSettings(_Section):
    searxng_url: str = "http://127.0.0.1:8081"
    timeout_s: float = 15.0
    min_interval_s: float = Field(default=2.0, ge=0)
    # An engine with no answer this long after the search began is given up once most
    # engines have answered with results. On 2026-11-19 the engines then enabled answered
    # in 0.5 to 1.1 s at the median and 0.8 to 2.0 s at the 95th percentile. Of 58
    # searches, 14 took 4.0 s waiting for one engine's timeout. A 2.0 s limit cut off
    # a responding naver once in 30 searches, hence 2.5 (docs/DESIGN.md section 10).
    straggler_wait_s: float = Field(default=2.5, gt=0, le=15)
    # Optional engine list for queries containing Han, Kana or Hangul. An explicit empty
    # string uses the backend defaults. See searxng/settings.yml for results by script.
    cjk_engines: str = ""
    disabled_engines: tuple[str, ...] = ()

    @field_validator("disabled_engines")
    @classmethod
    def engine_names(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not value.strip() or "," in value or not value.isprintable() for value in values):
            raise ValueError("Use one SearXNG engine name per disabled_engines entry.")
        return tuple(sorted({value.strip().lower() for value in values}))

    # A deep search reads this many of its first results, all within the one deadline.
    deep_results: int = Field(default=10, ge=1, le=20)
    # At most 15 s: a batch of ten deep searches reads two at a time inside 110 s.
    deep_timeout_s: float = Field(default=10.0, gt=0, le=15)


class OutputSettings(_Section):
    default_max_chars: int = 30_000
    # Extra directories that a save (the `save` tool, CLI -o) may write into, besides the
    # client's working directory, the system temp directories and $HEARTH_HOME/out.
    extra_roots: tuple[str, ...] = ()

    @field_validator("extra_roots")
    @classmethod
    def locate_roots(cls, roots: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(str(configured_path(Path(root))) for root in roots)


class LibrarySettings(_Section):
    # Mirrored docs are Markdown: one 6,000-word docs page is ~60 KB, so this holds tens of
    # thousands of pages. The least recently searched mirrors are evicted first.
    max_bytes: int = 2 * 1024 * 1024 * 1024
    default_limit: int = 200
    default_depth: int = 3


class DaemonSettings(_Section):
    idle_exit_s: int = 30 * 60
    log_max_bytes: int = 10 * 1024 * 1024
    log_backups: int = 3


class UnlockSettings(_Section):
    # How long the unlock window waits for a person to pass a check. An agent's `unlock`
    # opens it while the person may be away from the screen (on 2026-12-10 it was run by
    # hand with --timeout 900 for that reason), so the default leaves ten minutes.
    timeout_s: float = Field(default=600, gt=0, le=1800)
    # A notification with a sound when an agent's `unlock` opens the window.
    notify: bool = True


class RedditSettings(_Section):
    client_id: str | None = Field(default=None, min_length=1)
    client_secret: SecretStr | None = None


class GithubSettings(_Section):
    # Adapter settings are daemon-only and are outside policy_inputs(), even when set.
    credentials: str | None = Field(
        default=None, pattern=r"^(gh-cli|keychain:[^\x00-\x1f\x7f]{1,256})$"
    )
    token_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


class StackExchangeSettings(_Section):
    api_key: SecretStr | None = None


class AdapterSettings(_Section):
    reddit: RedditSettings = RedditSettings()
    github: GithubSettings = GithubSettings()
    stackexchange: StackExchangeSettings = StackExchangeSettings()


class ReadingSettings(_Section):
    """Which code turns a page into Markdown and facts (engine/core.py)."""

    # "rust" uses the library inside the builds made for one system; a page it does not read goes
    # to Python, and so does every page of an installation from source, which has no library.
    # "compare" reads every page both ways, answers with Python's and counts what differs.
    core: Literal["python", "rust", "compare"] = "rust"


class RecoverySettings(_Section):
    """Routes for a page the ladder could not read (docs/DESIGN.md section 5, Copies)."""

    # An open-access copy of a blocked paper, found by the DOI in its URL through OpenAlex.
    open_copy: bool = True
    # The Internet Archive's copy of a blocked or gone page, labelled with its date.
    archive: bool = True
    # How old an archived copy of a page that is only blocked may be. A gone page takes a
    # copy of any age: nothing newer exists.
    archive_max_age_days: int = Field(default=730, ge=1)
    # Minimum time remaining to start a copy route inside the read deadline. With less,
    # the reply says no copy was sought (docs/DESIGN.md section 5, One budget).
    min_time_s: float = Field(default=5.0, ge=0, le=60)


# List new fields of fingerprinted sections here. Omitting them at their default lets
# clients with different field sets recognize the same daemon.
_LATER_FIELDS: dict[str, frozenset[str]] = {
    "browser_http": frozenset({"public_html"}),
    "connected_browser": frozenset({"click_checks"}),
    "policy_defaults": frozenset({"silent_after_s"}),
    "search": frozenset({"disabled_engines"}),
}

# Preserve a stable hash for unset fields when their runtime defaults change. Explicit
# settings use their actual values. An unset field and its recorded default share
# a hash, so the daemon also checks for changes to config.toml.
_LEGACY_DEFAULTS: dict[str, dict[str, Any]] = {"browser_recovery": {"enabled": False}}


def _fingerprinted(
    name: str, section: BaseModel, *, include: set[str] | None = None
) -> dict[str, Any]:
    later = _LATER_FIELDS.get(name, frozenset())
    legacy = {
        key: value
        for key, value in _LEGACY_DEFAULTS.get(name, {}).items()
        if key not in section.model_fields_set
    }
    fields = type(section).model_fields
    return {
        key: legacy.get(key, value)
        for key, value in section.model_dump(mode="json", include=include).items()
        if key not in later or getattr(section, key) != fields[key].default
    }


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HEARTH_",
        env_nested_delimiter="__",
        frozen=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    browser: BrowserSettings = BrowserSettings()
    browser_recovery: BrowserRecoverySettings = BrowserRecoverySettings()
    browser_http: BrowserHTTPSettings = BrowserHTTPSettings()
    http_first: HTTPFirstSettings = HTTPFirstSettings()
    http_rescue: HTTPRescueSettings = HTTPRescueSettings()
    evidence: EvidenceSettings = EvidenceSettings()
    evidence_spares: EvidenceSparesSettings = EvidenceSparesSettings()
    evidence_enough: EvidenceEnoughSettings = EvidenceEnoughSettings()
    evidence_early: EvidenceEarlySettings = EvidenceEarlySettings()
    evidence_reply: EvidenceReplySettings = EvidenceReplySettings()
    evidence_extend: EvidenceExtendSettings = EvidenceExtendSettings()
    early_answers: EarlyAnswersSettings = EarlyAnswersSettings()
    ad_blocking: AdBlockingSettings = AdBlockingSettings()
    mcp: MCPSettings = MCPSettings()
    connected_browser: ConnectedBrowserSettings = ConnectedBrowserSettings()
    # Separate top-level tables keep older clients able to load the file.
    connected_check_fallback: ConnectedCheckFallbackSettings = ConnectedCheckFallbackSettings()
    connected_read_limits: tuple[ConnectedReadLimit, ...] = Field(default=(), max_length=100)
    connected_product_pages: tuple[ConnectedProductPages, ...] = Field(default=(), max_length=100)
    connected_shops: tuple[ConnectedShop, ...] = Field(default=(), max_length=100)
    connected_offers_search: ConnectedOffersSearchSettings = ConnectedOffersSearchSettings()
    connected_startup: ConnectedStartupSettings = ConnectedStartupSettings()
    connected_any_site: AnySiteSettings = AnySiteSettings()
    connected_keepalive: ConnectedKeepaliveSettings = ConnectedKeepaliveSettings()
    connected_session: ConnectedSessionSettings = ConnectedSessionSettings()
    settle: SettleSettings = SettleSettings()
    cache: CacheSettings = CacheSettings()
    crawl: CrawlSettings = CrawlSettings()
    fallback: FallbackSettings = FallbackSettings()
    egress: dict[RouteName, EgressRouteSettings] = Field(default_factory=dict)
    routing: RoutingSettings = RoutingSettings()
    search: SearchSettings = SearchSettings()
    output: OutputSettings = OutputSettings()
    library: LibrarySettings = LibrarySettings()
    policy_defaults: PolicySettings = PolicySettings()
    policy: tuple[HostPolicy, ...] = ()
    daemon: DaemonSettings = DaemonSettings()
    unlock: UnlockSettings = UnlockSettings()
    adapters: AdapterSettings = AdapterSettings()
    recovery: RecoverySettings = RecoverySettings()
    reading: ReadingSettings = ReadingSettings()

    @property
    def connected_mcp(self) -> bool:
        if "allow_mcp" in self.connected_browser.model_fields_set:
            return self.connected_browser.allow_mcp
        return self.connected_any_site.enabled

    def keepalive_for(self, profile_startup: bool) -> bool:
        return self.connected_any_site.enabled or (
            self.connected_keepalive.enabled and (profile_startup or self.connected_startup.enabled)
        )

    @property
    def connected_limits(self) -> tuple[SiteLimit, ...]:
        return (*self.connected_read_limits, *self.connected_product_pages, *self.connected_shops)

    @model_validator(mode="after")
    def unique_connected_limits(self) -> Self:
        limits = self.connected_limits
        if len({entry.origin for entry in limits}) != len(limits):
            raise ValueError("Use one connected path rule per origin")
        return self

    def connected_limit(self, origin: str) -> SiteLimit | None:
        return next((entry for entry in self.connected_limits if entry.origin == origin), None)

    @field_validator("egress")
    @classmethod
    def named_routes(cls, value: dict[str, EgressRouteSettings]) -> dict[str, EgressRouteSettings]:
        if "direct" in value:
            raise ValueError("The implicit direct route cannot be overridden")
        return value

    # Private attributes cannot be replaced by constructor or HEARTH_* settings sources.
    # A separate layer prevents a temporary home or a more specific rule relaxing policy.
    _machine: PolicySource = PrivateAttr()
    _home: PolicySource = PrivateAttr()
    _policy_paths: tuple[Path, Path] = PrivateAttr()
    _init_values: dict[str, Any] = PrivateAttr()

    def __init__(self, **values: Any) -> None:
        # Validate policy alone before Pydantic sees the secret-bearing merged settings.
        machine_path, required = machine_policy_path()
        home_path = (hearth_home() / "config.toml").absolute()
        machine = load_policy(machine_path, "machine", required=required)
        home = load_policy(home_path, "home", required=False)
        super().__init__(**values)
        if file_stamp(home_path) != home.stamp:
            raise PolicyError(f"Cannot load home policy from {home_path}: file changed; retry")
        self._machine, self._home = machine, home
        self._policy_paths = (machine_path, home_path)
        self._init_values = dict(values)
        for warning in self.tuning_warnings():
            log_once(warning)

    def tuning_warnings(self) -> tuple[str, ...]:
        return tuple(
            warning
            for name in type(self).model_fields
            if isinstance(section := getattr(self, name), TuningSection)
            for warning in section.warnings(name)
        )

    @property
    def policy_identity(self) -> tuple[PolicyIdentity, ...]:
        return (self._machine.identity, self._home.identity)

    @property
    def policy_hash(self) -> str:
        """Fingerprint exactly the policy inputs enforced by the gate, after precedence."""
        return policy_token(self.policy_inputs())

    def policy_inputs(self) -> dict[str, Any]:
        """What the fingerprint is taken over."""
        inputs: dict[str, Any] = {
            "machine": [rule.model_dump(mode="json") for rule in self._machine.rules],
            "policy": [rule.model_dump(mode="json") for rule in self.policy],
            "defaults": _fingerprinted("policy_defaults", self.policy_defaults),
            "explicit_bulk_defaults": sorted(
                self.policy_defaults.model_fields_set
                & {"default_min_interval_s", "default_max_concurrency"}
            ),
            "bulk_caps": {
                "concurrency": self.crawl.max_host_concurrency,
                "interval_s": self.crawl.min_host_interval_s,
            },
            # Paid-call authorization is part of daemon reuse; references contain no keys.
            "fallback": _fingerprinted("fallback", self.fallback),
            "browser_recovery": _fingerprinted("browser_recovery", self.browser_recovery),
            "browser_http": _fingerprinted("browser_http", self.browser_http),
            "connected_browser": _fingerprinted("connected_browser", self.connected_browser),
            "egress": {name: route.model_dump(mode="json") for name, route in self.egress.items()},
            "routing": _fingerprinted("routing", self.routing),
        }
        # Only the daemon applies connected fallback, product rules and read/idle limits.
        # Their tables stay outside the hash so clients that ignore them recognize the
        # same daemon. The daemon reloads config.toml when it changes.
        if choice := _fingerprinted("search", self.search, include={"disabled_engines"}):
            inputs["search"] = choice
        return inputs

    def policy_files_changed(self) -> bool:
        return any(
            file_changed(path, source.stamp)
            for path, source in zip(self._policy_paths, (self._machine, self._home), strict=True)
        )

    def reload_policy(self) -> Settings:
        return Settings(**self._init_values)

    @property
    def machine_policy(self) -> PolicySource:
        return self._machine

    @property
    def home_policy(self) -> PolicySource:
        return self._home

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The settings source must use the same bounded reader, never reopen a FIFO
        # through Pydantic's unbounded TOML reader after policy validation.
        data, _, _ = policy_document(hearth_home() / "config.toml", "home", required=False)
        toml = InitSettingsSource(settings_cls, data)
        return (init_settings, env_settings, toml)


class Paths(BaseModel):
    """Where runtime state lives. All under ``hearth_home()``."""

    model_config = ConfigDict(frozen=True)

    home: Path

    @property
    def cache_db(self) -> Path:
        # The ledger or HTTP-first host store can be the first user of a new home.
        from hearth.config.private_database import private_database  # noqa: PLC0415

        return private_database(self.home / "cache.db")

    @property
    def log_file(self) -> Path:
        return self.home / "logs" / "hearthd.jsonl"

    @property
    def out_dir(self) -> Path:
        return self.home / "out"

    @property
    def library(self) -> Path:
        return self.home / "library"

    @property
    def chrome_profiles(self) -> Path:
        return self.home / "chrome"

    @property
    def evals(self) -> Path:
        return Path(os.environ.get("HEARTH_EVALS_DIR", str(self.home / "evals"))).expanduser()


def paths() -> Paths:
    return Paths(home=hearth_home())
