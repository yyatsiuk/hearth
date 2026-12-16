"""Check the export boundary and detect a tracked file omitted from an archive."""

from importlib import import_module
from pathlib import Path

import pytest

from tests.support.platform import needs_symlinks

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@needs_symlinks
def test_destination_rejects_existing_names_and_a_link_into_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    destination = import_module("public_snapshot").destination
    link = tmp_path / "link"
    link.symlink_to(SCRIPTS, target_is_directory=True)
    with pytest.raises(ValueError, match="outside the repository"):
        destination(link / "output")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="already exists"):
        destination(dangling)
    assert destination(tmp_path / "fresh") == (tmp_path / "fresh").resolve()


def test_whole_tree_preserves_files_marked_export_ignore_or_subst(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    snapshot = import_module("public_snapshot")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(snapshot, "REPO", repo)
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)
    snapshot.git("init", "--quiet")
    (repo / ".gitattributes").write_text(
        "offers.py export-ignore\nREADME.md export-subst\n", encoding="utf-8"
    )
    (repo / "offers.py").write_text("# public", encoding="utf-8")
    (repo / "README.md").write_text("$Format:%H$", encoding="utf-8")
    snapshot.git("add", "--", ".gitattributes", "offers.py", "README.md")
    snapshot.git(
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "Fixture",
    )
    commit = snapshot.git("rev-parse", "HEAD").decode().strip()
    tree = tmp_path / "export"
    snapshot.archive(commit, tree)
    snapshot.describe(tree, commit)
    assert (tree / "README.md").read_text(encoding="utf-8") == "$Format:%H$"
    assert (tree / "offers.py").read_text(encoding="utf-8") == "# public"
    (tree / "offers.py").unlink()
    with pytest.raises(ValueError, match=r"offers\.py"):
        snapshot.describe(tree, commit)
