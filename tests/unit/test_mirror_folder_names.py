"""Folders and files that hearth names from a URL are valid on Windows and unchanged elsewhere."""

import os
from pathlib import Path

import pytest

from hearth.crawl.walk import page_filename
from hearth.library import index as library_index
from hearth.library import layout
from hearth.library.layout import generation_dir
from hearth.text import file_names


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(layout.time, "strftime", lambda _: "20260101-000000")


def test_an_ordinary_site_keeps_the_folder_it_always_had() -> None:
    folder = generation_dir(Path("lib"), "https://docs.python.org/3/library/asyncio.html")
    assert folder == Path("lib/docs/docs.python.org/3-library-asyncio--20260101-000000")
    assert generation_dir(Path("lib"), "https://example.com/") == Path(
        "lib/docs/example.com/root--20260101-000000"
    )


@pytest.mark.parametrize(
    ("url", "folder"),
    [
        ("http://[::1]:8000/docs/", "lib/docs/__1/docs--20260101-000000"),
        ("http://example.com./a", "lib/docs/example.com/a--20260101-000000"),
        ("http://nul/docs", "lib/docs/nul_/docs--20260101-000000"),
        ("https://example.com/aux.v2/x", "lib/docs/example.com/aux_.v2-x--20260101-000000"),
    ],
)
def test_hosts_and_paths_windows_refuses_get_a_valid_folder(
    url: str, folder: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_names.sys, "platform", "win32")
    assert generation_dir(Path("lib"), url) == Path(folder)


def test_a_mirror_with_an_open_page_stays_whole_until_a_later_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def in_use(*_: object) -> None:
        raise PermissionError("in use")

    for stamp in ("20260101-000000", "20260102-000000"):
        folder = tmp_path / "docs/example.com" / f"docs--{stamp}"
        layout.write_meta(folder, "https://example.com/docs", 10, 2)
        (folder / "index.json").write_text('{"done": true}', encoding="utf-8")
    old = tmp_path / "docs/example.com/docs--20260101-000000"
    with monkeypatch.context() as windows:
        windows.setattr(layout.sys, "platform", "win32")
        windows.setattr(layout, "replace", in_use)
        assert layout.prune(tmp_path) == []
        assert sorted(p.name for p in old.iterdir()) == ["index.json", "mirror.json"]
        windows.setattr(layout, "replace", os.replace)
        assert [m.directory for m in layout.prune(tmp_path)] == [old]
        assert [p.name for p in old.parent.iterdir()] == ["docs--20260102-000000"]


def test_a_long_name_is_cut_on_windows_so_pages_fit_below_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/" + "a" * 300
    assert len(generation_dir(Path("lib"), url).name) == 100 + len("--20260101-000000")
    monkeypatch.setattr(file_names.sys, "platform", "win32")
    library = Path("C:\\") / ("l" * 80)
    folder = generation_dir(library, url)
    assert len(str(folder)) + 1 + 87 <= file_names.MAX_PATH
    assert folder.name.endswith("--20260101-000000")


def test_page_files_keep_their_names_except_where_windows_has_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/" + "a" * 200
    assert page_filename(3, url) == f"003-{'a' * 80}.md"
    assert page_filename(3, url, Path("/tmp/out")) == f"003-{'a' * 80}.md"
    assert page_filename(1, "https://example.com/") == "001-index.md"
    monkeypatch.setattr(file_names.sys, "platform", "win32")
    folder = Path("C:\\") / ("d" * 200)
    name = page_filename(3, url, folder)
    assert len(str(folder)) + 1 + len(name) == file_names.MAX_PATH
    assert name.startswith("003-a") and name.endswith("a.md")


def test_the_site_filter_of_a_search_uses_the_system_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []

    class Spy:
        def execute(self, sql: str, params: tuple[object, ...] = ()) -> "Spy":
            seen.append(params)
            return self

        def fetchall(self) -> list[object]:
            return []

        def fetchone(self) -> None:
            return None

        def executemany(self, *_: object) -> None: ...

    monkeypatch.setattr(library_index.os, "sep", "\\")
    monkeypatch.setattr(library_index.LibraryIndex, "refresh", lambda *_: 0)
    from contextlib import contextmanager  # noqa: PLC0415

    @contextmanager
    def connect(_: object):  # type: ignore[no-untyped-def]
        yield Spy()

    monkeypatch.setattr(library_index.LibraryIndex, "_connect", connect)
    library_index.LibraryIndex(tmp_path).search("asyncio", [], site="docs.python.org")
    assert any(
        "%\\docs\\docs.python.org\\%" in params for params in seen if isinstance(params, tuple)
    )
