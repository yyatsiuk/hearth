import sqlite3
from pathlib import Path

import pytest

from hearth.engine.http_first import record as record_module
from hearth.engine.http_first.record import HostRecord, HostRecords, host_of

URL = "https://docs.example-forum.com/guide/start"


def test_agreements_in_a_row_make_a_host_trusted_and_one_disagreement_resets() -> None:
    record = HostRecord("docs.example-forum.com")
    record = record.compared(True, 2, now=1)
    assert (record.streak, record.trusted) == (1, False)
    record = record.compared(True, 2, now=2)
    assert (record.streak, record.trusted, record.changed) == (2, True, 2)
    record = record.compared(True, 2, now=3)  # a spot check that agrees keeps trust
    assert (record.streak, record.trusted) == (3, True)
    record = record.compared(False, 2, now=4)
    assert (record.streak, record.trusted, record.since_check) == (0, False, 0)
    # Trust has to be earned again from the start.
    assert not record.compared(True, 2, now=5).trusted


def test_a_disagreement_before_trust_resets_the_streak() -> None:
    record = HostRecord("h").compared(True, 3, 1).compared(True, 3, 2).compared(False, 3, 3)
    assert record.streak == 0
    assert not record.compared(True, 3, 4).compared(True, 3, 5).trusted


def test_an_unanswered_request_costs_trust_but_not_the_agreements_before_it() -> None:
    trusted = HostRecord("a", streak=9, trusted=True, since_check=4)
    waiting = trusted.unanswered(3, 5.0)
    assert (waiting.streak, waiting.trusted, waiting.since_check) == (2, False, 0)
    assert waiting.compared(True, 3, 6.0).trusted
    earning = HostRecord("a", streak=1)
    assert earning.unanswered(3, 5.0) == earning


def test_every_nth_served_read_starts_a_spot_check() -> None:
    record = HostRecord("h").compared(True, 1, 0)
    due = []
    for now in range(1, 8):
        record, check = record.served(3, now)
        due.append(check)
    assert due == [False, False, True, False, False, True, False]


def test_a_spot_check_that_cannot_start_stays_due() -> None:
    record = HostRecord("h", streak=2, trusted=True, since_check=2)
    record, check = record.served(3, 1, can_check=False)
    assert not check and record.since_check == 3
    record, check = record.served(3, 2, can_check=True)
    assert check and record.since_check == 0


def test_an_untrusted_host_counts_no_served_reads() -> None:
    record, check = HostRecord("h").served(1, 1)
    assert not check and record == HostRecord("h")


def test_host_keeps_port_and_ignores_case_and_path() -> None:
    assert host_of("https://Docs.Example-Forum.com./a?b") == "docs.example-forum.com"
    assert host_of("http://example-forum.com:8080/x") == "example-forum.com:8080"


async def test_records_survive_a_new_store_on_the_same_database(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    store = HostRecords(path, clock=lambda: 100.0)
    await store.compared(URL, True, 2)
    await store.compared(URL + "/other", True, 2)
    restarted = HostRecords(path)
    record = await restarted.get("https://docs.example-forum.com/elsewhere")
    assert record.trusted and record.streak == 2 and record.changed == 100.0
    assert not (await restarted.get("https://example-forum.com/")).trusted


async def test_served_reads_are_counted_in_the_database(tmp_path: Path) -> None:
    store = HostRecords(tmp_path / "cache.db")
    await store.compared(URL, True, 1)
    assert [await store.served(URL, 2) for _ in range(4)] == [False, True, False, True]


async def test_the_table_keeps_the_most_recently_changed_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_module, "MAX_HOSTS", 3)
    times = iter(range(1, 100))
    store = HostRecords(tmp_path / "cache.db", clock=lambda: float(next(times)))
    for index in range(5):
        await store.compared(f"https://host{index}.example-forum.com/", True, 1)
    with sqlite3.connect(tmp_path / "cache.db") as connection:
        hosts = {row[0] for row in connection.execute("SELECT host FROM http_first_hosts")}
    assert hosts == {f"host{index}.example-forum.com" for index in (2, 3, 4)}


@pytest.mark.parametrize("error", [sqlite3.OperationalError("locked"), PermissionError("writers")])
async def test_an_unwritable_demotion_still_distrusts_the_host_in_this_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    store = HostRecords(tmp_path / "cache.db")
    await store.compared(URL, True, 1)

    def broken(*args: object) -> None:
        raise error

    monkeypatch.setattr(store, "_update", broken)
    await store.compared(URL, False, 1)
    assert not (await store.get(URL)).trusted
    assert not await store.served(URL, 1)


async def test_an_unreadable_database_never_trusts(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    path.write_bytes(b"not a database" * 100)
    assert not (await HostRecords(path).get(URL)).trusted


async def test_counts_say_how_many_recorded_hosts_are_trusted(tmp_path: Path) -> None:
    store = HostRecords(tmp_path / "cache.db")
    assert store.counts() == (0, 0)
    for _ in range(2):
        await store.compared("https://a.example-forum.com/x", True, 2)
    await store.compared("https://b.example-forum.com/x", True, 2)
    assert store.counts() == (2, 1)
