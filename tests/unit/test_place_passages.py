from hearth.answers.passages.select import select

FACTS = (
    "**Place** Corner Clinic (MedicalClinic)\n"
    "- **Address** 517 S Lamar Blvd, Austin, TX 78704\n"
    "- **Phone** 512-555-8055\n"
    "- **Hours** Mon-Sat 8:00-20:00 · Sun 8:00-17:00\n\n"
    "*Place facts from this page's own structured data (JSON-LD).*"
)
SERVICES = "\n\n".join(
    f"## Service {n}\n\nWe offer treatment number {n} for minor injuries and illnesses today."
    for n in range(60)
)


def test_a_place_pages_own_facts_lead_a_focused_reply() -> None:
    markdown = f"{FACTS}\n\n# Corner Clinic\n\n{SERVICES}"
    reply = select(markdown, "phone hours today", 2500)
    assert reply.text.startswith(FACTS)
    assert "Service" in reply.text and len(reply.text) <= 2500


def _page(*parts: str) -> str:
    return "\n\n".join(("# South Austin clinic", *parts, SERVICES))


def test_a_question_for_a_day_keeps_the_whole_week_of_hours() -> None:
    markdown = _page(
        "Phone\n\n(512) 555-3627",
        "Hours of Operation",
        "Monday \u2013 Friday 8:00 am \u2013 7:00 pm",
        "Saturday 9:00 am \u2013 5:00 pm",
        "Sunday 12:00 pm \u2013 5:00 pm",
        "Draw Station",
        "Available during clinic hours",
    )
    reply = select(markdown, "hours Sunday", 1500).text
    week = (
        "Monday \u2013 Friday 8:00 am \u2013 7:00 pm\n\n"
        "Saturday 9:00 am \u2013 5:00 pm\n\nSunday 12:00 pm"
    )
    assert "Hours of Operation\n\n" + week in reply


def test_hours_lists_and_tables_come_with_a_focused_record() -> None:
    days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    week = "\n\n".join(f"{d}\n\n{'1:00PM' if d == 'Sunday' else '8:00AM'} - 6:00PM" for d in days)
    markdown = _page(
        f"### Regular Hours\n\n{week}",
        "### Upcoming Holidays and Closures\n\nThanksgiving Holidays\n\n"
        "Thursday, November 26, 2026 - Friday, November 27, 2026\n\nClosed All Day",
        "## Children's Room Hours\n\n| Monday \u2013 Thursday | 10 AM - 8 PM |\n| --- | --- |\n"
        "| Sunday | 1 PM - 6 PM |",
    )
    reply = select(markdown, "hours closed Thanksgiving holiday", 3000).text
    # "Thursday" is also in the holiday line; the list keeps its own.
    for line in ("Thursday\n\n8:00AM - 6:00PM", "Sunday\n\n1:00PM - 6:00PM", "Closed All Day"):
        assert line in reply
    assert "| Sunday | 1 PM - 6 PM |" in reply
    # Without a question about hours or days, the lists compete as before.
    assert "Children's Room" not in select(markdown, "treatment number 7", 600).text


def test_a_value_keeps_its_as_of_line_and_its_label() -> None:
    markdown = _page(
        "Today's AAA\nNational Average",
        "$3.5554",
        "Price as of\n11/26/26",
        "Today's AAA\nCalifornia Avg.",
        "$5.3872",
        "Price as of\n11/26/26",
        "1.00 USD = 159.28789319 JPY",
        "Mid-market rate at 21:16 UTC",
    )
    reply = select(markdown, "California average gas price today", 1200).text
    assert "California Avg.\n\n$5.3872\n\nPrice as of\n11/26/26" in reply
    reply = select(markdown, "USD JPY rate updated UTC", 1200).text
    assert "1.00 USD = 159.28789319 JPY\n\nMid-market rate at 21:16 UTC" in reply


def test_an_address_stays_with_the_name_selected_before_it() -> None:
    markdown = _page(
        "Quill Lantern Pharmacy", "1701 Wexmoor St", "Quillmere, CO 00000", "Open 24 hours"
    )
    reply = select(markdown, "Quill Lantern pharmacy", 1200).text
    assert "Quill Lantern Pharmacy\n\n1701 Wexmoor St\n\nQuillmere, CO 00000" in reply


def test_a_closure_notice_comes_with_a_question_about_today() -> None:
    notice = (
        "All field offices will be closed Thursday, November 26 and Friday, November 27 "
        "in observance of Thanksgiving Day."
    )
    markdown = "\n\n".join(("# Field office", SERVICES[:3000], notice, SERVICES[3000:]))
    reply = select(markdown, "is the office open today", 1500).text
    assert notice in reply
    assert notice not in select(markdown, "treatment number 7 injuries", 600).text
