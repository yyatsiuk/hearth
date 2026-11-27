"""A list's items keep their date, time and price lines with their names."""

from hearth.passages import select


def _calendar() -> str:
    days = []
    for month, label in (("Nov", "November 2026"), ("Dec", "December 2026")):
        days.append(label)
        for n in range(1, 16):
            name = "Doja Cat" if (month, n) == ("Dec", 3) else f"Show {month} {n}"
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
    # msg.com calendar, 2026-11-26: filter labels and month names were shown and every
    # concert's date and time skipped ("145 of 1,273 words").
    text = select(_calendar(), "[private text removed]", 3000).text
    assert "Tue · 3 · Dec '26 · [Doja Cat](https://example.com/e/Dec3) · 4:00PM ET" in text
    assert "Show Nov" not in text
    # A named item comes first, with its own lines.
    text = select(_calendar(), "Doja Cat show time price", 1500).text
    assert "[Doja Cat](https://example.com/e/Dec3) · 4:00PM ET" in text


def test_a_label_over_several_lines_is_one_item_with_its_price() -> None:
    # broadway.com schedule, 2026-11-26: each date was shown and each "from $544.00",
    # written at the end of the link's label, was skipped.
    shows = "".join(
        f"[Hamilton\n\nRichard Rodgers Theatre\n\nSat, Dec {n}, 2026\n\n7:00pm\n\n"
        f"from ${300 + n}.00](https://example.com/e/{n})"
        for n in range(1, 25)
    )
    page = f"## Hamilton Schedule\n\n{shows}\n\n## About\n\n" + "The show runs nightly. " * 80
    text = select(page, "Dec 5 Saturday from price", 3000).text
    assert "Sat, Dec 5, 2026 · 7:00pm · from $305.00](https://example.com/e/5)" in text
