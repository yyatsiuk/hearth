"""Kept recovery state is isolated, bounded and single-writer."""

import json

from hearth.config import paths
from hearth.engine.browser_recovery import profiles
from hearth.engine.browser_recovery.browser import reset_profiles
from hearth.engine.browser_recovery.profiles import acquire_profile, profile_key, prune_profile


def test_profile_identity_separates_host_route_and_browser():
    base = profile_key("example.com", "direct", "chrome-1")
    assert base == profile_key("example.com", "direct", "chrome-1")
    assert (
        len(
            {
                base,
                profile_key("other.example.com", "direct", "chrome-1"),
                profile_key("example.com", "proxy-a", "chrome-1"),
                profile_key("example.com", "direct", "chrome-2"),
            }
        )
        == 4
    )


def test_same_profile_has_one_writer_and_lock_file_survives(tmp_path):
    key = profile_key("example.com", "direct", "chrome-1")
    with acquire_profile(tmp_path, key) as first:
        assert first.kind == "kept_new"
        first.prepare()
        with acquire_profile(tmp_path, key) as second:
            assert second.kind == "fresh_busy" and second.path != first.path
            disposable = second.path
        assert not disposable.exists()
        kept = first.path
        first.accepted = True
        first.finish()
    with acquire_profile(tmp_path, key) as again:
        again.prepare()
        assert again.path == kept and again.kind == "warm"
    assert list(tmp_path.glob("*.lock"))
    assert kept.stat().st_mode & 0o777 == 0o700


def test_pruning_keeps_only_cookie_store_and_owned_metadata(tmp_path):
    for name in (
        "Default/Cookies",
        "Default/Cookies-wal",
        "Default/Network/Cookies",
        "Default/Service Worker/state",
        "Default/Cache/body",
        "Local State",
        "DevToolsActivePort",
        "SingletonLock",
        "hearth-profile.json",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    external = tmp_path.parent / "external"
    external.write_text("leave alone")
    (tmp_path / "Default" / "Cookies-shm").symlink_to(external)
    assert prune_profile(tmp_path)
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()) == [
        "Default/Cookies",
        "Default/Cookies-wal",
        "Default/Network/Cookies",
        "hearth-profile.json",
    ]
    assert external.read_text() == "leave alone"


def test_expiry_and_capacity_fall_back_without_deleting_busy_state(tmp_path):
    with acquire_profile(tmp_path, "a" * 64) as first:
        first.prepare()
        metadata = first.path / "hearth-profile.json"
        record = json.loads(metadata.read_text())
        record["created"] = 0
        metadata.write_text(json.dumps(record))
    with acquire_profile(tmp_path, "a" * 64) as expired:
        expired.prepare()
        assert expired.kind == "kept_new"
        assert json.loads(metadata.read_text())["created"] > 0
        with acquire_profile(tmp_path, "b" * 64, limit=1) as full:
            assert full.kind == "fresh_capacity"


def test_cookie_symlink_and_oversized_store_are_not_retained(tmp_path):
    with acquire_profile(tmp_path, "c" * 64) as lease:
        lease.prepare()
        cookie = lease.path / "Default" / "Cookies"
        cookie.parent.mkdir()
        cookie.write_bytes(b"x" * 101)
        assert not prune_profile(lease.path, max_bytes=100)


def test_unaccepted_crash_state_starts_fresh(tmp_path):
    with acquire_profile(tmp_path, "d" * 64) as crashed:
        crashed.prepare()
    with acquire_profile(tmp_path, "d" * 64) as next_read:
        next_read.prepare()
        assert next_read.kind == "kept_new"


def test_failed_prune_invalidates_state_without_failing_the_completed_read(tmp_path, monkeypatch):
    with acquire_profile(tmp_path, "e" * 64) as lease:
        lease.prepare()
        lease.accepted = True
        with monkeypatch.context() as patch:

            def fail(*args, **kwargs):
                raise OSError("synthetic cleanup failure")

            patch.setattr(profiles, "prune_profile", fail)
            lease.finish()
        assert not json.loads((lease.path / "hearth-profile.json").read_text()).get("accepted")
    with acquire_profile(tmp_path, "e" * 64) as next_read:
        next_read.prepare()
        assert next_read.kind == "kept_new"


def test_partial_discard_invalidates_before_removing_files(tmp_path, monkeypatch):
    with acquire_profile(tmp_path, "f" * 64) as lease:
        lease.prepare()
        lease.accepted = True
        lease.finish()
        with monkeypatch.context() as patch:

            def fail(*args, **kwargs):
                raise OSError("synthetic directory failure")

            patch.setattr(profiles.shutil, "rmtree", fail)
            assert not lease.discard()
        assert not (lease.path / "hearth-profile.json").exists()
    with acquire_profile(tmp_path, "f" * 64) as next_read:
        next_read.prepare()
        assert next_read.kind == "kept_new"


async def test_expired_idle_capacity_is_reclaimed_but_busy_state_is_kept():
    root = paths().chrome_profiles
    with acquire_profile(root, "a" * 64) as idle:
        idle.prepare()
        idle.created = 0
        idle.accepted = True
        idle.finish()
    with acquire_profile(root, "b" * 64) as busy:
        busy.prepare()
        assert await reset_profiles(expired_only=True) == (1, 1)
        assert not idle.path.exists() and busy.path.exists()
        with acquire_profile(root, "c" * 64, limit=2) as replacement:
            assert replacement.kind == "kept_new"


def test_disappearing_child_retries_the_remaining_directory(tmp_path, monkeypatch):
    with acquire_profile(tmp_path, "a" * 64) as lease:
        lease.prepare()
        remove = profiles.shutil.rmtree
        calls = 0

        def raced(path):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise FileNotFoundError("A transient child disappeared")
            remove(path)

        with monkeypatch.context() as patch:
            patch.setattr(profiles.shutil, "rmtree", raced)
            assert lease.discard()
            assert calls == 2 and not lease.path.exists()
