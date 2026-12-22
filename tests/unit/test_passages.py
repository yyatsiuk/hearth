"""Question-directed excerpts over synthetic Markdown."""

import re

from hearth.answers.passages.select import select
from hearth.engine.content import content_units


def test_fit_and_unmatched_page_start() -> None:
    page = "# Guide\n\nFirst paragraph.\n\nMore words here.\n"
    assert select(page, "paragraph", len(page)).text == page
    miss = select(page, "copper", 30)
    assert not miss.matched and miss.text == "# Guide\n\nFirst paragraph.\n\n"
    assert miss.shown_words == content_units(miss.text) < miss.total_words == content_units(page)
    assert not select(page, "copper", len(page)).matched
    fenced = "~~~py\nfirst = 1\nsecond = 2\nthird = 3\n~~~"
    miss = select(fenced, "copper", 24)
    assert miss.text == "~~~py\nfirst = 1\n~~~" and len(miss.text) <= 24


def test_identifiers_heading_path_page_order_and_no_padding() -> None:
    filler = "the meadow is green " * 40
    page = (
        f"# Manual\n\n## Workers\n\nTaskGroup starts here.\n\n{filler}\n\nSet max_retries to three."
    )
    excerpt = select(page, "task group max retries", 400)
    assert excerpt.matched and excerpt.text.count("## Workers") == 1
    assert "# Manual" in excerpt.text and "meadow" not in excerpt.text
    assert re.search(r"TaskGroup.*160 words skipped.*max_retries", excerpt.text, re.S)
    assert len(excerpt.text) < 180 and excerpt.shown_words == 9


def test_quoted_phrase_and_rarity_outweigh_scattered_common_terms() -> None:
    noise = "\n\n".join(f"Queue {i} can drain a full bucket." for i in range(30))
    page = f"# Queue\n\n{noise}\n\n## Back pressure\n\nKeep the queue open during a full drain."
    excerpt = select(page, 'queue "full drain"', 95)
    assert "Keep the queue" in excerpt.text and "bucket" not in excerpt.text
    # The heading names both asked words, so its section answers although the text has neither.
    assert "Keep the queue" in select(page, "back pressure", 95).text
    specific = "Queue repair uses the zirconium latch."
    assert select(noise + "\n\n" + specific, "queue zirconium", 400).text == specific


def test_code_introduction_atomic_table_and_followup_sections() -> None:
    code = "````py\nprint('flush')\n\n# inside\n```\n````"
    table = "| Flush | Time |\n|---|---|\n" + "| night | midnight |\n" * 12
    page = f"# Guide\n\n## Flush\n\nRun this command:\n\n{code}\n\n## Timetable\n\n{table}"
    excerpt = select(page, "flush", 120)
    assert "Run this command:" in excerpt.text and code in excerpt.text
    assert "|---|" not in excerpt.text and excerpt.more == ("Timetable",)
    assert len(excerpt.text) <= 120
    intro = page.replace("Run this command:", "Background details. " * 30 + "Run this command:")
    assert "Run this command:\n\n" + code in select(intro, "print", 90).text
    whole_table = select(page, "midnight", len(table) + 30)
    assert table.rstrip() in whole_table.text


def test_late_answer_on_a_60000_character_page() -> None:
    field = "Rows carry the time, place and weather at each observation. "
    background = "\n\n".join(f"## Region {n}\n\n" + field * 8 for n in range(140))
    answer = "\n\n## Recovery\n\nThe consumer resumes from its durable checkpoint."
    page = background[: 60_000 - len(answer)] + answer
    assert len(page) == 60_000
    excerpt = select(page, "consumer checkpoint", 1500)
    assert excerpt.text == answer.strip() and excerpt.matched


def test_selects_the_plural_spelling_of_a_queried_phrase() -> None:
    story = "\n\n".join(
        f"The delivery committee met on day {n} to discuss planning." for n in range(12)
    )
    rule = "Freight vehicles weighing over eight tons must use delivery lanes."
    result = select(story + "\n\n" + rule, "delivery lane", 100)
    assert rule in result.text


def test_oversized_preformatted_transcript_returns_matching_paragraph() -> None:
    intro = "The next entry describes another day of work in the hills."
    answer = "The botanist recorded a yellow iris as the first flower of spring."
    body = "\n\n".join([intro] * 18 + [answer] + [intro] * 18)
    text = f"# Field notes\n\n```\n{body}\n```"
    excerpt = select(text, "first flower of spring", 160)
    assert answer in excerpt.text
    assert len(excerpt.text) <= 160
    assert excerpt.text.count("```") == 2
    assert excerpt.shown_words == content_units("# Field notes " + answer)
    typed = text.replace("```\n", "```python\n", 1)
    assert answer not in select(typed, "first flower of spring", 160).text
