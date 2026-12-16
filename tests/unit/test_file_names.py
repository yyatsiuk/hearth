"""Names made from page and host text must be valid folder and file names on Windows."""

from pathlib import Path

import pytest

from hearth.text import file_names
from hearth.text.file_names import fit, windows_name


@pytest.mark.parametrize(
    "name",
    [
        "docs.python.org",
        "intro--20260101-000000",
        "001-docs-latest-a.md",
        "index",
        "例え.jp",
        ".hidden",
        "a b",
        "console",
        "com10",
        "com",
        "nul-x",
        "aux2",
        "root--20260101-000000",
    ],
)
def test_names_that_are_valid_stay_the_same(name: str) -> None:
    assert windows_name(name) == name


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("::1", "__1"),
        ("a<b>c", "a_b_c"),
        ('say"hi"', "say_hi_"),
        ("a/b\\c|d?e*f", "a_b_c_d_e_f"),
        ("line\nbreak\x1f", "line_break_"),
        ("example.com.", "example.com"),
        ("trailing ", "trailing"),
        ("both. . ", "both"),
        (".", "_"),
        ("..", "_"),
        ("", "_"),
    ],
)
def test_characters_windows_refuses_are_replaced(name: str, expected: str) -> None:
    assert windows_name(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("con", "con_"),
        ("CON", "CON_"),
        ("con.md", "con_.md"),
        ("nul", "nul_"),
        ("Aux.v2--20260101-000000", "Aux_.v2--20260101-000000"),
        ("prn.tar.gz", "prn_.tar.gz"),
        ("com1", "com1_"),
        ("LPT9.txt", "LPT9_.txt"),
        ("com0", "com0_"),
        ("COM\u00b9", "COM\u00b9_"),
        ("conin$", "conin$_"),
        ("con .md", "con _.md"),
    ],
)
def test_reserved_device_names_count_with_any_extension(name: str, expected: str) -> None:
    assert windows_name(name) == expected


def test_a_name_is_the_same_on_every_system(monkeypatch: pytest.MonkeyPatch) -> None:
    before = [windows_name(name) for name in ("::1", "con.md", "plain")]
    monkeypatch.setattr(file_names.sys, "platform", "win32")
    assert [windows_name(name) for name in ("::1", "con.md", "plain")] == before


def test_fit_leaves_the_name_alone_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_names.sys, "platform", "linux")
    assert fit("x" * 400, Path("/library"), 3) == "x" * 400


def test_fit_cuts_a_name_to_the_260_character_limit_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_names.sys, "platform", "win32")
    folder = "C:\\" + "d" * 100
    name = fit("x" * 400, folder, 3)
    assert len(folder) + 1 + len(name) + len(".md") == 259
    assert fit("short", folder, 3) == "short"
    assert fit("x" * 400, "C:\\" + "d" * 400, 3) == "x"
