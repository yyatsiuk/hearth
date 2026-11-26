"""Focused replies keep the rows that answer a question, and no more than it needs."""

from hearth.passages import select


def _holdings(count: int) -> str:
    rows = "\n".join(f"| {n} | SYM{n} | Company {n} | {30 - n}.00% |" for n in range(1, count + 1))
    return (
        "# Fund holdings\n\nThe fund holds 3,500 stocks.\n\n## Top 25 Holdings\n\n"
        "Updated Oct 31, 2026\n\n| No. | Symbol | Name | % Weight |\n| --- | --- | --- | --- |\n"
        f"{rows}\n\n## Sectors\n\n" + "Technology is the largest sector. " * 20
    )


def test_a_counted_request_keeps_the_first_rows_of_the_table_it_names() -> None:
    # stockanalysis.com VTI holdings, 2026-11-26: "top 10" picked the row numbered 10.
    excerpt = select(_holdings(25), "[private text removed]", 30_000)
    assert "| 1 | SYM1 |" in excerpt.text and "| 10 | SYM10 |" in excerpt.text
    assert "SYM11 " not in excerpt.text and excerpt.omitted_rows == 15
    assert "Updated Oct 31, 2026" in excerpt.text and "sector" not in excerpt.text
    # A number that is not a count still names its row.
    assert "SYM11 " not in select(_holdings(25), "holding 10 weight", 30_000).text


def test_a_list_request_keeps_the_whole_table_its_caption_names() -> None:
    names = ("Art", "Books", "Health and Fitness", "Local", "Travel", "Work and Career")
    rows = "\n".join(f"| {name} | About {name.lower()}. |" for name in names)
    page = (
        "# Copilot usage\n\n" + "We studied many conversations over nine months. " * 30 + "\n\n"
        "Table 1: Conversation topics and descriptions\n\n| Topic | Description |\n"
        f"| --- | --- |\n{rows}\n\n" + "Usage shifts by device and hour of the day. " * 30
    )
    for query in ("topics list Health and Fitness Local Travel", "Table 1 Local Travel"):
        excerpt = select(page, query, 30_000)
        assert all(f"| {name} |" in excerpt.text for name in names)
        assert "nine months" not in excerpt.text


def test_a_numbered_caption_brings_the_tables_below_it() -> None:
    # arxiv.org/html/2512.11879v1: "Table 2: ..." was shown, its rows skipped, and the
    # caption had been joined to Table 1 above it as if it explained that table.
    first = "\n".join(f"| Topic {n} | About topic {n}. |" for n in range(12))
    second = "\n".join(f"| Goal {n} | Helping with goal {n}. |" for n in range(11))
    ranks = "| Rank | Goal |\n| --- | --- |\n| 1 | Searching |\n| 2 | Advice |"
    filler = "\n\n".join(f"Paragraph {n} on usage by hour of the day." for n in range(60))
    page = (
        f"# Usage\n\n{filler}\n\nTable 1: Conversation topics\n\n| Topic | Description |\n"
        f"| --- | --- |\n{first}\n\nTable 2: Conversation intents and descriptions. Bold "
        f"marks the name.\n\n| Goal | Description |\n| --- | --- |\n{second}\n\n"
        f"Table 3: General ranks.\n\n| Rank | Domain |\n| --- | --- |\n| 1 | Tech |\n\n"
        f"{ranks}\n\n{filler}"
    )
    excerpt = select(page, "intents", 1500)
    assert "Table 2: Conversation intents" in excerpt.text
    assert "| Goal 0 |" in excerpt.text and "| Goal 10 |" in excerpt.text
    assert "Topic" not in excerpt.text
    excerpt = select(page, "general ranks", 1500)
    assert "| 1 | Tech |" in excerpt.text and "| 2 | Advice |" in excerpt.text
