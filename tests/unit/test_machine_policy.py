import asyncio
from pathlib import Path

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.policy.gate import PolicyGate


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


@pytest.mark.parametrize("home_name", ["first", "second"])
async def test_machine_denial_survives_home_and_more_specific_allow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_name: str
) -> None:
    machine = tmp_path / "machine-policy.toml"
    machine.write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny_subdomains=["api"]\n', encoding="utf-8"
    )
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / home_name))
    gate = PolicyGate(
        Settings(policy=(HostPolicy(host="api.example-forum.com", deny=False),)),
        resolver=public_dns,
    )
    assert not (await gate.allows("https://api.example-forum.com/data")).allowed
    assert (await gate.allows("https://www.example-forum.com/")).allowed


@pytest.mark.parametrize("machine_deny,home_deny", [(True, False), (False, True)])
async def test_either_policy_can_deny(tmp_path: Path, machine_deny: bool, home_deny: bool) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        f'[[policy]]\nhost="example-forum.com"\ndeny={str(machine_deny).lower()}\n',
        encoding="utf-8",
    )
    gate = PolicyGate(
        Settings(policy=(HostPolicy(host="example-forum.com", deny=home_deny),)),
        resolver=public_dns,
    )
    assert not (await gate.allows("https://example-forum.com/")).allowed


@pytest.mark.parametrize("machine_interval,home_interval", [(10, 2), (2, 10)])
async def test_strictest_limits_and_retry_rule_win(
    tmp_path: Path, machine_interval: int, home_interval: int
) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\n'
        f"min_interval_s={machine_interval}\nmax_concurrency=1\nretry_on_block=false\n",
        encoding="utf-8",
    )
    now = [0.0]

    async def sleep(delay: float) -> None:
        now[0] += delay

    gate = PolicyGate(
        Settings(
            policy=(
                HostPolicy(
                    host="example-forum.com", min_interval_s=home_interval, max_concurrency=4
                ),
            ),
            policy_defaults=PolicySettings(default_jitter_s=0),
        ),
        resolver=public_dns,
        clock=lambda: now[0],
        sleep=sleep,
    )
    for _ in range(2):
        async with gate.slot("https://example-forum.com/") as admission:
            assert admission.allowed and not admission.retry_on_block
    assert now[0] == 10
    # The effective limit also governs simultaneous requests, not only pacing.
    entered = asyncio.Event()

    async def second() -> None:
        async with gate.slot("https://example-forum.com/"):
            entered.set()

    async with gate.slot("https://example-forum.com/"):
        task = asyncio.create_task(second())
        await asyncio.sleep(0)
        assert not entered.is_set()
    await task
    assert entered.is_set()


@pytest.mark.parametrize(
    "content",
    [
        "[[policy]",
        '[[policy]]\nhost="example-forum.com"\ndeny="no"',
        '[[policy]]\nhost="example-forum.com"\nmax_concurrency=0',
        "[polciy]\ndeny=true",
    ],
)
def test_invalid_machine_policy_fails_closed(tmp_path: Path, content: str) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="machine policy") as error:
        Settings()
    assert str(path) in str(error.value)


async def test_default_machine_policy_path_is_independent_of_hearth_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HEARTH_POLICY_FILE")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    directory = tmp_path / ".config" / "hearth"
    directory.mkdir(parents=True)
    (directory / "policy.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8"
    )
    gate = PolicyGate(Settings(), resolver=public_dns)
    assert not (await gate.allows("https://example-forum.com/")).allowed


def test_invalid_machine_encoding_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_bytes(b"\xff")
    with pytest.raises(ValueError) as error:
        Settings()
    assert "machine policy" in str(error.value) and str(path) in str(error.value)


def test_home_policy_provenance_retains_file_rules_when_overridden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8"
    )
    monkeypatch.setenv("HEARTH_POLICY", "[]")
    settings = Settings()
    assert settings.policy == ()
    assert len(settings.home_policy.rules) == 1
    assert settings.home_policy.rules[0].host == "example-forum.com"
