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

from hearth.config_tuning import TuningSection, log_once
from hearth.connected_browser.limits import (
    ConnectedProductPages,
    ConnectedReadLimit,
    ConnectedShop,
    SiteLimit,
)
from hearth.connected_browser.protected import AnySiteSettings
from hearth.egress.settings import EgressRouteSettings, RouteName, RoutingSettings
from hearth.fallback.settings import FallbackSettings
from hearth.policy_files import (
    HostPolicy,
    PolicyError,
    PolicyIdentity,
    PolicySettings,
    PolicySource,
    file_stamp,
    load_policy,
    machine_policy_path,
    policy_document,
    policy_token,
)
from hearth.tool_sets import DEFAULT_TOOL_SET, ToolSet

__all__ = ["HostPolicy", "PolicySettings", "PolicySource"]


def hearth_home() -> Path:
    """Directory for all runtime state. Nothing is written outside it."""
    return Path(os.environ.get("HEARTH_HOME", "~/.hearth")).expanduser()


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BrowserSettings(_Section):
    # "hidden": real headed Chrome launched in the background (macOS). "headless": for
    # Linux and CI. "auto" picks hidden on macOS and headless elsewhere.
    mode: Literal["auto", "hidden", "headless"] = "auto"
    chrome_app: Path | None = None
    max_tabs: int = Field(default=8, ge=1, le=16)
    # Seconds an owned Chrome is kept after its last operation; 0 quits it at once. A read
    # that finds Chrome running skips the launch and the teardown (docs/DESIGN.md section 5).
    idle_close_s: int = Field(default=120, ge=0)
    viewport_width: int = 1280
    viewport_height: int = 900


class BrowserRecoverySettings(_Section):
    # On by default after the 2026-11-20 comparison met its rule on both halves
    # (docs/evals/browser-recovery-2026-11-20.md). Fingerprinted as its old default while
    # unset (`_LEGACY_DEFAULTS`); `enabled = false` turns it off for the install.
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
    On by default since 2026-11-18 after the replay on stored reads
    (docs/DESIGN.md section 5, HTTP first); `enabled = false` renders every page in Chrome.
    """

    enabled: bool = True
    # Agreeing comparisons in a row before a host's pages are read over HTTP.
    agreements: int = Field(default=3, ge=1, le=50)
    # Every Nth HTTP read of a trusted host is also read in the browser and compared.
    spot_check_every: int = Field(default=10, ge=1, le=1000)
    timeout_s: float = Field(default=5, ge=1, le=30)


class HTTPRescueSettings(_Section):
    """A browser read that runs out of time, answered with the page's plain HTTP reading.

    Applies where HTTP first applies. Its own section, not a field of `[http_first]`: a
    process started before a field existed rejects it in a section it knows, and ignores a
    section it does not know (AGENTS.md traps). Not part of the policy fingerprint.
    """

    # A browser read still running this long after it began also asks the page over plain
    # HTTP; if Chrome then runs out of time, that reading is the reply. 0 turns it off.
    # On 2026-11-18, 15% of successful browser reads took over 20 s, and 58% of timed-out
    # pages passed the plain checks (docs/DESIGN.md section 5, HTTP first, Rescue).
    after_s: float = Field(default=8, ge=0, le=120)


class EvidenceSettings(_Section):
    """The page reads of one `evidence` call (docs/DESIGN.md section 10, Evidence for a question).

    Its own section: a process started before it existed ignores it (AGENTS.md traps). Not
    part of the policy fingerprint: it decides which of a page's readings answers for it in
    an evidence reply, not what may be asked.
    """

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
    that says it quotes every reading gets spares (`daemon/schemas.SPARES_HEADER`); a call
    without it reads the first `pages`, as before. Its own section, not fields of `[evidence]`:
    a process started before a field existed rejects it in a section it knows and ignores a
    section it does not know (AGENTS.md traps). Not part of the policy fingerprint: it
    decides which results an evidence call reads, under the same host admission and pacing.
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
    # Results started beyond `pages` in one call; 0 reads only the first `pages`, as before.
    extra: int = Field(default=3, ge=0, le=9)
    # The first this many results are never given up before the deadline while their read
    # runs, and get no spare. 2 against 0, side by side (2026-11-19): as many answers and
    # first results, as many gold pages read as main on the site questions (0 read three
    # fewer in the first round), 0.1 s slower at the median (docs/DESIGN.md section 10).
    keep_first: int = Field(default=2, ge=0, le=5)


class EvidenceEnoughSettings(TuningSection):
    """When an `evidence` call has read enough (docs/DESIGN.md section 10, Enough readings).

    The call returns once it holds `readings` usable readings and its first results
    (`[evidence_spares] keep_first`) have ended; the results not read by then speak through
    their search snippets. Only a client that says it renders such a reply gets this
    (`daemon/schemas.ENOUGH_HEADER`); a call without it returns at `pages` readings, as
    before. Its own section: a process started before it existed ignores it (AGENTS.md
    traps). Not part of the policy fingerprint: it decides when a call stops reading.
    """

    readings: int = Field(default=3, ge=1, le=5)
    # With `readings` in hand, a result after the first among `[evidence_spares] keep_first`
    # is waited for at most this long into its read; 0 waits for it until the deadline. The
    # first result is always waited for until the deadline.
    later_kept_s: float = Field(default=2.5, ge=0, le=30)


class EvidenceExtendSettings(TuningSection):
    """Waiting past an `evidence` call's deadline for its first results (docs/DESIGN.md
    section 10, Waiting for the first results; read_window.py).

    With fewer readings in hand than `pages` asks for, a call whose caller left `wait_s` at
    its default waits up to `extra_s` more for those of its first three results still being
    read or waiting for a host or a reader, and ends the others at the deadline. 0 turns it
    off. Its own section: a process started before it existed ignores it (AGENTS.md traps).
    Not part of the policy fingerprint: it decides when a call stops reading.
    """

    extra_s: float = Field(default=6.0, ge=0, le=6)


class EvidenceReplySettings(TuningSection):
    """Post-search grace for a general question with enough of its highest-ranked pages in hand."""

    after_s: float = Field(default=0.6, ge=0, le=30)  # zero disables the shorter wait


class EvidenceEarlySettings(TuningSection):
    """Reading while the search runs (`/v1/evidence`; docs/DESIGN.md section 10).

    Once a page is within the first `top` results of `engines` of the engines that have
    answered, its read begins, at most `most` such pages a call; the final order decides
    which of them keep their place. Its own section: a process started before it existed
    ignores it (AGENTS.md traps). Not part of the policy fingerprint: it decides when a
    call's reads begin, under the same host admission and pacing.
    """

    enabled: bool = True
    top: int = Field(default=3, ge=1, le=10)
    engines: int = Field(default=2, ge=1, le=5)
    most: int = Field(default=5, ge=1, le=5)


class AdBlockingSettings(_Section):
    """Requests to listed ad and tracker hosts are refused in the reader's own Chrome.

    `src/hearth/engine/ad_hosts.txt`; docs/DESIGN.md section 5, Ad hosts. Its own section:
    a process started before a field existed rejects it in a section it knows and ignores
    a section it does not know (AGENTS.md traps). Not part of the policy fingerprint: it
    changes what a page loads, not what may be asked. `enabled = false` loads every request.
    """

    enabled: bool = True


class MCPSettings(_Section):
    """What `hearth mcp` lists (tool_sets.py; docs/DESIGN.md section 8, Tool sets).

    Its own section: a process started before it existed ignores it (AGENTS.md traps). Not
    part of the policy fingerprint: it changes which tools a session sees, not what may be
    asked. `hearth mcp --tools` and `HEARTH_MCP__TOOLS` override it per agent configuration.
    """

    # "core" since 2026-11-30; until then "all". Code from before this change accepts only
    # "all" and "small" here. A session it started keeps working after an update, since it
    # asks the installed code (daemon/stale.py); an older checkout started on such a home
    # lists every tool and its calls fail (docs/DESIGN.md section 8, Tool sets).
    tools: ToolSet = DEFAULT_TOOL_SET


def _exact_origins(values: tuple[str, ...]) -> tuple[str, ...]:
    # The URL normalizer also uses policy, which imports these settings.
    from hearth.connected_browser.origins import normalize_origin  # noqa: PLC0415

    for value in values:
        if normalize_origin(value) != value:
            raise ValueError("Use a canonical HTTP(S) origin with no trailing slash or path")
    return tuple(dict.fromkeys(values))


class ConnectedBrowserSettings(_Section):
    allow_mcp: bool = False
    login_fallback_origins: tuple[str, ...] = Field(default=(), max_length=100)

    @field_validator("login_fallback_origins")
    @classmethod
    def exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _exact_origins(values)


class ConnectedCheckFallbackSettings(_Section):
    """Sites read once through the connected profile after a visitor check a person can pass
    (connected_browser/after_check.py).

    Its own list: letting a login wall use the session and letting a shop's check use it are
    different grants. Its own table rather than a field of `[connected_browser]`: a section
    refuses a key it does not know, so a process started before the key existed (an MCP
    server lives as long as its session) could no longer load config.toml once the list was
    set. It ignores a table it does not know.
    """

    origins: tuple[str, ...] = Field(default=(), max_length=100)

    @field_validator("origins")
    @classmethod
    def exact_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _exact_origins(values)


class ConnectedOffersSearchSettings(_Section):
    """Shops whose search page a product call may run as the signed-in owner
    (`offers product`, products/owner.py), each also in `[[connected_shops]]`.

    Off by default: a `[[connected_shops]]` entry alone lets automatic reads open product
    pages only. Listing a shop here means a product call may run that shop's search in the
    owner's account, within the shop's hourly allowance, and the query lands in the
    account's history. Its own table, not a key of `[[connected_shops]]`: that entry refuses
    a key it does not know, so a process started before the key existed could no longer
    load config.toml once it was set (checked 2026-11-26 against main's client). Not part of
    the policy fingerprint: only the daemon applies it.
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
    profile is connected, so an owner who wants agents to use it through a working day
    lengthens the limit. Its own table, outside the policy fingerprint: a process from
    before it ignores a table it does not know (`policy_inputs`).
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


class CrawlSettings(_Section):
    workers: int = Field(default=8, ge=1, le=32)
    max_host_concurrency: int = Field(default=4, ge=1, le=16)
    min_host_interval_s: float = Field(default=0.25, ge=0.25, allow_inf_nan=False)


class SearchSettings(_Section):
    searxng_url: str = "http://127.0.0.1:8081"
    timeout_s: float = 15.0
    min_interval_s: float = Field(default=2.0, ge=0)
    # An engine with no answer this long after the search began is given up once most
    # engines have answered with results. Measured 2026-11-19: the five engines answer in
    # 0.5 to 1.1 s at the median and 0.8 to 2.0 s at the 95th percentile, and 14 of 58
    # searches of an agent run took 4.0 s, each waiting out one engine's timeout. 2.0 s cut
    # a slow but live naver once in 30 searches, hence 2.5 (docs/DESIGN.md section 10).
    straggler_wait_s: float = Field(default=2.5, gt=0, le=15)
    # Engines for queries written in Chinese, Japanese or Korean script; empty means the
    # default engines. Measured 2026-11-16 on 8 such known-item queries: yahoo, duckduckgo
    # web, swisscows and naver each found all 8, while quark and baidu returned CAPTCHAs,
    # 360search answered only the Chinese ones at 3.8 s median, and sogou crashed.
    cjk_engines: str = ""
    # A deep search reads this many of its first results, all within the one deadline.
    deep_results: int = Field(default=10, ge=1, le=20)
    # At most 15 s: a batch of ten deep searches reads two at a time inside 110 s.
    deep_timeout_s: float = Field(default=10.0, gt=0, le=15)


class OutputSettings(_Section):
    default_max_chars: int = 30_000
    # Extra directories that save_to and out_dir may write into, besides the client's
    # working directory, the system temp directories and $HEARTH_HOME/out.
    extra_roots: tuple[str, ...] = ()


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
    # How long `hearth unlock` waits for a person to pass a check in its window.
    timeout_s: float = Field(default=180, gt=0, le=1800)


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


class RecoverySettings(_Section):
    """Routes for a page the ladder could not read (docs/DESIGN.md section 5, Copies)."""

    # An open-access copy of a blocked paper, found by the DOI in its URL through OpenAlex.
    open_copy: bool = True
    # The Internet Archive's copy of a blocked or gone page, labelled with its date.
    archive: bool = True
    # How old an archived copy of a page that is only blocked may be. A gone page takes a
    # copy of any age: nothing newer exists.
    archive_max_age_days: int = Field(default=730, ge=1)
    # The least time left in the read's own deadline for a route to be started; with less,
    # the reply says no copy was looked for. Until 2026-11-26 this was time added past the
    # deadline (20 s). Now a refusal is not waited out and the routes run inside the read's
    # deadline (docs/DESIGN.md section 5, One budget): an archive lookup took 0.5 s and the
    # copy read 8.4 s, settling and scrolling included (Zocdoc, 2026-11-26).
    min_time_s: float = Field(default=5.0, ge=0, le=60)


# Fields added to a fingerprinted section after clients began comparing fingerprints. A
# hearth process that was started before such a field existed (an MCP server lives as long
# as its session) computes the fingerprint without it, takes the daemon for a foreign one
# and stops it on every call. So a later field is left out while it holds its default.
# 2026-11-18: `public_html` took the live install down for every open session.
_LATER_FIELDS: dict[str, frozenset[str]] = {"browser_http": frozenset({"public_html"})}

# Fields of a fingerprinted section whose default changed after clients began comparing
# fingerprints, with the default they had before. A process started before the change
# computes the fingerprint with the old default, so a field nobody set (in config.toml, the
# environment or the constructor) is fingerprinted as that old value; a value someone set
# is fingerprinted as it is, as the old code does. An unset field and one set to its old
# default therefore share a fingerprint: the daemon reloads config.toml when it changes.
_LEGACY_DEFAULTS: dict[str, dict[str, Any]] = {"browser_recovery": {"enabled": False}}


def _fingerprinted(name: str, section: BaseModel) -> dict[str, Any]:
    later = _LATER_FIELDS.get(name, frozenset())
    legacy = {
        key: value
        for key, value in _LEGACY_DEFAULTS.get(name, {}).items()
        if key not in section.model_fields_set
    }
    fields = type(section).model_fields
    return {
        key: legacy.get(key, value)
        for key, value in section.model_dump(mode="json").items()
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
            "defaults": self.policy_defaults.model_dump(mode="json"),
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
        # The daemon-only connected fallback, read limits, product rules, product-call
        # searches (`connected_offers_search`) and idle limit (`connected_session`) stay
        # out. They arrived after clients began comparing fingerprints, and a process from
        # before them ignores a table it does not know. Fingerprinted, either would make
        # such a process take the daemon for a foreign one and stop it on every call from
        # the moment the table is set (the 2026-11-18 failure). No client decision depends
        # on them: the daemon alone applies them, and it reloads config.toml when it changes.
        return inputs

    def policy_files_changed(self) -> bool:
        return any(
            file_stamp(path) != source.stamp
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
        return self.home / "cache.db"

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
