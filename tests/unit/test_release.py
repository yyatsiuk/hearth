"""What rust/release.py puts together, with a made-up library: no compiler, no network."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

RUST = Path(__file__).resolve().parents[2] / "rust"
INFO = "hearth_reader-1.2.3.dist-info"
TARGET = "x86_64-unknown-linux-gnu"


@pytest.fixture
def rust(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(RUST))
    for name in ("wheel", "release"):
        monkeypatch.delitem(sys.modules, name, raising=False)


def packed(folder: Path, library: bytes) -> Path:
    import wheel  # noqa: PLC0415 - found through the fixture

    plain = folder / "hearth_reader-1.2.3-py3-none-any.whl"
    meta = (
        "Metadata-Version: 2.4\nName: hearth-reader\nVersion: 1.2.3\n"
        "License-Expression: Apache-2.0\nLicense-File: LICENSE\nLicense-File: NOTICE\n"
    )
    with zipfile.ZipFile(plain, "w") as held:
        held.writestr("hearth/__init__.py", "")
        held.writestr(f"{INFO}/licenses/LICENSE", "a licence")
        held.writestr(f"{INFO}/licenses/NOTICE", "a notice")
        held.writestr(f"{INFO}/METADATA", meta)
        held.writestr(
            f"{INFO}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        held.writestr(f"{INFO}/RECORD", "")
    made: Path = wheel.pack(plain, TARGET, library, folder)
    return made


ELF = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00\x3e\x00"


def test_a_wheel_for_a_system_holds_the_library_beside_its_module(
    rust: None, tmp_path: Path
) -> None:
    import release  # noqa: PLC0415 - found through the fixture

    made = packed(tmp_path, ELF)

    release.check_file(made, "1.2.3", TARGET)
    with zipfile.ZipFile(made) as held:
        assert held.read("hearth/engine/libhearth_core.so") == ELF
        assert "manylinux_2_17_x86_64" in held.read(f"{INFO}/WHEEL").decode()


@pytest.mark.parametrize(
    ("library", "why"),
    [
        (ELF + str(Path.home()).encode(), "holds"),
        (ELF.replace(b"\x3e\x00", b"\xb7\x00"), "another system"),
    ],
)
def test_a_wheel_with_a_private_path_or_a_foreign_library_is_refused(
    rust: None, tmp_path: Path, library: bytes, why: str
) -> None:
    import release  # noqa: PLC0415 - found through the fixture

    with pytest.raises(SystemExit, match=why):
        release.check_file(packed(tmp_path, library), "1.2.3", TARGET)


def test_the_readme_shown_by_pypi_links_to_the_repository(rust: None) -> None:
    import release  # noqa: PLC0415 - found through the fixture

    text = '[a](docs/A.md#b) [c](#c) [d](https://d.example) <img src="assets/e.svg">'

    assert release.full_links(text, "1.2.3") == (
        f"[a]({release.REPOSITORY}/blob/v1.2.3/docs/A.md#b) [c](#c) [d](https://d.example) "
        f'<img src="{release.RAW}/v1.2.3/assets/e.svg">'
    )
