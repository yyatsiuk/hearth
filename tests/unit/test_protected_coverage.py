"""Any-site mode: `www.`/`app.` entries cover their domain; private hosts are never read."""

import pytest

from hearth.config.connected_browser.protected import AnySiteSettings

ANY = AnySiteSettings(enabled=True)


@pytest.mark.parametrize(
    "host",
    [
        "www.dropbox.com",
        "dropbox.com",
        "paper.dropbox.com",
        "www.sofi.com",
        "sofi.com",
        "app.sofi.com",
        "www.onemedical.com",
        "onemedical.com",
        "app.mercury.com",
        "mercury.com",
        "app.gusto.com",
        "gusto.com",
    ],
)
def test_product_hosts_cover_their_whole_domain(host: str) -> None:
    assert ANY.protected(host)


@pytest.mark.parametrize(
    "host",
    [
        "dashboard.stripe.com",  # a narrow entry stays narrow: stripe.com itself is public
        "dropbox.com.evil.example",
        "notdropbox.com",
        "example.org",
        "docs.python.org",
    ],
)
def test_narrow_entries_and_lookalikes_are_not_widened(host: str) -> None:
    assert host == "dashboard.stripe.com" or not ANY.protected(host)
    assert not ANY.protected("stripe.com")
    assert not ANY.protected(host.replace("dashboard.stripe.com", "stripe.com"))


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.1",
        "0177.0.0.1",
        "2130706433",
        "0x7f000001",
        "::1",
        "10.0.0.8",
        "172.16.5.4",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "fd12:3456::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "0.0.0.0",
        "localhost",
        "app.localhost",
        "printer.local",
        "wiki.internal",
        "localhost.localdomain",
        "fe80::1%25eth0",
        "fe80::1%eth0",
        "fe80::abcd%en0",
    ],
)
def test_private_network_hosts_are_never_read_in_any_site_mode(host: str) -> None:
    assert ANY.protected(host)


@pytest.mark.parametrize(
    "host", ["LOCALHOST.", "Printer.Local.", "127.0.0.1.", "WIKI.INTERNAL.", "App.LocalHost."]
)
def test_case_and_a_trailing_dot_do_not_open_a_private_host(host: str) -> None:
    assert host.endswith(".") and ANY.protected(host)


@pytest.mark.parametrize(
    "host", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111", "example.com"]
)
def test_public_hosts_stay_readable(host: str) -> None:
    assert not ANY.protected(host)


def test_private_hosts_open_only_by_an_exact_grant() -> None:
    granted = AnySiteSettings(enabled=True, allow_protected=("10.1.2.3",))
    assert not granted.protected("10.1.2.3")
    assert granted.protected("10.1.2.4") and granted.protected("127.0.0.1")
    # Turning the curated list off does not open the private network.
    assert AnySiteSettings(enabled=True, protect_builtin=False).protected("192.168.0.1")
