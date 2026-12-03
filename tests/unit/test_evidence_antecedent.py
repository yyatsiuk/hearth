"""A chosen paragraph that opens by referring back is shown with the paragraph before it."""

from hearth.answers.evidence.compose import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

URL = "https://example.com/manual"
QUESTION = "What happens when a relay scan detects a fault the monitor already filed?"
FILLER = "\n\n".join(f"Appendix note {i} about cabinet paint and crates." for i in range(30))


def _reply(markdown: str, budget: int) -> str:
    response = SearchResponse(
        query=QUESTION, results=(SearchResult(title="Manual", url=URL, snippet=""),)
    )
    return render(response, (page(URL, text=markdown),), QUESTION, budget)


def _page(opening: str) -> tuple[str, str, str]:
    cause = "Because the watcher keeps no copy of its findings, it cannot compare two records."
    effect = (
        f"{opening}, when a relay scan detects a fault that the monitor already filed, "
        "the scan files a second fault."
    )
    return cause, effect, f"# Manual\n\n## Faults\n\n{cause}\n\n{effect}\n\n{FILLER}"


def test_back_reference_brings_the_paragraph_it_refers_to() -> None:
    cause, effect, markdown = _page("As a result")
    reply = _reply(markdown, 1000)
    assert effect in reply and cause in reply
    assert reply.index(cause) < reply.index(effect)


def test_without_a_back_reference_the_paragraph_before_stays_out() -> None:
    cause, effect, markdown = _page("In practice")
    reply = _reply(markdown, 1000)
    assert effect in reply and cause not in reply


def test_a_paragraph_already_shown_is_not_shown_twice() -> None:
    cause, effect, markdown = _page("As a result")
    # The cause now matches the question on its own and is chosen before the effect.
    matching = cause.replace("watcher", "relay scan monitor")
    reply = _reply(markdown.replace(cause, matching), 1000)
    assert reply.count(matching) == 1 and effect in reply


def test_without_room_for_both_the_referring_paragraph_still_shows() -> None:
    cause, effect, markdown = _page("As a result")
    reply = _reply(markdown, len(_reply(markdown, 1000)) - len(cause) // 2)
    assert effect in reply and cause not in reply
