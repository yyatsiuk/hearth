"""Late speech, the original R8 journal and the separately seeded HN reserve."""

import argparse
import hashlib
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yt_dlp
from evals.capability import capture, sample
from evals.capability.design_b3 import B3, B3_PILOT_SEED
from evals.capability.network import Network, PoolError, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Record

SEED = "0123456789abcdef"
WHEN = datetime(2030, 1, 1, tzinfo=UTC)
PLAN = {"R8": B3["R8"]}
BASE = "video-long"
RESERVE = "video-long-reserve"


def source(root: Path, design: str = "b3", seed: str = SEED) -> LiveSource:
    live = LiveSource(Network(root, Rules((), frozenset()), clock=lambda: WHEN), WHEN)
    args = argparse.Namespace(design=design, seed=seed, private_evals=None, no_manual=True)
    with patch.object(LiveSource, "open", return_value=live):
        return sample._open_source(args, root, WHEN)


def write(row: str, n: int, url: str, evidence: Record, rng: random.Random) -> Record:
    return {"id": f"{row}-{n:02d}", "row": row, "url": url}


@pytest.fixture
def tracks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    requests: list[int] = []

    def metadata(self: Any, url: str, **kwargs: Any) -> Record:
        return {"duration": int(url.rsplit("=", 1)[1])}

    def english(net: Network, info: Record, refresh: bool) -> Record:
        length = info["duration"]
        requests.append(length)
        return info | {
            "events": [(t, str(t)) for t in range(0, length, 30)],
            "title": "",
            "description": "",
            "chapters": [],
        }

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", metadata)
    monkeypatch.setattr(capture, "_english_captions", english)
    return requests


def video(length: int) -> Candidate:
    return Candidate(f"https://youtu.be/{length}", "video")


def test_bad_lengths_are_journaled_in_place_without_track_requests(
    tmp_path: Path, tracks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    candidates = [video(n) for n in (2400, 14401, 4000)]
    monkeypatch.setattr(live, "stream", lambda family, rng: iter(candidates))
    journal: list[Record] = []
    sample.draw(SEED, {"R8": (BASE,)}, live, write, journal.append)
    assert tracks == [4000]
    assert [(e["attempt"], e["source_url"]) for e in journal] == [
        (i, c.url) for i, c in enumerate(candidates, 1)
    ]
    assert [e["decision"] for e in journal] == ["rejected", "rejected", "kept"]
    assert all(e["reason"] == "video duration outside range" for e in journal[:2])


def test_r8_keeps_the_late_minute_and_refresh_reuses_it(tmp_path: Path, tracks: list[int]) -> None:
    live = source(tmp_path)
    for length in (2401, 3600, 14400):
        rng = random.Random(7)
        url, data = live.capture("R8", 1, video(length), rng)
        assert data["start_second"] == random.Random(7).randint(1800, length - 60)
        task = write("R8", 1, url, data, rng)
        live.kept(task)
        assert live.refresh(task)["start_second"] == data["start_second"]
    assert tracks == [2401, 2401, 3600, 3600, 14400, 14400]
    for other, row in (
        (source(tmp_path, seed=B3_PILOT_SEED), "R8"),
        (source(tmp_path, design="b3-first"), "R8"),
        (live, "B7"),
        (live, "T1"),
    ):
        with pytest.raises(Reject, match="duration"):
            other.capture(row, 1, video(3600), random.Random(7), tier="very hard")
    assert tracks[-4:] == [3600] * 4


def test_reserve_filters_before_shuffle_caps_after_and_freezes_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    queries: list[str] = []
    original = [{"url": video(0).url}, {"url": video(0).url, "title": "other"}]
    extra = [{"url": video(i).url} for i in range(1, 1601)]
    extra.extend([{"url": video(0).url + "#a"}, {"url": video(1).url, "title": "other"}])

    def query(url: str, **params: Any) -> Record:
        filters = params["numericFilters"]
        queries.append(filters)
        hits = original if filters.startswith("points>=100,") else extra
        return {"nbHits": len(hits), "hits": hits}

    monkeypatch.setattr(live.index, "api", query)
    assert len(list(live.stream(BASE, random.Random(1)))) == 2
    assert len(queries) == 1
    order = list(live.stream(RESERVE, random.Random(2)))
    end = int(WHEN.timestamp())
    dates = f"created_at_i>={end - 1825 * 86400},created_at_i<{end}"
    assert queries == [f"points>=100,{dates}", f"points>=20,points<100,{dates}"]
    expected = sorted(video(i).url for i in range(1, 1601))
    random.Random(2).shuffle(expected)
    assert [c.url for c in order] == expected[:1500]
    assert not any(c.title for c in order)
    name = "video-long-reserve.json"
    path = live.freeze.folder / name
    assert json.loads(path.read_bytes())["acquired_at"] == WHEN.isoformat()
    assert live.freeze.record()[name] == hashlib.sha256(path.read_bytes()).hexdigest()
    resumed = source(tmp_path)
    monkeypatch.setattr(resumed.index, "api", lambda *a, **kw: pytest.fail("refetched reserve"))
    assert list(resumed.stream(RESERVE, random.Random(2))) == order
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(PoolError, match="digest"):
        list(resumed.stream(RESERVE, random.Random(2)))


def legacy_prefix(original: list[str]) -> list[Record]:
    # Digest from the pre-amendment sampler on these invented HN records. Two keeps on
    # attempts 51 and 32, then ten rejections in slot 3, as in the feasibility counts.
    assert hashlib.sha256("\n".join(original[:93]).encode()).hexdigest() == (
        "0a21a61cda56353d8aaecc7fe17e5733c7e76a14e5009486ad91f9f19bc5f869"
    )
    prior: list[Record] = []
    for i, url in enumerate(original[:93], 1):
        n, start = (1, 0) if i <= 51 else (2, 51) if i <= 83 else (3, 83)
        event: Record = {
            "row": "R8",
            "ordinal": n,
            "attempt": i - start,
            "pool": BASE,
            "source_url": url,
            "decision": "rejected",
            "reason": "video duration outside range",
        }
        if i in (51, 83):
            event.update(
                decision="kept",
                reason="verified and screened",
                qualified=True,
                task=write("R8", n, url, {}, random.Random(1)),
            )
        prior.append(event)
    return prior


def test_resume_preserves_93_decisions_and_switches_pools_without_an_empty_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = sorted(video(i).url for i in range(283))
    sample._rng(SEED, "R8", BASE, "pool").shuffle(original)
    reserve = sorted(video(i).url for i in range(500, 529))
    sample._rng(SEED, "R8", RESERVE, "pool").shuffle(reserve)
    prior = legacy_prefix(original)
    frozen = json.dumps(prior)
    seen: list[str] = []
    live = source(tmp_path)

    def query(url: str, **params: Any) -> Record:
        if params["numericFilters"].startswith("points>=100,"):
            items = original
        else:
            assert len(seen) == 190
            items = reserve
        return {"nbHits": len(items), "hits": [{"url": u} for u in reversed(items)]}

    def capture_video(
        row: str, n: int, c: Candidate, rng: random.Random, **kw: Any
    ) -> tuple[str, Record]:
        seen.append(c.url)
        if c.url in original or c.url == reserve[0]:
            raise Reject("video duration outside range")
        return c.url, {}

    monkeypatch.setattr(live.index, "api", query)
    monkeypatch.setattr(live, "capture", capture_video)
    monkeypatch.setattr(live, "kept", lambda task: None)
    more: list[Record] = []
    tasks = sample.draw(SEED, PLAN, live, write, more.append, restored=prior)
    assert json.dumps(prior) == frozen
    assert tasks[0] is prior[50]["task"] and tasks[1] is prior[82]["task"]
    assert seen == original[93:] + reserve
    assert [(e["pool"], e["attempt"]) for e in more[189:193]] == [
        (BASE, 200),
        (RESERVE, 201),
        (RESERVE, 202),
        (RESERVE, 1),
    ]
    replayed: list[Record] = []
    assert sample.draw(SEED, PLAN, live, write, replayed.append, restored=prior + more) == tasks
    assert not replayed and seen == original[93:] + reserve
    args = argparse.Namespace(out=tmp_path / "out", no_manual=True)
    sample._publish(args, tasks, prior + more, PLAN, live)
    assert json.loads(capsys.readouterr().out)["r8_by_pool"] == {
        BASE: {"drawn": 283, "qualified": 2, "rejected": 281, "kept": 2},
        RESERVE: {"drawn": 29, "qualified": 28, "rejected": 1, "kept": 28},
    }


def test_exhaustion_counts_only_real_candidates_and_never_extends_the_pilot(
    tmp_path: Path, tracks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    monkeypatch.setattr(
        live, "stream", lambda family, rng: iter([video(50 if family == BASE else 60)])
    )
    for plan, pools in (({"R8": (BASE,)}, [BASE]), (PLAN, [BASE, RESERVE])):
        journal: list[Record] = []
        with pytest.raises(PoolError, match="exhausted"):
            sample.draw(SEED, plan, live, write, journal.append)
        assert [e["pool"] for e in journal] == pools
    assert not tracks
