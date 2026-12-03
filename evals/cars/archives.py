"""Prepare the official binary route using a bounded local scratch copy."""

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, cast
from zipfile import ZipFile

from hearth.models import BlockInfo, Document
from hearth.offers.cars.contracts import CarQuery

_MAX_BINARY = 8 * 1024 * 1024
_REPOSITORY = Path(__file__).resolve().parents[2]
_CASES = (
    ("EA24002", "20240415", "", "Inadvertent Automatic Emergency Braking"),
    ("PE22003", "20220221", "20240418", "Inadvertent Automatic Emergency Braking"),
    ("PE22011", "20221128", "20240722", "Rear Differential Seizure"),
)


class Prepare(Protocol):
    def __call__(self, q: CarQuery, doc: Document, *, out_root: Path) -> Document: ...


def _synthetic_zip(path: Path) -> None:
    rows = [
        "\t".join((action, "HONDA", "CR-V", "2019", "", "", opened, closed, "", subject, ""))
        for action, opened, closed, subject in _CASES
    ]
    # This irrelevant model-year row must not populate the requested vehicle.
    rows.append(
        "\t".join(
            (
                "PE17001",
                "HONDA",
                "CR-V",
                "2018",
                "",
                "",
                "20170601",
                "",
                "",
                "Synthetic 2018 case",
                "",
            )
        )
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("FLAT_INV.txt", "\n".join(rows))


def _capture_zip(original: Path) -> Callable[[Path], None]:
    def save(destination: Path) -> None:
        if not original.is_file():
            raise ValueError("Authorized inv_data.zip capture is missing")
        with original.open("rb") as handle:
            data = handle.read(_MAX_BINARY + 1)
        if len(data) > _MAX_BINARY:
            raise ValueError("Authorized archive capture exceeds the compressed byte ceiling")
        destination.write_bytes(data)

    return save


def prepare_archive(q: CarQuery, doc: Document, captures: Path | None) -> Document:
    if captures is not None and (
        doc.status != "unsupported" or not doc.block or doc.block.kind != "binary"
    ):
        raise ValueError("Authorized archive capture lacks the original binary response metadata")
    module = import_module("hearth.offers.cars.official.investigations")
    prepare = cast(Prepare, module.prepare_investigations)
    save = _synthetic_zip if captures is None else _capture_zip(captures / "inv_data.zip")
    scratch = _REPOSITORY / ".venv"
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="cars-eval-", dir=scratch) as directory:
        root = Path(directory).resolve() / "output"
        root.mkdir()
        path = root / "inv_data.zip"
        save(path)
        if captures is None:
            doc = doc.model_copy(
                update={
                    "status": "unsupported",
                    "block": BlockInfo(kind="binary", evidence="", suggestion=""),
                }
            )
        binary = doc.model_copy(update={"saved_path": str(path)})
        return prepare(q, binary, out_root=root)
