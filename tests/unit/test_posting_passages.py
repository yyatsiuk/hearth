from hearth.answers.passages.select import selection

BLOCK = (
    "**Job posting** Staff Backend Engineer, Agent Infrastructure\n"
    "- **Employer** Airbyte\n"
    "- **Place** San Francisco, California, USA\n"
    "- **Pay** USD 250,000-280,000 a year (the page's data; its head block agrees)\n"
    "- **Posted** 2026-11-21\n\n"
    "*Posting facts from this page's own JSON-LD, head block.*"
)
ROLE = "\n\n".join(
    f"## Part {n}\n\nYou will build agent infrastructure and distributed workflows, item {n}."
    for n in range(40)
)
OTHERS = "\n\n".join(
    f"### [Other Job {n}](https://jobs.example/j/{n})\n\nLos Angeles\n\n{n}00K-{n}30K Annually"
    for n in range(1, 4)
)
HEAD = "# Staff Backend Engineer\n\n250K-280K Annually"
PAGE = f"{BLOCK}\n\n{HEAD}\n\n{ROLE}\n\n## Similar Jobs\n\n{OTHERS}"


def test_a_pay_question_is_answered_from_the_posting_block() -> None:
    chosen = selection(PAGE, "pay salary range", 30_000).excerpt
    assert chosen.text.startswith(BLOCK) and chosen.matched
    assert "USD 250,000-280,000 a year" in chosen.text and len(chosen.text) < 1500
    assert "100K" not in chosen.text and not chosen.absent


def test_date_and_place_questions_also_find_the_block_and_others_read_on() -> None:
    for question in ("when was it posted", "where is the job located"):
        chosen = selection(PAGE, question, 30_000).excerpt
        assert chosen.text.startswith(BLOCK) and chosen.matched
    other = selection(PAGE, "distributed workflows item 7", 3_000).excerpt
    assert other.text.startswith(BLOCK) and "item 7" in other.text
