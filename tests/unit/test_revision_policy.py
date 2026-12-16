"""Maintainer review regressions: policy reload, validation and effective defaults."""

import asyncio
import os
from pathlib import Path

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.daemon import __main__ as daemon_main
from hearth.policy.gate import PolicyGate
from tests.support.platform import posix_modes


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


async def test_running_gate_reloads_denial_and_fails_closed_until_repaired(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_text("", encoding="utf-8")
    gate = PolicyGate(Settings(), resolver=public_dns)
    url = "https://example-forum.com/"
    assert (await gate.allows(url)).allowed
    path.write_text('[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8")
    assert not (await gate.allows(url)).allowed
    path.write_text('[[policy]]\nhost="example-forum.com"\ndeny="bad"\n', encoding="utf-8")
    refused = await gate.allows(url)
    assert not refused.allowed and "policy" in (refused.reason or "").lower()
    assert "bad" not in (refused.reason or "")
    path.write_text("", encoding="utf-8")
    assert (await gate.allows(url)).allowed
    path.unlink()
    assert not (await gate.allows(url)).allowed


async def test_running_gate_reloads_home_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    gate = PolicyGate(Settings(), resolver=public_dns)
    url = "https://example-forum.com/"
    assert (await gate.allows(url)).allowed
    (tmp_path / "config.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8"
    )
    assert not (await gate.allows(url)).allowed


def test_policy_errors_do_not_include_merged_settings_or_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        '[adapters.reddit]\nclient_secret="synthetic-private-value"\n', encoding="utf-8"
    )
    path = tmp_path / "machine-policy.toml"
    path.write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny="synthetic-policy-value"\n', encoding="utf-8"
    )
    with pytest.raises(SystemExit):
        daemon_main.main()
    error = capsys.readouterr().err
    assert "synthetic-private-value" not in error
    assert "synthetic-policy-value" not in error
    assert str(path) in error and "policy[0].deny" in error
    assert "input_value" not in error


def test_home_policy_validated_without_other_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny="synthetic-policy-value"\n'
        '[adapters.reddit]\nclient_secret="synthetic-private-value"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as error:
        Settings()
    assert "synthetic-" not in str(error.value)
    assert str(path) in str(error.value) and "policy[0].deny" in str(error.value)


def test_explicit_missing_machine_policy_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.unlink(missing_ok=True)
    with pytest.raises(ValueError, match="machine policy"):
        Settings()


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("host", "https://example-forum.com", "bare hostname"),
        ("host", "*.example-forum.com", "bare hostname"),
        ("host", "example-forum.com/path", "bare hostname"),
        ("host", "example-forum.com:443", "bare hostname"),
        ("deny_subdomains", ("api.example-forum.com",), "label"),
        ("deny_subdomains", ("*",), "label"),
    ],
)
def test_policy_targets_must_be_matchable(field: str, value: object, expected: str) -> None:
    with pytest.raises(ValueError, match=expected):
        HostPolicy.model_validate({"host": "example-forum.com", field: value})


@pytest.mark.parametrize("home_rule", [(), (HostPolicy(host="example-forum.com"),)])
async def test_machine_cannot_relax_effective_home_defaults(
    tmp_path: Path, home_rule: tuple[HostPolicy, ...]
) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\nmin_interval_s=0.1\nmax_concurrency=8\n',
        encoding="utf-8",
    )
    now = [0.0]

    async def sleep(delay: float) -> None:
        now[0] += delay

    gate = PolicyGate(
        Settings(
            policy=home_rule,
            policy_defaults=PolicySettings(
                default_min_interval_s=3, default_max_concurrency=1, default_jitter_s=0
            ),
        ),
        resolver=public_dns,
        clock=lambda: now[0],
        sleep=sleep,
    )
    for _ in range(2):
        async with gate.slot("https://example-forum.com/") as admission:
            assert admission.allowed
    assert now[0] == 3
    entered = asyncio.Event()

    async def second() -> None:
        async with gate.slot("https://example-forum.com/"):
            entered.set()

    async with gate.slot("https://example-forum.com/"):
        task = asyncio.create_task(second())
        await asyncio.sleep(0)
        assert not entered.is_set()
    await task


async def test_queued_admission_rechecks_policy_after_pacing(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_text("", encoding="utf-8")

    async def sleep(delay: float) -> None:
        path.write_text('[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8")

    gate = PolicyGate(Settings(), resolver=public_dns, sleep=sleep)
    async with gate.slot("https://example-forum.com/"):
        pass
    async with gate.slot("https://example-forum.com/") as admission:
        assert not admission.allowed


@posix_modes
async def test_unreadable_policy_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_text("", encoding="utf-8")
    gate = PolicyGate(Settings(), resolver=public_dns)
    path.chmod(0)
    try:
        assert not (await gate.allows("https://example-forum.com/")).allowed
    finally:
        path.chmod(0o600)


async def test_policy_replacement_with_same_size_and_mtime_reloads(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_text('[[policy]]\nhost="example-forum.com"\ndeny=false\n', encoding="utf-8")
    gate = PolicyGate(Settings(), resolver=public_dns)
    before = path.stat()
    replacement = tmp_path / "replacement.toml"
    replacement.write_text('[[policy]]\nhost="example-forum.com"\ndeny=true \n', encoding="utf-8")
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(path)
    assert not (await gate.allows("https://example-forum.com/")).allowed


@pytest.mark.parametrize(
    "defaults",
    [
        "default_min_interval_s=-1",
        "default_max_concurrency=0",
        "default_jitter_s=nan",
    ],
)
async def test_invalid_home_defaults_fail_closed_on_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    defaults: str,
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    gate = PolicyGate(Settings(), resolver=public_dns)
    (tmp_path / "config.toml").write_text(f"[policy_defaults]\n{defaults}\n", encoding="utf-8")
    admission = await gate.allows("https://example-forum.com/")
    assert not admission.allowed and not admission.retry_on_block


async def test_ipv6_policy_and_url_use_same_canonical_host(tmp_path: Path) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="0:0:0:0:0:0:0:1"\ndeny=true\n', encoding="utf-8"
    )
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    assert not (await gate.allows("https://[0:0:0:0:0:0:0:1]/")).allowed


async def test_dns_wait_does_not_restore_stale_retry_permission(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"

    async def resolver(host: str) -> tuple[str, ...]:
        path.write_text(
            '[[policy]]\nhost="example-forum.com"\nretry_on_block=false\n', encoding="utf-8"
        )
        return ("93.184.216.34",)

    gate = PolicyGate(Settings(), resolver=resolver)
    admission = await gate.allows("https://example-forum.com/")
    assert admission.allowed and not admission.retry_on_block


async def test_concurrent_admissions_share_one_lookup_and_failures_are_not_reused() -> None:
    calls: list[str] = []
    failing = [True]

    async def resolver(host: str) -> tuple[str, ...]:
        calls.append(host)
        await asyncio.sleep(0)
        if failing[0]:
            raise OSError("lookup failed")
        return ("93.184.216.34",)

    gate = PolicyGate(Settings(), resolver=resolver)
    denied = await asyncio.gather(*(gate.allows("https://example-forum.com/a") for _ in range(5)))
    assert len(calls) == 1 and not any(admission.allowed for admission in denied)
    failing[0] = False
    allowed = await asyncio.gather(*(gate.allows("https://example-forum.com/b") for _ in range(5)))
    assert len(calls) == 2 and all(admission.allowed for admission in allowed)
