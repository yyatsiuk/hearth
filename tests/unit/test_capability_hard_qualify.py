"""Very hard dials on invented pages, files, histories and videos; rechecks keep frozen locators."""

import random
from datetime import date, timedelta
from typing import Any

import pytest
from evals.capability import qualify, qualify_extreme
from evals.capability.capture import chunks
from evals.capability.network import Reject

type Data = dict[str, Any]
VERY: Data = {"tier": "very hard"}
URL = "https://draw.example/page"


def words(start: int, count: int) -> str:
    return " ".join(f"w{i}" for i in range(start, start + count))


def test_b1_needs_plain_html_to_share_no_run() -> None:
    rendered = words(0, 300)
    snap = {"status": 200, "text": rendered, "plain": "loading"}
    assert qualify.shared_runs(rendered, "") == (0, 293)
    assert qualify.shared_runs(rendered, words(10, 8)) == (1, 293)
    assert qualify_extreme.visible("B1", snap, random.Random(1), dict(VERY))["locators"]
    one_run = snap | {"plain": words(10, 8)}
    assert qualify.visible("B1", one_run, random.Random(1), {})  # hard keeps it
    with pytest.raises(Reject, match="shares browser text"):
        qualify_extreme.visible("B1", one_run, random.Random(1), dict(VERY))
    short = snap | {"text": words(0, 150)}
    assert len(short["text"]) < qualify_extreme.JS_MIN_RENDERED_CHARS
    with pytest.raises(Reject):
        qualify_extreme.visible("B1", short, random.Random(1), dict(VERY))
    # A recheck holds the frozen offset and never re-applies the dial.
    recipe = dict(VERY)
    qualify_extreme.visible("B1", snap, random.Random(1), recipe)
    assert qualify_extreme.visible("B1", one_run, random.Random(2), recipe)["locator"]


def test_b2_page_bounds() -> None:
    with pytest.raises(Reject, match="too few PDF pages"):
        qualify_extreme.pdf([f"Page {n}" for n in range(99)], 31, random.Random(1), dict(VERY))
    pages = [f"Page content {n}" for n in range(150)]
    drawn = set()
    for seed in range(600):
        evidence = qualify_extreme.pdf(pages, 31, random.Random(seed), dict(VERY))
        assert evidence["blocks"][0] == pages[evidence["page"] - 1]
        drawn.add(evidence["page"])
    assert min(drawn) == 51 and max(drawn) == 150
    # A recheck reads the frozen page even if the PDF has since shrunk below the dial.
    frozen = qualify_extreme.pdf(pages[:60], 32, random.Random(9), VERY | {"page": 55})
    assert frozen["page"] == 55 and not frozen["name_page"]


def long_text(lines: int) -> str:
    return "\n".join(f"line {i:06d} " + "x" * 88 for i in range(lines))


def test_b4_length_last_third_and_whole_page_context() -> None:
    with pytest.raises(Reject, match="very hard length"):
        qualify_extreme.visible(
            "B4", {"status": 200, "text": long_text(1_950)}, random.Random(1), dict(VERY)
        )
    text = long_text(2_400)
    cut = len(text) - len(text) // 3
    snap = {"status": 200, "text": text}
    for seed in range(20):
        recipe = dict(VERY)
        evidence = qualify_extreme.visible("B4", snap, random.Random(seed), recipe)
        assert cut <= evidence["position"] == recipe["offset"] < len(text)
        starts = [int(locator.split()[1]) for locator in evidence["locators"]]
        assert min(starts) >= cut and evidence["locator"] == evidence["locators"][0]
        assert sorted(starts) == [i for i, _ in chunks(text) if i >= cut]
        assert evidence["context_blocks"] == [b for _, b in chunks(text)]
        assert starts[0] <= recipe["offset"] + 101
        # The recheck finds the frozen locator among all of the page's blocks.
        again = qualify_extreme.visible("B4", snap, random.Random(seed + 1), recipe)
        assert evidence["locator"] in again["locators"]


def code(name: str) -> str:
    return f"def {name}(value):\n    return value * 2  # {name} doubles its input"


def test_b5_code_depth_and_ambiguity() -> None:
    shallow, deep, twice = code("shallow"), code("deep"), code("twice")
    # The shallow block starts just short of character 30,000 and the deep one just past it.
    text = "s" * 29_950 + shallow + "a" * 50 + deep + "b" * 10_000 + twice + "c" * 5_000
    text += twice + "d" * 16_000
    assert text.index(shallow) < 30_000 <= text.index(deep) and len(text) >= 60_000
    snap = {
        "status": 200,
        "text": text,
        "url": URL,
        "code": [("Top", shallow), ("Middle", deep), ("Bottom", twice), ("Tail", "x")],
    }
    for seed in range(10):
        recipe = dict(VERY)
        evidence = qualify_extreme.visible("B5", snap, random.Random(seed), recipe)
        assert evidence["answer"] == deep and recipe["pre"] == 1 and evidence["locator"] == "pre 2"
    with pytest.raises(Reject, match="deep in the page"):
        qualify_extreme.visible(
            "B5", snap | {"code": snap["code"][:1]}, random.Random(1), dict(VERY)
        )
    with pytest.raises(Reject, match="very hard length"):
        qualify_extreme.visible("B5", snap | {"text": text[:59_999]}, random.Random(1), dict(VERY))
    # A recheck matches the frozen heading and prefix wherever the block now sits.
    recipe = dict(VERY)
    qualify_extreme.visible("B5", snap, random.Random(1), recipe)
    moved = snap | {"text": deep + "e" * 200_000}
    assert qualify_extreme.visible("B5", moved, random.Random(2), recipe)["answer"] == deep


def history(count: int, every: int, last: date, tag: str = "v") -> list[tuple[str, date, str]]:
    return [
        (f"{tag}{i}", last - timedelta(days=every * (count - 1 - i)), f"Adds `{tag}opt{i}`.")
        for i in range(count)
    ]


@pytest.mark.parametrize("kind", ["pypi", "github"])
def test_b6_window_leaves_thirty_newer_releases(kind: str) -> None:
    as_of = date(2030, 1, 1)
    records = history(400, 4, as_of - timedelta(days=2))
    for seed in range(60):
        recipe = dict(VERY)
        evidence = qualify_extreme.releases(
            records, kind, "lib", as_of, random.Random(seed), recipe
        )
        end = date.fromisoformat(recipe["end"])
        assert end <= as_of - timedelta(days=30)
        assert sum(d > end for _, d, _ in records) >= qualify_extreme.NEWER_RELEASES
        assert 90 <= (end - date.fromisoformat(recipe["start"])).days + 1 <= 365
        assert evidence["answer"]
        # The recheck reads the frozen window without the dial.
        again = qualify_extreme.releases(
            records[:-50], kind, "lib", as_of, random.Random(1), recipe
        )
        assert again["locator"] == evidence["locator"]
    # Daily releases crowd the last weeks; the window is drawn where thirty still follow it.
    crowded = history(45, 1, as_of - timedelta(days=1), "d") + history(
        60, 7, as_of - timedelta(days=60), "w"
    )
    with pytest.raises(Reject, match="too short"):
        qualify_extreme.releases(
            history(29, 30, as_of), kind, "lib", as_of, random.Random(1), dict(VERY)
        )
    recipe = dict(VERY)
    qualify_extreme.releases(crowded, kind, "lib", as_of, random.Random(3), recipe)
    assert sum(d > date.fromisoformat(recipe["end"]) for _, d, _ in crowded) >= 30


def test_b7_duration_and_start() -> None:
    def info(seconds: int) -> Data:
        return {
            "duration": seconds,
            "title": "A talk",
            "description": "",
            "chapters": [],
            "events": [(float(t), f"line {t}") for t in range(0, seconds, 5)],
        }

    for seconds in (3_600, 14_401, 600):
        with pytest.raises(Reject, match="duration"):
            qualify_extreme.video(info(seconds), random.Random(1), dict(VERY))
    starts = set()
    for seed in range(300):
        recipe = dict(VERY)
        evidence = qualify_extreme.video(info(3_700), random.Random(seed), recipe)
        assert 1_800 <= evidence["start_second"] <= 3_700 - 60
        starts.add(evidence["start_second"])
    assert min(starts) < 1_850 and max(starts) > 3_550
    assert qualify_extreme.video(info(14_400), random.Random(1), dict(VERY))["blocks"]
    frozen = qualify_extreme.video(info(900), random.Random(1), VERY | {"second": 400})
    assert frozen["start_second"] == 400
