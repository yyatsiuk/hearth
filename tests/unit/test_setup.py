"""The installed and editable CLI use the same plan, without invoking Docker in tests."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from hearth.setup import doctor
from hearth.setup import plan as setup
from hearth.setup.doctor import Check
from hearth.setup.files import apply_plan, plan_search
from tests.support.platform import needs_symlinks, posix_modes


def test_compact_doctor_hides_healthy_search_settings() -> None:
    check = Check(name="Search settings", passed=True, detail="Current settings.")
    report = doctor.DoctorReport(checks=(check,), exit_code=0)
    assert doctor.render_doctor(report) == "PASS Search settings: Current settings."
    assert doctor.render_doctor(report, compact=True) == ""


@posix_modes
def test_plan_and_upgrade_preserve_port_config_and_secret(tmp_path: Path) -> None:
    home = tmp_path / "hearth"
    first = plan_search(home, "19321", None)
    assert not home.exists()
    assert first.port == 19321
    assert first.project != plan_search(tmp_path / "other", "19321", None).project
    assert first.directory == home / "search"
    apply_plan(first)
    config = home / "config.toml"
    assert (
        config.read_text(encoding="utf-8") == '[search]\nsearxng_url = "http://127.0.0.1:19321"\n'
    )
    env = first.directory / ".env"
    assert env.stat().st_mode & 0o777 == 0o600
    settings = first.directory / "searxng/settings.yml"
    compose = first.directory / "compose.yaml"
    watched = (env, config, settings, compose)
    before = [(f.read_bytes(), f.stat().st_mtime_ns) for f in watched]
    again = plan_search(home, None, None)
    assert again.port == first.port
    assert not again.changes
    apply_plan(again)
    assert before == [(f.read_bytes(), f.stat().st_mtime_ns) for f in watched]

    settings.write_text("# earlier release\n", encoding="utf-8")
    upgrade = plan_search(home, None, None)
    assert upgrade.changes == (f"Refresh {settings}",)
    apply_plan(upgrade)
    assert settings.read_bytes() == before[2][0]
    for i in (0, 1, 3):
        assert (watched[i].read_bytes(), watched[i].stat().st_mtime_ns) == before[i]


def test_mismatches_do_not_overwrite_existing_settings(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[browser]\nmode = "headless"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"search\.searxng_url"):
        plan_search(tmp_path, "19321", "http://127.0.0.1:19321")
    assert config.read_text(encoding="utf-8") == '[browser]\nmode = "headless"\n'
    apply_plan(plan_search(tmp_path, None, None))
    with pytest.raises(ValueError, match=r"\.env"):
        plan_search(tmp_path, "19321", None)
    with pytest.raises(ValueError, match="HEARTH_SEARCH__SEARXNG_URL"):
        plan_search(tmp_path, None, "http://127.0.0.1:19321")


@pytest.mark.parametrize("port", ["0", "-1", "65536", "abc"])
def test_bad_port_has_a_remedy(tmp_path: Path, port: str) -> None:
    home = tmp_path / "hearth"
    with pytest.raises(ValueError, match="1 to 65535"):
        plan_search(home, port, None)
    assert not home.exists()


def test_dry_run_describes_files_and_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "uncreated"
    monkeypatch.setenv("HEARTH_HOME", str(home))
    monkeypatch.setenv("HEARTH_SEARXNG_PORT", "19321")
    monkeypatch.setattr(setup, "docker_problem", lambda: pytest.fail("ran a subprocess"))
    lines: list[str] = []
    assert setup.run_setup(dry_run=True, quick=False, emit=lines.append) == 0
    output = "\n".join(lines)
    for detail in (
        "Chrome",
        "Docker",
        str(home / "config.toml"),
        str(home / "search/.env"),
        str(home / "search/compose.yaml"),
        str(home / "search/searxng/settings.yml"),
        "docker compose",
        "hearth doctor",
        "claude mcp add",
        "codex mcp add",
    ):
        assert detail in output
    assert not home.exists()


def test_without_docker_only_search_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "reader"))
    monkeypatch.setattr(setup, "_own_program", lambda: False)  # as on Windows
    monkeypatch.setattr(
        setup, "docker_problem", lambda: "Install Docker Desktop, then run hearth setup."
    )

    async def local_checks(settings: object) -> tuple[list[Check], bool]:
        return [], True

    async def read() -> Check:
        return Check(name="Scrape canary", passed=True, detail="ok")

    def unexpected_backend() -> None:
        pytest.fail("Setup contacted a local backend without Docker")

    monkeypatch.setattr(doctor, "ServiceClient", unexpected_backend)
    monkeypatch.setattr(doctor, "_local_checks", local_checks)
    monkeypatch.setattr(doctor, "_scrape_canary", read)
    lines: list[str] = []
    assert setup.run_setup(dry_run=False, quick=False, emit=lines.append) == 0
    assert not (tmp_path / "reader/search").exists()
    output = "\n".join(lines)
    assert "WARN Web search:" in output and "Install Docker Desktop" in output
    assert "Reader ready for scrape" in output
    assert "hearth setup --register" in lines[-1]


@pytest.mark.parametrize(("missing", "started"), [(None, True), ("run uv sync", False)])
def test_setup_starts_preparing_scans_where_recognition_is_available(
    monkeypatch: pytest.MonkeyPatch,
    no_detached_ocr_warm_up: list[str],
    missing: str | None,
    started: bool,
) -> None:
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    monkeypatch.setattr(setup.pdf_ocr, "unavailable", lambda: missing)
    lines: list[str] = []
    setup._prepare_scans(lines.append)
    assert bool(no_detached_ocr_warm_up) is started
    assert len(lines) == int(started) and all("up to a minute" in line for line in lines)


def test_setup_prepares_scans_after_its_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    async def diagnose(**_: object) -> object:
        return SimpleNamespace(reader_ok=False, exit_code=1)

    order: list[str] = []
    monkeypatch.setattr(setup, "diagnose", diagnose)
    monkeypatch.setattr(setup, "render_doctor", lambda report, compact: "report")
    monkeypatch.setattr(setup, "should_ask", lambda emit, ready: False)
    monkeypatch.setattr(setup, "_prepare_scans", lambda emit: order.append("prepare"))
    assert setup.run_setup(dry_run=False, quick=True, no_search=True, emit=order.append) == 1
    assert order[-2:] == ["report", "prepare"]


def test_the_store_copy_is_connected_last_and_without_a_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def diagnose(**_: object) -> object:
        return SimpleNamespace(reader_ok=True, exit_code=0, search_problem=None, read_ok=True)

    order: list[str] = []
    monkeypatch.setattr(setup, "diagnose", diagnose)
    monkeypatch.setattr(setup, "render_doctor", lambda report, compact: "report")
    monkeypatch.setattr(setup, "should_ask", lambda *_, **__: pytest.fail("asked again"))
    monkeypatch.setattr(setup, "_prepare_scans", lambda emit: None)
    monkeypatch.setattr(setup, "_offer", lambda emit, dry_run: order.append("agents"))
    monkeypatch.setattr(setup, "connect_store_copy", lambda emit: order.append("chrome"))
    assert (
        setup.run_setup(
            dry_run=False, quick=True, no_search=True, from_store=True, emit=order.append
        )
        == 0
    )
    # The extension's page ticks "installed" when Chrome connects, so the questions come first.
    assert order[-2:] == ["agents", "chrome"]


@needs_symlinks
def test_search_assets_stay_under_home(tmp_path: Path) -> None:
    directory = tmp_path / "search"
    other = tmp_path / "other"
    directory.mkdir()
    other.mkdir()
    (directory / "searxng").symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError, match="regular file under HEARTH_HOME"):
        plan_search(tmp_path, None, None)
    assert not list(other.iterdir())


def test_fresh_setup_selects_an_unused_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket  # noqa: PLC0415

    from hearth.setup import files as setup_files  # noqa: PLC0415

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        occupied = listener.getsockname()[1]
        monkeypatch.setattr(setup_files, "_DEFAULT_PORT", occupied)
        plan = plan_search(tmp_path, None, None)
    assert plan.port != occupied
    assert plan.create_config
    apply_plan(plan)
    assert plan_search(tmp_path, None, None).url == plan.url


@pytest.mark.parametrize("dry_run", [True, False])
def test_no_search_skips_all_search_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    home = tmp_path / "reader"
    monkeypatch.setenv("HEARTH_HOME", str(home))
    # Doctor reads the agent files under the user's folder; keep that inside the test.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(setup, "docker_problem", lambda: pytest.fail("probed Docker"))
    monkeypatch.setattr(setup, "_plan", lambda: pytest.fail("planned a search service"))
    monkeypatch.setattr(doctor, "_search_check", lambda *a, **kw: pytest.fail("checked search"))

    async def local_checks(settings: object) -> tuple[list[Check], bool]:
        return [Check(name="Chrome", passed=True, detail="/fixture/Chrome.app")], True

    async def read() -> Check:
        return Check(name="Scrape canary", passed=True, detail="ok")

    monkeypatch.setattr(doctor, "_local_checks", local_checks)
    monkeypatch.setattr(doctor, "_scrape_canary", read)
    lines: list[str] = []
    assert setup.run_setup(dry_run=dry_run, quick=False, no_search=True, emit=lines.append) == 0
    output = "\n".join(lines)
    assert "skip" in output.lower() and "search" in output
    assert not (home / "search").exists()
    if not dry_run:
        assert "/fixture/Chrome.app" in output and "Reader ready for scrape" in output


async def test_wait_for_published_health_and_bound_a_stalled_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses = iter([503, 200])

    async def probe(self: httpx.AsyncClient, url: str) -> httpx.Response:
        assert url == "http://127.0.0.1:19321/healthz"
        if status := next(statuses, None):
            return httpx.Response(status)
        await asyncio.Event().wait()
        pytest.fail("a stalled probe must time out")

    monkeypatch.setattr(httpx.AsyncClient, "get", probe)
    await setup._wait_for_search("http://127.0.0.1:19321", 2)
    with pytest.raises(TimeoutError):
        await setup._wait_for_search("http://127.0.0.1:19321", 0.1)


def test_setup_reapplies_exclusions_to_updated_package_and_can_restore_engines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml  # noqa: PLC0415

    from hearth.setup import files as setup_files  # noqa: PLC0415

    package = tmp_path / "package"
    assets = package / "data"
    (assets / "searxng").mkdir(parents=True)
    (assets / "compose.yaml").write_text("services: {}", encoding="utf-8")
    shipped = assets / "searxng/settings.yml"
    monkeypatch.setattr(setup_files, "files", lambda _: package)
    home = tmp_path / "home"
    home.mkdir()
    config = home / "config.toml"
    config.write_text('[search]\ndisabled_engines = ["yandex"]\n', encoding="utf-8")
    installed = home / "search/searxng/settings.yml"
    for names in (["yahoo", "yandex"], ["yandex", "naver", "yahoo"]):
        shipped.write_text(
            yaml.safe_dump(
                {
                    "use_default_settings": {"engines": {"keep_only": names}},
                    "engines": [{"name": name, "disabled": False} for name in names],
                }
            ),
            encoding="utf-8",
        )
        apply_plan(plan_search(home, None, None))
        current = yaml.safe_load(installed.read_bytes())
        allowed = [name for name in names if name != "yandex"]
        assert current["use_default_settings"]["engines"]["keep_only"] == allowed
        assert [entry["name"] for entry in current["engines"]] == allowed
        assert not plan_search(home, None, None).changes

    config.write_text("[search]\ndisabled_engines = []\n", encoding="utf-8")
    apply_plan(plan_search(home, None, None))
    assert installed.read_bytes() == shipped.read_bytes()


@needs_symlinks
def test_printed_registration_lines_keep_the_symlinked_home_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real-parent"
    real.mkdir()
    alias = tmp_path / "linked-parent"
    alias.symlink_to(real, target_is_directory=True)
    home = alias / "hearth"
    monkeypatch.setenv("HEARTH_HOME", str(home))
    lines: list[str] = []
    setup._registration(lines.append)
    printed = [line for line in lines if " mcp add " in line]
    assert len(printed) == 2
    for line in printed:
        assert f"--env HEARTH_HOME={home} " in line
