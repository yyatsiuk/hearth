"""Focused replies keep the rows that answer a question, and no more than it needs."""

from hearth.passage_blocks import blocks
from hearth.passage_ranking import rank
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


def test_a_matching_label_or_heading_keeps_the_short_values_below_it() -> None:
    # zoomcare.com clinic page: "Choose a date and time" and "#### Clinic hours" were
    # selected while the times and the hours under them were skipped.
    days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
    hours = "\n\n".join(f"{day}\n\n8 a.m. - 12 a.m." for day in days)
    faq = "\n\n".join(
        f"#### Question {n}\n\nWe do our best to provide same-day care at every clinic, and "
        f"most visits are available within two days of booking online, question {n}."
        for n in range(12)
    )
    page = (
        "# Clinic\n\nOpen late and on weekends for urgent care.\n\nChoose a date and time\n\n"
        "Afternoon (PDT)\n\n1:00 pm\n\n1:20 pm\n\n4:40 pm\n\nEvening (PDT)\n\n5:00 pm\n\n"
        f"5:40 pm\n\n#### Contact\n\n(844) 555-0100\n\n#### Clinic hours\n\n{hours}\n\n"
        f"## Frequently asked questions\n\n{faq}"
    )
    text = select(page, "[private text removed]", 1200).text
    assert "1:00 pm\n\n1:20 pm\n\n4:40 pm\n\nEvening (PDT)\n\n5:00 pm\n\n5:40 pm" in text
    assert "Monday\n\n8 a.m. - 12 a.m." in text and "Friday\n\n8 a.m. - 12 a.m." in text


def test_a_paragraph_printed_one_line_per_block_competes_whole() -> None:
    # nber.org w34255 (PDF): each printed line was its own block, so the line naming
    # "Figure 9" competed alone and the lines with its numbers, after a page break and
    # two floating captions, were skipped.
    lines = (
        "Figure 9 disaggregates four of the seven conversation topics into smaller groups",
        "and sums up messages of each type over a one-year period, which together show",
        "14",
        "<!-- page 17 -->",
        "Figure 7: Share of consumer messages broken down by high level conversation topic.",
        "15",
        "<!-- page 18 -->",
        "that 10.2% of all user messages and 36% of guidance messages are requests for",
        "tutoring, and 8.5% in total is general how-to advice on a variety of topics.",
    )
    filler = "\n\n".join(f"Paragraph {n} reports the survey method in detail." for n in range(80))
    page = f"# How people use chat\n\n{filler}\n\n" + "\n\n".join(lines) + f"\n\n{filler}"
    text = select(page, "Figure 9 sub-categories breakdown", 1500).text
    assert "Figure 9 disaggregates" in text and "10.2% of all user messages" in text
    assert "8.5% in total" in text


def test_a_question_for_numbers_is_not_answered_by_labels_without_any() -> None:
    # nber.org w34255: the category labels of a mapping table (28 words, no number) were
    # returned for a question asking for their shares.
    labels = ("Topic Conversation Category", "Seeking Information Specific Info")
    labels += ("Purchasable Products", "Cooking and Recipes", "Self-Expression Greetings")
    mapping = "\n\n".join(labels)
    shares = "Figure 9 shows the share of messages in each group: Writing 24%, Guidance 29%."
    filler = "\n\n".join(f"Paragraph {n} reports the survey method in detail." for n in range(80))
    page = f"# Topics\n\n{mapping}\n\n{filler}\n\n## Shares\n\n{shares}\n\n{filler}"
    text = select(page, "share of messages Specific Info Purchasable Products Cooking", 1500).text
    assert "Writing 24%" in text


def _rental(name: str, street: str, amenities: str, beds: str, price: str) -> str:
    photos = "".join(f"[Image: {name} - Photo {n} of 4]" for n in range(1, 5))
    return (
        f"{photos}\n\n-\n-\n-\n-\n\nRent special\n\n2h ago\n\n9.4\n\nExcellent\n\n"
        f"[{name}](https://example.com/b/{name.lower().replace(' ', '-')})\n\n"
        f"{street}, San Francisco, CA 00000\n\n{amenities}\n\n{beds}\n\n"
        f"1\u20132 baths\n\n{price}\n\n"
    )


def test_cards_written_as_lines_are_selected_by_the_fields_a_question_names() -> None:
    # zumper.com Example District rentals: the question named fields of the cards (beds,
    # laundry, price, address), not their titles, and got an average-rent table row.
    cards = (
        _rental("Example Building", "100 Example St", "In-unit laundry | Pool", "Studio\u20132 beds", "$3,739")
        + _rental("Example Building", "100 Example St", "In-unit laundry", "2 beds", "$7,300")
        + _rental("Example Building", "100 Example St", "In-unit laundry", "1 bed", "$6,890")
        + _rental("Example Building", "100 Example St", "In-unit laundry | Garage", "1\u20132 beds", "$5,268")
    )
    page = (
        "# Apartments for rent in Example District\n\n25 rentals available\n\n"
        f"{cards}## Average rent in Example District\n\n| Unit type | Average rent |\n| --- | --- |\n"
        "| 1 bedroom | $4,100/mo |\n| 2 bedroom | $6,469/mo |\n\n"
        + "Example District sits south of the ballpark along the bay. "
        * 30
    )
    excerpt = select(page, "2 bedroom in-unit laundry price sqft address", 30_000)
    assert "Example Building](https://example.com/b/mb360)\n" in excerpt.text
    assert "100 Example St, San Francisco, CA 00000 · In-unit laundry | Pool · Studio\u20132 beds" in (
        excerpt.text
    )
    assert "$7,300" in excerpt.text and "$5,268" in excerpt.text
    assert "Example Building" not in excerpt.text
    assert "[Image:" not in excerpt.text and "ballpark" not in excerpt.text


def test_a_labelled_list_is_one_passage() -> None:
    # irs.gov Working Families page in an evidence reply: 37% was shown, then the
    # 35% to 10% brackets were skipped; the list was ranked in three pieces and the
    # later pieces only repeated words already shown.
    rates = (37, 35, 32, 24, 22, 12, 10)
    brackets = "\n".join(
        f"- **{rate}%** for income **over ${rate * 1000:,}** (single) **or ${rate * 2000:,}** "
        "(married filing jointly)"
        for rate in rates
    )
    page = blocks(
        "# Tax provisions\n\n**Standard deduction for tax year 2026**\n\n- $32,200 for "
        "married couples filing jointly\n- $16,100 for single filers\n\n**Marginal rates for "
        f"tax year 2026**\n\n{brackets}\n\n## Overtime\n\nEmployers report overtime pay.",
        420,
    )
    ranked, _ = rank(page, "2026 income tax brackets single married filing jointly", 420, {})
    best = "\n".join(page[i].text for i in ranked[0].unit.indices)
    assert best.startswith("**Marginal rates") and all(f"**{rate}%**" in best for rate in rates)


def test_a_number_in_a_name_does_not_match_a_money_amount() -> None:
    # irs.gov Publication 15-T in an evidence reply: "401(k)" in the question matched
    # "$401" in wage-bracket rows, which then filled the reply with withholding amounts.
    rows = "\n".join(
        f"| ${n},{k:03d} | ${n + 1},000 | $401 | $380 |" for n in range(3, 9) for k in range(30)
    )
    page = (
        "# Withholding\n\n## Wage bracket table\n\n| Wage from | Wage to | Single | Joint |\n"
        f"| --- | --- | --- | --- |\n{rows}\n\n## Retirement plans\n\n"
        "Elective deferrals to a 401(k) plan are not subject to income tax withholding."
    )
    text = select(page, "2026 401(k) contribution limits", 1500).text
    assert "401(k) plan" in text and "$401" not in text
    # tsla-20260930 10-Q: "10" of "10-Q" matched the tranche and milestone numbered 10.
    milestones = "\n".join(f"| {n} | ${n * 50} billion of revenue |" for n in range(1, 13))
    filing = (
        f"# Form 10-Q\n\n## Milestones\n\n| Milestone # | Target |\n| --- | --- |\n{milestones}"
        "\n\n## Results\n\nNet income for the quarter was $804 million, down 42% from a year ago."
    )
    text = select(filing, "Tesla 10-Q net income quarter", 400).text
    assert "Net income for the quarter" in text and "| 10 |" not in text


def test_nothing_matched_returns_a_short_map_of_the_page() -> None:
    # redfin.com ZIP list, "days on market": no block matched and the reply was the
    # first 30,000 characters of the page.
    sections = "\n\n".join(
        f"## Homes on street {n}\n\nCard {n}: three beds, two baths, garden. " + "Detail. " * 600
        for n in range(8)
    )
    page = f"# Homes for sale\n\nUpdated daily.\n\n{sections}"
    excerpt = select(page, "days on market", 30_000)
    assert not excerpt.matched and excerpt.outline and len(excerpt.text) <= 1500
    assert "## Homes on street 0\n\nCard 0: three beds" in excerpt.text
    assert "## Homes on street 7" in excerpt.text and "Detail. Detail." not in excerpt.text
    # A page without headings shows its start, no longer than the map would be.
    flat = select(page.replace("## ", ""), "days on market", 30_000)
    assert not flat.outline and len(flat.text) <= 1500 and flat.text.startswith("# Homes")


def test_image_only_lines_are_left_out_of_a_focused_reply() -> None:
    photos = "[Image: Kitchen - Photo 1 of 4][Image: Kitchen - Photo 2 of 4]"
    page = (
        f"# Unit 4B\n\n{photos}\n\nRent is $3,200 a month.\n\n![floor plan](https://x.test/p.png)"
        "\n\n- [Image: Bedroom]\n\n[Image: Logo] [Apply now](https://x.test/apply)"
    )
    text = select(page, "rent per month", 30_000).text
    assert "Rent is $3,200" in text and "[Image: Kitchen" not in text
    assert "floor plan" not in text and "[Image: Bedroom]" not in text
    assert "[Apply now](https://x.test/apply)" in text
    assert "[Image: Kitchen" in select(page, "rent per month with photos", 30_000).text
