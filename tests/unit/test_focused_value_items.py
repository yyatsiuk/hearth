"""A list's items keep their date, time and price lines with their names."""

from hearth.answers.passages.select import select


def _calendar() -> str:
    days = []
    for month, label in (("Nov", "November 2026"), ("Dec", "December 2026")):
        days.append(label)
        for n in range(1, 16):
            name = "Zella Quist" if (month, n) == ("Dec", 3) else f"Show {month} {n}"
            days.append(
                f"Tue\n\n{n}\n\n{month} '26\n\n[[Image: {name}]](https://example.com/i/{n})\n\n"
                f"[{name}](https://example.com/e/{month}{n})\n\n{n % 12 + 1}:00PM ET"
            )
    filters = "\n".join(f"- {kind} Concerts[ ]" for kind in ("Rock", "Pop", "Jazz", "Latin"))
    return (
        "# Upcoming Events\n\nBrowse our calendar of concerts.\n\n### Filter\n\n"
        f"{filters}\n\n## Calendar\n\n" + "\n\n".join(days)
    )


def test_list_items_keep_their_date_and_time_with_their_names() -> None:
    # The filters share the query words, but only the concert entries give a date and time.
    text = select(_calendar(), "concerts December 2026 date time tickets from price", 3000).text
    assert "Tue · 3 · Dec '26 · [Zella Quist](https://example.com/e/Dec3) · 4:00PM ET" in text
    assert "Show Nov" not in text
    # A named item comes first, with its own lines.
    text = select(_calendar(), "Zella Quist show time price", 1500).text
    assert "[Zella Quist](https://example.com/e/Dec3) · 4:00PM ET" in text


def test_a_label_over_several_lines_is_one_item_with_its_price() -> None:
    # The price is on the last line of the same link label as the date.
    shows = "".join(
        f"[Brindlesong\n\nQuill Lantern Theatre\n\nSat, Dec {n}, 2026\n\n7:00pm\n\n"
        f"from ${300 + n}.00](https://example.com/e/{n})"
        for n in range(1, 25)
    )
    page = f"## Brindlesong Schedule\n\n{shows}\n\n## About\n\n" + "The show runs nightly. " * 80
    text = select(page, "Dec 5 Saturday from price", 3000).text
    assert "Sat, Dec 5, 2026 · 7:00pm · from $305.00](https://example.com/e/5)" in text
