"""A `file:` URL names a local path on every system, and never a network share."""

import pytest

from hearth.cli.page_commands import _file_url_path


def test_windows_drive_paths_lose_the_leading_slash() -> None:
    assert _file_url_path("/C:/pages/x%20y.md", windows=True) == "C:\\pages\\x y.md"
    assert _file_url_path("/c|/a.md", windows=True) == "C:\\a.md"
    assert _file_url_path("/pages/x.md", windows=True) == "\\pages\\x.md"


def test_a_colon_after_the_drive_is_refused_on_windows() -> None:
    with pytest.raises(ValueError, match="Not a path"):
        _file_url_path("/C:/a.md:hidden", windows=True)


def test_a_network_share_is_refused_on_windows() -> None:
    with pytest.raises(ValueError, match="Remote file authorities"):
        _file_url_path("//server/share/x.md", windows=True)


def test_other_systems_keep_the_path_as_written() -> None:
    assert _file_url_path("/srv/x%20y.md", windows=False) == "/srv/x y.md"
