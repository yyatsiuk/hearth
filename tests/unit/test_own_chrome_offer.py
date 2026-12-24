"""The one line that tells a person their own Chrome could read a refused page."""

import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.answers.evidence.named import named_reply
from hearth.config import Settings
from hearth.connected_browser import offer as offers
from hearth.connected_browser.after_check import refused_here
from hearth.connected_browser.offer import ChromeOffer
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import BlockInfo, DocStats, Document, SearchResponse, SearchResult
from hearth.output.document import render_document
from hearth.output.render import render_batch
from hearth.policy.gate import PolicyGate
from hearth.request_context import client_scope
from hearth.setup import own_chrome

SHOP = "https://www.shop.example/p/oak-desk-lamp"
COMMAND = "`hearth browser access on`"


def _refused(
    kind: str = "http_403",
    http: int | None = 403,
    *,
    url: str = SHOP,
    status: str = "blocked",
    **update: object,
) -> Document:
    return Document(
        url=url,
        final_url=url,
        status=status,  # type: ignore[arg-type]
        http_status=http,
        block=BlockInfo(kind=kind, evidence=kind, suggestion="Do not retry."),
        fetched_at=datetime.now(UTC),
    ).model_copy(update=update)


def _denied() -> Document:
    return Document(
        url=SHOP,
        final_url=SHOP,
        status="ok",
        http_status=200,
        title="Access Denied",
        markdown="# Access Denied",
        stats=DocStats(words=2),
        fetched_at=datetime.now(UTC),
    )


@pytest.fixture(autouse=True)
def new_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(offers, "chrome_directories", lambda: [tmp_path])
    with client_scope(101):
        yield


def _offer(**settings: object) -> ChromeOffer:
    return ChromeOffer(ConnectedBrowser(PolicyGate(Settings(**settings))))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("page", "kind"),
    [
        (_refused(), "refused"),
        (_refused("akamai"), "refused"),
        (_refused("http_error", 418, status="error"), "refused"),
        (_refused("cloudflare_challenge"), "refused"),
        (_refused("perimeterx", 404), "refused"),
        (_refused("datadome", 429), "refused"),
        (_refused("not_rendered", 200, status="error"), "empty"),
        (_denied(), "empty"),
        (_refused("http_404", 404, status="not_found"), None),
        (_refused("http_error", 503, status="error"), None),
        (_refused("rate_limited", 429), None),
        (_refused("http_429", 429), None),
        (_refused(meta={"retry_after": "60"}), None),
        (_refused("verification_widget"), None),
        (_refused("region_restricted"), None),
        (_refused("login_required", 200, status="login_wall"), None),
        (_refused("timeout", None, status="error"), None),
        (_refused("policy_refused", None, status="error"), None),
        (_refused(content_type="pdf"), None),
    ],
)
async def test_only_a_refusal_the_persons_chrome_may_pass_is_offered(
    page: Document, kind: str | None
) -> None:
    assert refused_here(page) == kind
    text = render_document(await _offer().noted(page, page.url, "mcp"))
    assert (COMMAND in text) is (kind is not None)


async def test_the_line_is_for_the_person_and_names_one_command() -> None:
    text = render_document(await _offer().noted(_refused(), SHOP, "mcp"))
    line = next(line for line in text.splitlines() if line.startswith("For the user:"))
    assert line.startswith("For the user: www.shop.example refused hearth's own browser.")
    assert line.count("`") == 2
    assert "the user decides, do not run it" in line


async def test_a_site_is_named_once_a_session() -> None:
    now = [0.0]
    offer = ChromeOffer(ConnectedBrowser(PolicyGate(Settings())), clock=lambda: now[0])
    first, again = _refused(), _refused(url="https://shop.example/p/other")
    assert (await offer.noted(first, first.url, "mcp")).meta
    assert await offer.noted(again, again.url, "mcp") is again
    other = _refused(url="https://other.example/p")
    assert (await offer.noted(other, other.url, "mcp")).meta
    with client_scope(202):
        assert (await offer.noted(first, first.url, "mcp")).meta
    # A command names no session: the same site is quiet for half an hour.
    with client_scope(None):
        assert (await offer.noted(first, first.url, "cli")).meta
        assert await offer.noted(first, first.url, "cli") is first
        now[0] = 1_801
        assert (await offer.noted(first, first.url, "cli")).meta


@pytest.mark.parametrize(
    "settings",
    [
        {"connected_any_site": {"enabled": True}},
        {"connected_any_site": {"enabled": False}},  # turned off by the person
        {"connected_browser": {"allow_mcp": False}},
        {"connected_browser": {"login_fallback_origins": ["https://docs.example.com"]}},
        {"connected_any_site": {"also_protect": ["shop.example"]}},
        {"policy": [{"host": "www.shop.example", "deny": True}]},
        {"policy": [{"host": "www.shop.example", "connected_browser": False}]},
        {"policy": [{"host": "www.shop.example", "retry_on_block": False}]},
    ],
)
async def test_a_decision_or_a_rule_of_the_person_is_not_questioned(
    settings: dict[str, object],
) -> None:
    page = _refused()
    assert await _offer(**settings).noted(page, SHOP, "mcp") is page


async def test_nothing_is_offered_where_it_cannot_be_turned_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _refused()
    monkeypatch.setattr(offers, "chrome_directories", list)
    assert await _offer().noted(page, SHOP, "mcp") is page
    monkeypatch.setattr(offers, "chrome_directories", lambda: [Path()])
    assert offers._can_be_turned_on()
    monkeypatch.setattr(sys, "platform", "win32")
    assert not offers._can_be_turned_on()


async def test_the_offer_stays_when_no_passage_answers_the_question() -> None:
    lamp = _denied().model_copy(
        update={"title": "Lamp", "markdown": "An oak lamp.", "url": "https://b.example/x"}
    )
    pages = (_refused(url="https://a.example/x"), lamp)
    noted = await _offer().first_noted(pages, [page.url for page in pages], "mcp")
    found = tuple(SearchResult(title="", url=page.url) for page in pages)
    search = SearchResponse(query="zebra population of Kenya", results=found)
    assert named_reply(search, noted, 4_000, source="mcp").text.count(COMMAND) == 1


async def test_one_reply_of_several_pages_carries_it_once() -> None:
    pages = (_denied(), _refused(url="https://a.example/x"), _refused(url="https://b.example/x"))
    urls = [page.url for page in pages]
    noted = await _offer().first_noted(pages, urls, "mcp")
    assert render_batch(noted, 2_000, None).count(COMMAND) == 1
    search = SearchResponse(
        query="lamp price", results=tuple(SearchResult(title="", url=url) for url in urls[1:])
    )
    named = await _offer().first_noted(pages[1:], urls[1:], "mcp")
    assert named_reply(search, named, 4_000, source="mcp").text.count(COMMAND) == 1


@pytest.mark.parametrize(("answer", "turned_on"), [("", 0), ("n", 0), ("y", 1), ("YES", 1)])
def test_setup_asks_once_and_takes_no_answer_as_no(
    answer: str, turned_on: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    done: list[str] = []
    lines: list[str] = []

    def reply(prompt: str) -> str:
        asked.append(prompt)
        return answer

    def turn_on() -> str:
        done.append("on")
        return "steps"

    monkeypatch.setattr("builtins.input", reply)
    monkeypatch.setattr(own_chrome, "turn_on", turn_on)
    monkeypatch.setattr(own_chrome, "chrome_directories", lambda: [tmp_path])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert own_chrome.should_ask(lines.append, ready=True) and not lines
    own_chrome.ask_own_chrome(lines.append)
    assert len(asked) == 1 and "[y/N]" in asked[0]
    assert len(done) == turned_on
    assert any("read pages as you" in line for line in lines)

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)  # an agent runs the setup
    assert not own_chrome.should_ask(lines.append, ready=True)
    assert COMMAND.strip("`") in lines[-1]
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    (tmp_path / "home").mkdir()  # already decided
    (tmp_path / "home/config.toml").write_text("[connected_any_site]\nenabled = false\n", "utf-8")
    count = len(lines)
    assert not own_chrome.should_ask(lines.append, ready=True) and len(lines) == count
