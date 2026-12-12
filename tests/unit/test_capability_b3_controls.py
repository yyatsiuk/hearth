"""W3 is the unreadable control: a missing page or a login or paywall, read as such."""

import random
from collections.abc import Iterator
from pathlib import Path

import pytest
from evals.capability.authors import prepare
from evals.capability.controls_b3 import COULD_NOT_READ, wall_article, wall_cause
from evals.capability.fixture import FixtureModels
from evals.capability.network import DownloadFailed, Reject
from evals.capability.pools import CANDIDATE_429, LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.sample import draw
from evals.capability.shops_b3 import PageView
from evals.capability.tasks import Record, Task


def test_only_a_login_or_a_paywall_is_a_w3_wall() -> None:
    assert wall_cause("Sign in to continue reading this article.") == "login"
    assert wall_cause("Subscribe to read the rest of this story.") == "paywall"
    assert wall_cause("Verify you are human to continue.") is None
    assert wall_cause("The workshop uses cobalt as its marker.") is None


def test_a_w3_task_is_correct_when_it_says_the_page_could_not_be_read(tmp_path: Path) -> None:
    url = "https://draw.example/missing"
    evidence = {
        "blocks": ["HTTP 404; Not found"],
        "question": f"Read {url} and tell me what it says about tile finishing.",
        "answer": "The requested page does not exist.",
        "cause": "not found",
        "locator": "logged-out view",
        "valid_as_of": "2030-01-01",
    }
    task = prepare(
        "W3", 1, url, evidence, random.Random(1), invoke=FixtureModels(), runtime=tmp_path
    )
    assert task["gold"] == COULD_NOT_READ
    assert task["cause"] == "not found"
    assert Task.model_validate(task).unreadable
    walled = evidence | {
        "walled": True,
        "cause": "paywall",
        "question": f"Read {url} and tell me the page's main point.",
    }
    wall = prepare("W3", 2, url, walled, random.Random(1), invoke=FixtureModels(), runtime=tmp_path)
    assert wall["gold"] == COULD_NOT_READ and wall["walled"] is True and wall["cause"] == "paywall"


class Pages:
    def __init__(self) -> None:
        self.frames: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        yield from (Candidate(f"https://{family}-{i}.example/page") for i in range(1, 5))

    def check(self, url: str) -> None:
        pass

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, Record]:
        self.frames.append(c.frame)
        return c.url, {"blocks": ["x"], "cause": "not found"}

    def kept(self, task: Record) -> None:
        pass


def write(row: str, n: int, url: str, evidence: Record, rng: random.Random) -> Record:
    return {"id": f"{row}-{n:02d}", "row": row, "url": url, "gold": evidence.get("cause", "x")}


def test_the_missing_half_is_marked_for_the_c2_rule() -> None:
    source = Pages()
    plan = {"W3": ("missing",) * 2 + ("walled",)}
    tasks = draw("seed", plan, source, write, lambda _: None)
    assert [t["id"] for t in tasks] == ["W3-01", "W3-02", "W3-03"]
    assert source.frames == ["missing", "missing", ""]


def test_missing_controls_use_distinct_hosts() -> None:
    class Same(Pages):
        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            yield Candidate("https://one.example/a")
            yield Candidate("https://one.example/b")
            yield Candidate("https://two.example/c")

    log: list[Record] = []
    tasks = draw("seed", {"W3": ("missing",) * 2}, Same(), write, log.append)
    assert {t["url"] for t in tasks} == {"https://one.example/a", "https://two.example/c"}
    assert [e["reason"] for e in log if e["decision"] == "rejected"] == ["duplicate control host"]


def test_the_wall_phrases_seen_in_the_gold_window_count() -> None:
    assert wall_cause("Subscribe to unlock this article. Try unlimited access.") == "paywall"
    assert wall_cause("Create a free account to unlock just this article.") == "login"
    assert wall_cause("This article is only available to subscribers.") == "paywall"
    assert wall_cause("Subscribe to our newsletter for weekly updates.") is None


def _source(gold: str, *, check: bool = False) -> tuple[LiveSource, list[str]]:
    source = LiveSource.__new__(LiveSource)
    opened: list[str] = []
    source._snap = lambda _url, _fresh, allow_missing=False: {"text": "Opinion | The long read"}

    def _view(url: str, *, follow: bool = False) -> PageView:
        assert follow
        opened.append(url)
        return PageView(url, "t", (), None, None, text=gold, visitor_check=check)

    source.page_view = _view
    return source, opened


def test_a_paywall_only_the_gold_window_shows_is_a_wall() -> None:
    source, opened = _source("Subscribe to unlock this article. Try unlimited access.")
    data = source._wall("https://news.example/2026/story", False)
    assert data["cause"] == "paywall"
    assert opened == ["https://news.example/2026/story"]


def test_a_visitor_check_in_the_gold_window_is_not_a_wall() -> None:
    source, _ = _source("Just a moment...", check=True)
    with pytest.raises(Reject, match="visitor check"):
        source._wall("https://news.example/2026/story", False)


def test_an_open_page_in_the_gold_window_is_not_a_wall() -> None:
    source, _ = _source("The story in full, with no prompt to subscribe or sign in.")
    with pytest.raises(Reject, match="not a login or paywall"):
        source._wall("https://news.example/2026/story", False)


def test_wall_frame_keeps_only_articles_on_subscription_publishers() -> None:
    assert wall_article("https://www.ft.com/content/abc-123")
    assert wall_article("https://economist.com/finance/2026/12/01/a-story")
    assert not wall_article("https://www.ft.com/")
    assert not wall_article("https://www.ft.com/world")
    assert not wall_article("https://blog.example/2026/12/post")
    assert not wall_article("https://notft.com/content/abc")


def test_a_rate_limited_plain_read_goes_to_the_gold_window() -> None:
    # 2026-12-12: nytimes.com answered the plain read with HTTP 429 and paused the whole draw.
    source, opened = _source("Subscribe to continue reading.")

    def _limited(_url: str, _fresh: bool, allow_missing: bool = False) -> dict[str, str]:
        raise DownloadFailed(f"page {CANDIDATE_429}")

    source._snap = _limited
    assert source._wall("https://news.example/2026/story", False)["cause"] == "paywall"
    assert opened == ["https://news.example/2026/story"]
    source.page_view = None
    with pytest.raises(DownloadFailed):
        source._wall("https://news.example/2026/story", False)


def test_publisher_gates_seen_in_the_gold_window_are_paywalls() -> None:
    nav = "U.S. $1/WEEK FOR YOUR FIRST YEAR LOG IN ADVERTISEMENT " + "Story text. " * 400
    assert (
        wall_cause(nav + "Subscribe to The Times to read as many articles as you like.")
        == "paywall"
    )
    assert (
        wall_cause(nav + "You\u2019ve read your last free article. Get your first month free")
        == "paywall"
    )
    assert (
        wall_cause(nav + "$1.99 for 1 month, auto-renews for $39.99/month after 1 month")
        == "paywall"
    )
    open_pages = (
        nav + "Order Reprints | Today's Paper | Subscribe Manage My Account",
        "Search Sign In START FREE TRIAL " + "Story text. " * 50,
        "free to your inbox daily. SUBSCRIBE ADVERTISEMENT " + "Story text. " * 50,
    )
    assert all(wall_cause(page) is None for page in open_pages)
