import json
from pathlib import Path

from hearth.library.lockfiles import Dependency, docs_from_registry, project_dependencies


def test_direct_dependencies_come_from_each_ecosystems_lockfile(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text(
        """
[[package]]
name = "app"
version = "0.1.0"
source = { editable = "." }
dependencies = [{ name = "httpx" }]
[package.dev-dependencies]
dev = [{ name = "pytest" }]

[[package]]
name = "httpx"
version = "0.28.1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "pytest"
version = "9.2.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "anyio"
version = "4.0.0"
source = { registry = "https://pypi.org/simple" }
""",
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"react": "^19"}}), encoding="utf-8"
    )
    (tmp_path / "package-lock.json").write_text(
        json.dumps({"packages": {"node_modules/react": {"version": "19.3.0"}}}), encoding="utf-8"
    )
    (tmp_path / "Cargo.toml").write_text('[dependencies]\ntokio = "1"\n', encoding="utf-8")
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname = "tokio"\nversion = "1.48.0"\n', encoding="utf-8"
    )
    (tmp_path / "go.mod").write_text(
        "module x\nrequire (\n\tgithub.com/a/b v1.2.3\n\tgithub.com/c/d v0.1.0 // indirect\n)\n",
        encoding="utf-8",
    )
    assert project_dependencies(tmp_path) == [
        Dependency("pypi", "httpx", "0.28.1"),
        Dependency("pypi", "pytest", "9.2.0"),  # anyio is transitive
        Dependency("npm", "react", "19.3.0"),
        Dependency("crates", "tokio", "1.48.0"),
        Dependency("go", "github.com/a/b", "v1.2.3"),  # indirect requirements are skipped
    ]


def test_read_the_docs_roots_are_pinned_with_an_unpinned_fallback() -> None:
    dependency = Dependency("pypi", "mypy", "2.4.1")
    payload = {
        "info": {"project_urls": {"Documentation": "https://mypy.readthedocs.io/en/stable/"}}
    }
    assert docs_from_registry(dependency, payload) == [
        ("https://mypy.readthedocs.io/en/2.4.1/", True),
        ("https://mypy.readthedocs.io/en/v2.4.1/", True),
        ("https://mypy.readthedocs.io/en/stable/", False),
    ]
    homepage = {"info": {"project_urls": {"Homepage": "https://www.python-httpx.org"}}}
    assert docs_from_registry(Dependency("pypi", "httpx", "0.28.1"), homepage) == [
        ("https://www.python-httpx.org", False)
    ]
