"""Fallback cannot relax host policy or the public-address boundary."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.daemon.lifecycle import lifecycle_action
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope
from hearth.tools.requests import Health


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


@pytest.mark.parametrize(
    "overrides",
    [
        {"enabled": False},
        {"monthly_credit_cap": 0},
        {"credentials": "env:DIFFERENT_TEST_KEY"},
        {"api_url": "https://api.example-forum.com/v2/scrape"},
    ],
)
def test_client_fallback_contract_cannot_reuse_a_different_daemon(
    overrides: dict[str, object],
) -> None:
    daemon = Settings(fallback={"firecrawl": {"enabled": True}})
    client = Settings(fallback={"firecrawl": {"enabled": True, **overrides}})
    health = Health(
        version="v",
        build_id="build",
        pid=123,
        policy_identity=daemon.policy_identity,
        policy_hash=daemon.policy_hash,
    )
    assert (
        lifecycle_action(
            True,
            health,
            "build",
            "v",
            client.policy_identity,
            client.policy_hash,
        )
        == "replace"
    )


def test_fallback_config_is_explicit_and_validates_references() -> None:
    assert not Settings().fallback.firecrawl.enabled
    enabled = Settings(fallback={"firecrawl": {"enabled": True, "credentials": "env:TEST_KEY"}})
    assert enabled.fallback.firecrawl.enabled
    assert enabled.fallback.firecrawl.monthly_credit_cap == 200
    for reference in ("raw-key", "env:BAD-NAME", "keychain:", "env:NAME\n"):
        with pytest.raises(ValidationError):
            Settings(fallback={"firecrawl": {"credentials": reference}})
    for endpoint in (
        "file:///tmp/api",
        "https://secret@example-forum.com/v2/scrape",
        "http://example-forum.com/v2/scrape",
    ):
        with pytest.raises(ValidationError):
            Settings(fallback={"firecrawl": {"api_url": endpoint}})


@pytest.mark.parametrize("field", ["fallback", "retry_on_block", "deny"])
async def test_machine_policy_cannot_be_relaxed_for_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    machine = tmp_path / "machine.toml"
    machine.write_text(
        f'[[policy]]\nhost="example-forum.com"\n{field}={str(field == "deny").lower()}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(machine))
    gate = PolicyGate(
        Settings(policy=(HostPolicy(host="sub.example-forum.com", fallback=True),)),
        resolver=public_dns,
    )
    verdict = await gate.allows_fallback("https://sub.example-forum.com/article")
    assert not verdict.allowed


@pytest.mark.parametrize(
    "url", ["file:///tmp/article", "http://127.0.0.1/article", "http://[::1]/"]
)
async def test_fallback_never_sends_local_addresses_even_with_local_scrapes_enabled(
    url: str,
) -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    assert not (await gate.allows_fallback(url)).allowed


async def test_fallback_rechecks_dns_for_private_answers_and_keeps_home_false() -> None:
    async def private_dns(host: str) -> tuple[str, ...]:
        return ("93.184.216.34", "10.0.0.1")

    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(settings, resolver=private_dns)
    assert not (await gate.allows_fallback("https://example-forum.com/article")).allowed
    denied = PolicyGate(
        Settings(policy=(HostPolicy(host="example-forum.com", fallback=False),)),
        resolver=public_dns,
    )
    assert not (await denied.allows("https://example-forum.com/")).fallback
    assert not (await denied.allows_fallback("https://example-forum.com/")).allowed
    allowed = PolicyGate(Settings(), resolver=public_dns)
    assert (await allowed.allows_fallback("https://example-forum.com/")).allowed


async def test_fallback_policy_is_rechecked_after_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.toml"
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    config.write_text("[policy_defaults]\nallow_private_hosts=true\n", encoding="utf-8")

    async def changing_dns(host: str) -> tuple[str, ...]:
        config.write_text(
            "[policy_defaults]\nallow_private_hosts=true\n"
            '[[policy]]\nhost="example-forum.com"\nfallback=false\n',
            encoding="utf-8",
        )
        return ("93.184.216.34",)

    gate = PolicyGate(Settings(), resolver=changing_dns)
    assert not (await gate.allows_fallback("https://example-forum.com/article")).allowed


async def test_provider_service_floor_applies_to_every_job_and_host_caps() -> None:
    clock = [0.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    gate = PolicyGate(
        Settings(policy_defaults=PolicySettings(default_min_interval_s=0, default_jitter_s=0)),
        resolver=public_dns,
        clock=lambda: clock[0],
        sleep=sleep,
    )
    gate.set_service_floor("https://api.example-forum.com/v2/scrape", 7.5)
    starts = []
    for job in ("scrape", "batch", "crawl", "eval"):
        with request_scope(job):
            async with gate.network_slot("https://api.example-forum.com/v2/scrape") as lease:
                assert lease.admission.allowed
                await lease.acknowledge()
                starts.append(clock[0])
    assert starts == [0, 7.5, 15, 22.5]
    gate.set_service_floor("https://api.example-forum.com/", 1)
    assert gate._limits("api.example-forum.com")[1] == 7.5
