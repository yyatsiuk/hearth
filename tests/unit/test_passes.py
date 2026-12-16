"""The pass store: what is kept, for how long, where it is sent, and that values never leak."""

import json
import logging
import multiprocessing
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from hearth.engine.browser.passes import (
    SESSION_LIFETIME_S,
    PassStore,
    StoredCookie,
    domain_match,
    pass_expiry,
    site_cookies,
    site_of,
)
from tests.support.platform import posix_modes

SECRET = "s3cr3t-clearance-value"
NOW = 1_800_000_000.0


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def browser_cookie(name: str = "cf_clearance", **fields: Any) -> dict[str, Any]:
    """A cookie in the shape Playwright's BrowserContext.cookies returns."""
    return {
        "name": name,
        "value": SECRET,
        "domain": ".example.com",
        "path": "/",
        "expires": NOW + 1800,
        "httpOnly": True,
        "secure": True,
        "sameSite": "None",
    } | fields


def stored(name: str = "cf_clearance", **fields: Any) -> StoredCookie:
    cookie = StoredCookie.from_browser(browser_cookie(name, **fields))
    assert cookie is not None
    return cookie


def store_at(tmp_path: Path, clock: Clock | None = None) -> PassStore:
    return PassStore(tmp_path / "passes.json", clock=clock or Clock())


@posix_modes
def test_save_writes_a_private_file_and_lists_the_pass(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    made = store.save("www.example.com", ["www.example.com"], [stored()])
    info = (tmp_path / "passes.json").stat()
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert made.expires == NOW + 1800  # the check cookie decides
    assert store.list() == (made,)
    # The atomic write leaves no temporary file behind.
    assert not list(tmp_path.glob(".passes-*"))


def test_cookie_values_are_never_in_a_repr_or_a_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    store = store_at(tmp_path)
    made = store.save("example.com", [], [stored()])
    store.refresh(made, [browser_cookie(value=SECRET + "-rotated")])
    (tmp_path / "passes.json").write_text(
        '{"version": 1, "passes": [{"site": "' + SECRET + '"}]}', encoding="utf-8"
    )
    assert store.list() == ()  # invalid, so nothing is used
    text = caplog.text + repr(made) + repr(made.cookies) + repr(store)
    assert SECRET not in text
    assert "invalid" in caplog.text


def test_expiry_prefers_the_check_cookie_then_persistent_then_a_session_day() -> None:
    check = stored(expires=NOW + 1800)
    other = stored("prefs", expires=NOW + 86_400 * 30)
    session = stored("sid", expires=-1)
    assert pass_expiry([other, check, session], NOW) == NOW + 1800
    assert pass_expiry([other, session], NOW) == NOW + 86_400 * 30
    assert pass_expiry([session], NOW) == NOW + SESSION_LIFETIME_S


def test_an_expired_pass_and_expired_cookies_are_dropped(tmp_path: Path) -> None:
    clock = Clock()
    store = store_at(tmp_path, clock)
    store.save("example.com", [], [stored(expires=NOW + 60), stored("sid", expires=NOW + 10)])
    clock.now = NOW + 30
    (kept,) = store.list()
    assert [c.name for c in kept.cookies] == ["cf_clearance"]
    clock.now = NOW + 61
    assert store.list() == ()


def test_refresh_replaces_cookies_with_what_the_site_left(tmp_path: Path) -> None:
    clock = Clock()
    store = store_at(tmp_path, clock)
    made = store.save("example.com", [], [stored(), stored("old")])
    clock.now = NOW + 5
    rotated = browser_cookie(value="new", expires=NOW + 3600)
    third_party = browser_cookie("tracker", domain=".ads.example.net")
    updated = store.refresh(made, [rotated, third_party])
    assert updated is not None
    assert [(c.name, c.value) for c in updated.cookies] == [("cf_clearance", "new")]
    assert updated.expires == NOW + 3600 and updated.last_used == NOW + 5
    assert store.list() == (updated,)


def test_refresh_without_cookies_removes_the_pass(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    made = store.save("example.com", [], [stored()])
    assert store.refresh(made, []) is None
    assert store.list() == ()


def test_refresh_does_not_revive_a_removed_pass(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    made = store.save("example.com", [], [stored()])
    assert store.remove("example.com", made.created)
    assert store.refresh(made, [browser_cookie()]) is None
    assert store.list() == ()


def test_an_unchanged_refresh_records_use_at_most_once_a_minute(tmp_path: Path) -> None:
    clock = Clock()
    store = store_at(tmp_path, clock)
    made = store.save("example.com", [], [stored()])
    first = store.refresh(made, [browser_cookie()])
    stamp = (tmp_path / "passes.json").stat().st_mtime_ns
    clock.now = NOW + 30
    assert store.refresh(made, [browser_cookie()]) == first
    assert (tmp_path / "passes.json").stat().st_mtime_ns == stamp
    clock.now = NOW + 90
    later = store.refresh(made, [browser_cookie()])
    assert later is not None and later.last_used == NOW + 90


def test_forget_by_site_or_url_and_forget_all(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    store.save("example.com", [], [stored()])
    store.save("other.org", [], [stored(domain="other.org")])
    store.save("third.net", [], [stored(domain="third.net")])
    assert store.forget("https://www.example.com/page") == ("example.com",)
    assert store.forget("nothing.test") == ()
    assert store.forget("other.org") == ("other.org",)
    assert store.forget_all() == 1
    assert store.list() == ()


def test_a_failed_write_leaves_the_previous_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_at(tmp_path)
    store.save("example.com", [], [stored()])
    before = (tmp_path / "passes.json").read_bytes()

    def broken(source: object, target: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError, match="disk full"):
        store.save("other.org", [], [stored(domain="other.org")])
    assert (tmp_path / "passes.json").read_bytes() == before
    assert not list(tmp_path.glob(".passes-*"))


def _save_many(path: str, prefix: str) -> None:
    store = PassStore(Path(path))
    for index in range(15):
        site = f"{prefix}{index}.example"
        cookie = StoredCookie("cf_clearance", "v", site, expires=4_000_000_000.0)
        store.save(site, [], [cookie])


def test_two_processes_saving_at_once_lose_nothing(tmp_path: Path) -> None:
    path = str(tmp_path / "passes.json")
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_save_many, args=(path, p)) for p in ("a", "b")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert worker.exitcode == 0
    assert len(PassStore(Path(path)).list()) == 30
    assert json.loads(Path(path).read_text(encoding="utf-8"))["version"] == 1


def test_site_matching_follows_cookie_domain_rules() -> None:
    assert domain_match("www.example.com", ".example.com")
    assert domain_match("example.com", "example.com")
    assert not domain_match("badexample.com", "example.com")
    assert not domain_match("example.com", "www.example.com")
    assert not domain_match("10.0.0.1", "0.0.1")  # IPs match only exactly
    assert site_of("https://WWW.Example.com./a?b") == "www.example.com"
    assert site_of("example.com/path") == "example.com"


def test_a_pass_applies_to_its_hosts_and_cookie_domains(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    made = store.save("www.example.com", [], [stored(domain=".example.com")])
    assert made.applies_to("api.example.com")
    assert made.applies_to("example.com")
    assert not made.applies_to("example.org")
    assert made.sent_to("docs.example.com")
    assert store.for_host("example.org") == ()


def test_a_partitioned_cookie_is_kept_with_its_partition() -> None:
    # Cloudflare sets cf_clearance as "SameSite=None; Secure; Partitioned" (its cookie
    # reference). The first version dropped partitioned cookies, so a pass never held the
    # clearance and every unlock failed in the reader.
    raw = browser_cookie(
        "cf_clearance", partitionKey="https://example.com", _crHasCrossSiteAncestor=False
    )
    (kept,) = site_cookies([raw], ["www.example.com"], NOW)
    assert kept.partition_key == "https://example.com"
    # Both halves of Chrome's partition key go back: with the site alone a fresh context
    # stored the cookie and never sent it (checked in real Chrome).
    back = kept.to_browser()
    assert back["partitionKey"] == "https://example.com"
    assert back["_crHasCrossSiteAncestor"] is False
    assert StoredCookie.from_json(kept.to_json()) == kept
    # The same cookie under another partition is another cookie.
    other = browser_cookie("cf_clearance", partitionKey="https://embedder.example")
    assert len(site_cookies([raw, other], ["www.example.com"], NOW)) == 2
    # An ordinary cookie carries no partition key back to the browser.
    assert (
        "partitionKey"
        not in site_cookies([browser_cookie()], ["www.example.com"], NOW)[0].to_browser()
    )


def test_site_cookies_keep_first_party_and_skip_expired() -> None:
    cookies = [
        browser_cookie(),
        browser_cookie("chip", partitionKey="https://example.com"),
        browser_cookie("gone", expires=NOW - 1),
        browser_cookie("cdn", domain="challenges.cloudflare.com"),
        browser_cookie("host_only", domain="www.example.com"),
        {"name": "broken", "value": None, "domain": ".example.com"},
    ]
    kept = site_cookies(cookies, ["www.example.com"], NOW)
    assert sorted(c.name for c in kept) == ["cf_clearance", "chip", "host_only"]


def test_pass_log_rows_do_not_trust_stored_site_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = store_at(tmp_path)
    site = "/private/owner/pass"
    with caplog.at_level(logging.INFO, logger="hearth.engine.browser.passes"):
        item = store.save(site, ["example.test"], [stored()])
        assert store.refresh(item, []) is None
        item = store.save(site, ["example.test"], [stored()])
        assert store.remove(item.site)
    assert [(r.msg["event"], r.msg["site"]) for r in caplog.records] == [
        ("saved", ""),
        ("emptied", ""),
        ("saved", ""),
        ("removed", ""),
    ]
