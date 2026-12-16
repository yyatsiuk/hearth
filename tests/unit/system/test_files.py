import errno
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from hearth.system import directories, files
from hearth.system.directories import Directory, PathDirectory, open_directory
from tests.support.platform import WINDOWS


def _link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:  # Windows without developer mode
        pytest.skip(f"cannot create a symbolic link here: {exc}")


def test_open_refuses_a_link_and_leaves_its_target_alone(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_bytes(b"kept")
    _link(tmp_path / "link", target)
    with pytest.raises(OSError) as refused:
        files.open_nofollow(tmp_path / "link", os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    assert refused.value.errno == errno.ELOOP
    assert target.read_bytes() == b"kept"


@pytest.fixture(params=["native", "by path"])
def opened(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows has the second form only; both make the same promises.
    if request.param == "by path":
        monkeypatch.setattr(directories, "_opened", PathDirectory)


@pytest.mark.usefixtures("opened")
def test_a_directory_creates_replaces_and_removes_its_files(tmp_path: Path) -> None:
    with open_directory(tmp_path, "a", "b", create=True) as folder:
        os.close(folder.open("new", os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        os.close(folder.open("old", os.O_WRONLY | os.O_CREAT))
        folder.replace("new", "old")
        assert folder.names() == ["old"]
        folder.unlink("old")
        assert folder.names() == []
    assert (tmp_path / "a/b").is_dir()


@pytest.mark.usefixtures("opened")
@pytest.mark.parametrize(
    "use",
    [
        lambda folder: folder.enter("link"),
        lambda folder: folder.enter("link", create=True),
        lambda folder: folder.open("link", os.O_RDONLY),
    ],
)
def test_a_directory_refuses_links_below_it(tmp_path: Path, use: Callable[[Directory], object]):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "root").mkdir()
    _link(tmp_path / "root/link", tmp_path / "elsewhere")
    with open_directory(tmp_path / "root") as folder, pytest.raises(OSError) as refused:
        use(folder)
    assert refused.value.errno in (errno.ELOOP, errno.ENOTDIR)


@pytest.mark.usefixtures("opened")
def test_a_missing_folder_is_not_created_by_reading(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError), open_directory(tmp_path, "missing"):
        pytest.fail("entered a folder that does not exist")
    assert not (tmp_path / "missing").exists()


def test_a_held_file_is_waited_for_on_windows_only(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = []

    def held() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError("in use")
        return "done"

    monkeypatch.setattr(files.sys, "platform", "win32")
    assert files.patiently(held) == "done"
    attempts.clear()
    monkeypatch.setattr(files.sys, "platform", "darwin")
    with pytest.raises(PermissionError):
        files.patiently(held)
    assert len(attempts) == 1


def test_a_file_held_past_the_limit_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def held() -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(files.sys, "platform", "win32")
    with pytest.raises(PermissionError):
        files.patiently(held, held_s=0.05)


def test_the_short_spelling_names_the_same_folder(tmp_path: Path) -> None:
    folder = tmp_path / "a folder with a long name"
    folder.mkdir()
    short = files.short_path(str(folder))
    assert Path(short).samefile(folder)
    assert len(Path(short).parts) == len(folder.parts)
    assert WINDOWS or short == str(folder)
    missing = str(tmp_path / "missing folder")
    assert files.short_path(missing) == missing


def test_a_private_folder_in_a_windows_profile_inherits_its_access_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Mode 0700 names the owner there, which is a group for a folder made in an elevated
    # terminal: the same person could not open it from an ordinary one.
    monkeypatch.setattr(files.Path, "home", lambda: tmp_path / "me")
    monkeypatch.setattr(files.sys, "platform", "linux")
    assert files.private_mode(tmp_path / "me" / ".hearth") == 0o700
    monkeypatch.setattr(files.sys, "platform", "win32")
    assert files.private_mode(tmp_path / "me" / ".hearth") == 0o777
    assert files.private_mode(tmp_path / "shared" / "hearth") == 0o700
