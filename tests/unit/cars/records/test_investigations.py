import hashlib
import io
import struct
import threading
import zlib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from tests.support.platform import needs_symlinks

from hearth.models import BlockInfo, Diagnostics, Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.official import investigation_archive as archive
from hearth.offers.cars.official import investigation_index as index
from hearth.offers.cars.official.investigations import (
    ARCHIVE_URL,
    CATALOG_URL,
    cached_investigations,
    catalog_stamp,
    parse_projection,
    prepare_investigations,
)

TIME = datetime(2026, 11, 26, 1, tzinfo=UTC)
QUERY = CarQuery(
    kind="facts", topic="investigations", years=(2019, 2019), make="Honda", model="CR-V"
)
TARGET = ReadTarget(source="nhtsa", role="record", url=ARCHIVE_URL)


def record(
    action: str = "PE22003",
    model: str = "CR-V",
    closed: str = "20240418",
    component: str = "BRAKES",
) -> bytes:
    return (
        "\t".join(
            (
                action,
                "HONDA",
                model,
                "2019",
                component,
                "Manufacturer",
                "20220221",
                closed,
                "",
                "Braking investigation",
                "Omitted details",
            )
        )
        + "\n"
    ).encode()


def zipped(data: bytes, *, extra: bool = False, member: str = "FLAT_INV.txt") -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr(member, data)
        if extra:
            z.writestr("other.txt", "")
    return buf.getvalue()


def binary(root: Path, body: bytes) -> Document:
    root.mkdir(exist_ok=True)
    path = root / (hashlib.sha256(body).hexdigest()[:24] + ".bin")
    path.write_bytes(body)
    return Document(
        url=ARCHIVE_URL,
        final_url=ARCHIVE_URL,
        fetched_at=TIME,
        status="unsupported",
        http_status=200,
        saved_path=str(path),
        block=BlockInfo(kind="binary", evidence="Unsupported binary", suggestion="Open file."),
    )


def catalog(stamp: str = "11/25/2026 04:11:23 AM ET") -> Document:
    return Document(
        url=CATALOG_URL,
        final_url=CATALOG_URL,
        fetched_at=TIME,
        status="ok",
        http_status=200,
        markdown="| Path | Size | Updated |\n| --- | --- | --- |\n"
        f"| [FLAT\\_INV.zip]({ARCHIVE_URL}) | 4 MB | {stamp} |",
        links=(ARCHIVE_URL,),
    )


def test_projection_and_reuse_for_another_model(tmp_path: Path) -> None:
    root = tmp_path / "out"
    body = (
        record()
        + record(component="OTHER")
        + record("EA24002", closed="")
        + record("PE22011")
        + record(model="FIT")
    )
    raw = binary(root, zipped(body))
    doc = prepare_investigations(QUERY, raw, out_root=root, catalog=catalog())
    assert doc.ok and doc.fetched_at == TIME
    batch = parse_projection(QUERY, TARGET, doc)
    claims = [{c.field: c.value for c in row.claims} for row in batch.rows]
    assert [c["action_id"] for c in claims] == ["EA24002", "PE22003", "PE22011"]
    assert "closed_on" not in claims[0]
    assert claims[1]["closed_on"] == "2024-04-18"
    assert all(r.refs[0].published_on.isoformat() == "2026-11-25" for r in batch.rows)
    assert "publisher ZIP, local projection" in batch.coverage[0].reason
    assert "Omitted details" not in doc.markdown
    assert raw.saved_path
    Path(raw.saved_path).unlink()
    fit = QUERY.model_copy(update={"model": "FIT"})
    cached = cached_investigations(fit, catalog(), out_root=root)
    assert cached and cached.cached and cached.fetched_at == TIME
    assert len(parse_projection(fit, TARGET, cached).rows) == 1
    assert not parse_projection(fit, TARGET, doc).rows


def test_catalog_stamp_is_bound_to_archive_link() -> None:
    doc = catalog()
    assert catalog_stamp(doc) == "2026-11-25T04:11:23-05:00"
    wrong = doc.markdown.replace(ARCHIVE_URL, "https://example.com/other.zip")
    assert catalog_stamp(doc.model_copy(update={"markdown": wrong})) is None
    assert catalog_stamp(doc.model_copy(update={"final_url": "https://example.com/"})) is None


def test_refresh_failure_requires_explicit_stale_and_retry_can_publish(tmp_path: Path) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record()))
    assert prepare_investigations(QUERY, raw, out_root=root, catalog=catalog()).ok
    newer = catalog("11/26/2026 04:11:23 AM ET").model_copy(
        update={"fetched_at": TIME + timedelta(days=1)}
    )
    assert cached_investigations(QUERY, newer, out_root=root) is None
    assert not prepare_investigations(QUERY, raw, out_root=root, catalog=newer).ok
    bad = binary(root, zipped(record() + b"invalid trailing row\n")).model_copy(
        update={"fetched_at": newer.fetched_at}
    )
    assert not prepare_investigations(QUERY, bad, out_root=root, catalog=newer).ok
    stale = cached_investigations(QUERY, newer, out_root=root, allow_stale=True)
    assert stale and stale.fetched_at == TIME
    batch = parse_projection(QUERY, TARGET, stale)
    assert batch.coverage[0].status == "partial"
    assert "stale" in batch.coverage[0].reason.lower() and "2026-11-25" in batch.coverage[0].reason
    cancelled = threading.Event()
    cancelled.set()
    assert not prepare_investigations(
        QUERY, raw, out_root=root, catalog=newer, cancelled=cancelled
    ).ok
    fresh = prepare_investigations(
        QUERY, raw.model_copy(update={"fetched_at": newer.fetched_at}), out_root=root, catalog=newer
    )
    assert fresh.ok
    assert cached_investigations(QUERY, newer, out_root=root)


@pytest.mark.parametrize(
    "body",
    [
        b"not a zip",
        zipped(record(), extra=True),
        zipped(record(), member="../FLAT_INV.txt"),
        zipped(b"x" * 65537),
        zipped(b""),
        zipped(record(closed="20240231")),
    ],
)
def test_rejects_invalid_archive(tmp_path: Path, body: bytes) -> None:
    root = tmp_path / "out"
    raw = binary(root, body)
    result = prepare_investigations(QUERY, raw, out_root=root)
    assert result.status == "unsupported" and result.error


def test_record_limits_and_crc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "out"
    data = zipped(record() + record())
    raw = binary(root, data)
    monkeypatch.setattr(archive, "MAX_RECORDS", 1)
    assert not prepare_investigations(QUERY, raw, out_root=root).ok
    monkeypatch.undo()
    for limit in ("MAX_EXPANDED", "MAX_COMPRESSED"):
        with monkeypatch.context() as mp:
            mp.setattr(archive, limit, 10)
            assert not prepare_investigations(QUERY, raw, out_root=root).ok
    central = data.index(b"PK\x01\x02")
    corrupt = bytearray(data)
    corrupt[central + 16] ^= 255
    assert not prepare_investigations(QUERY, binary(root, bytes(corrupt)), out_root=root).ok


@pytest.mark.parametrize(
    "changes",
    (
        {"final_url": ARCHIVE_URL + "?x"},
        {"http_status": 206},
        {"cached": True},
        {"tier": "fallback"},
        {"block": None},
        {"diagnostics": Diagnostics(egress="proxy")},
    ),
)
def test_investigation_metadata_must_describe_the_original_read(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record()))
    assert not prepare_investigations(QUERY, raw.model_copy(update=changes), out_root=root).ok
    assert prepare_investigations(QUERY, raw, out_root=root).ok


@needs_symlinks
def test_saved_file_and_read_must_belong_to_this_response(tmp_path: Path) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record()))
    assert raw.saved_path
    path = Path(raw.saved_path)
    external = tmp_path / path.name
    external.write_bytes(path.read_bytes())
    escaped = raw.model_copy(update={"saved_path": str(external)})
    assert not prepare_investigations(QUERY, escaped, out_root=root).ok

    path.unlink()
    path.symlink_to(external)
    assert not prepare_investigations(QUERY, raw, out_root=root).ok
    path.unlink()

    path.write_bytes(zipped(record("EA24002")))
    assert not prepare_investigations(QUERY, raw, out_root=root).ok
    path.write_bytes(external.read_bytes())
    assert prepare_investigations(QUERY, raw, out_root=root).ok


def test_cache_tampering_is_rejected_and_repaired(tmp_path: Path) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record()))
    assert prepare_investigations(QUERY, raw, out_root=root, catalog=catalog()).ok
    (database,) = (tmp_path / "cars" / "investigations").glob("*.sqlite")
    with database.open("r+b") as db:
        db.write(b"damaged")
    assert cached_investigations(QUERY, catalog(), out_root=root, allow_stale=True) is None
    assert prepare_investigations(QUERY, raw, out_root=root, catalog=catalog()).ok
    assert cached_investigations(QUERY, catalog(), out_root=root)


def test_partial_build_cancelled_after_streaming_keeps_previous_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "out"
    old = binary(root, zipped(record()))
    assert prepare_investigations(QUERY, old, out_root=root, catalog=catalog()).ok
    newer = catalog("11/26/2026 04:11:23 AM ET").model_copy(
        update={"fetched_at": TIME + timedelta(days=1)}
    )
    raw = binary(root, zipped(record() * 3000)).model_copy(update={"fetched_at": newer.fetched_at})
    event = threading.Event()
    stream = index.records

    def interrupt(data: bytes, check: Callable[[], None]) -> Iterator[archive.Record]:
        for n, value in enumerate(stream(data, check)):
            if n == 100:
                event.set()
            yield value

    monkeypatch.setattr(index, "records", interrupt)
    partial = prepare_investigations(QUERY, raw, out_root=root, catalog=newer, cancelled=event)
    assert not partial.ok and partial.error and "cancelled" in partial.error
    assert not list((tmp_path / "cars" / "investigations").glob(".building-*"))
    assert cached_investigations(QUERY, newer, out_root=root) is None
    assert cached_investigations(QUERY, catalog(), out_root=root)


@needs_symlinks
def test_rejects_understated_expanded_size_and_unsafe_runtime(tmp_path: Path) -> None:
    root = tmp_path / "out"
    first = record()
    payload = bytearray(zipped(first + record("EA24002")))
    central = payload.index(b"PK\x01\x02")
    for pos in (14, central + 16):
        struct.pack_into("<I", payload, pos, zlib.crc32(first))
        struct.pack_into("<I", payload, pos + 8, len(first))
    assert not prepare_investigations(QUERY, binary(root, bytes(payload)), out_root=root).ok
    # A fixture or user-supplied output location cannot relocate the private index via a symlink.
    cars = tmp_path / "cars"
    cars.rename(tmp_path / "legitimate")
    (tmp_path / "outside").mkdir()
    cars.symlink_to(tmp_path / "outside")
    assert not prepare_investigations(QUERY, binary(root, zipped(first)), out_root=root).ok
    assert not list((tmp_path / "outside").iterdir())


@needs_symlinks
def test_url_selector_and_noncanonical_saved_original(tmp_path: Path) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record() + record(model="FIT", closed="invalid")))
    assert raw.saved_path
    nested = root / "job"
    nested.mkdir()
    saved = Path(raw.saved_path).rename(nested / "publisher.zip")
    raw = raw.model_copy(update={"saved_path": str(saved)})
    model_url = "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V/SUV/AWD"
    q = CarQuery(kind="facts", topic="investigations", urls=(model_url, ARCHIVE_URL))
    doc = prepare_investigations(q, raw, out_root=root, catalog=catalog())
    assert doc.ok and len(parse_projection(q, TARGET, doc).rows) == 1
    assert (
        cached_investigations(QUERY.model_copy(update={"model": "FIT"}), catalog(), out_root=root)
        is None
    )
    other_model = q.model_copy(update={"model": "FIT"})
    assert not prepare_investigations(other_model, raw, out_root=root).ok
    nested.rename(tmp_path / "redirect")
    nested.symlink_to(tmp_path / "redirect")
    assert not prepare_investigations(q, raw, out_root=root).ok


def test_verified_distinct_total_including_zero(tmp_path: Path) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record() + record(component="OTHER")))
    for query, expected in ((QUERY, 1), (QUERY.model_copy(update={"model": "FIT"}), 0)):
        prepared = prepare_investigations(query, raw, out_root=root)
        result = parse_projection(query, TARGET, prepared)
        totals = [c for r in result.rows for c in r.claims if c.field == "verified_actions_count"]
        assert len(totals) == 1 and totals[0].value == expected and totals[0].unit == "count"
        assert str(query.model) in totals[0].refs[0].locator


@pytest.mark.parametrize("broken", ["current", "database"])
def test_refresh_recovers_from_truncated_cache_files(tmp_path: Path, broken: str) -> None:
    root = tmp_path / "out"
    raw = binary(root, zipped(record()))
    assert prepare_investigations(QUERY, raw, out_root=root, catalog=catalog()).ok
    directory = tmp_path / "cars" / "investigations"
    pointer = directory / "current"
    (
        pointer if broken == "current" else directory / pointer.read_text(encoding="utf-8")
    ).write_bytes(b"")
    assert cached_investigations(QUERY, catalog(), out_root=root) is None
    assert prepare_investigations(QUERY, raw, out_root=root, catalog=catalog()).ok
    assert cached_investigations(QUERY, catalog(), out_root=root)
