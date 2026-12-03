"""A question about a grid of listing cards gets the matching cards, not their photo captions."""

from hearth.answers.passages.select import selection

_SIDEBAR = "### Show only\n\n" + "".join(f"Brand {i}\n\n({i})[ ]\n\n" for i in range(40))


def _card(n: int, model: str, price: str, distance: str, town: str) -> str:
    url = f"https://example.com/listing/{n}"
    caption = f"[Image: Teal 2019 Larkspur {model}]"
    return (
        f"- [Used 2019 Larkspur {model}]({url})\n\n"
        "  1 of 4\n\n"
        f"    [{caption * 4}]({url})\n\n"
        "  1.\n  2.\n  3.\n  4.\n\n"
        f"  {price}\n\n  {distance}\n\n  Harbor Cycles\n\n  4.5\n\n  {town}\n\n"
        f"  [Check Availability]({url}?lead=1)\n\n  [ ] Compare\n"
    )


_GRID = (
    "# Used 2019 Larkspur bikes near Portland\n\n"
    + _SIDEBAR
    + _card(1, "Road", "$980", "8,100 mi.", "Salem, OR (40 mi)")
    + _card(2, "Trail", "$1,250", "12,400 mi.", "Eugene, OR (90 mi)")
    + _card(3, "City", "$640", "3,200 mi.", "Bend, OR (120 mi)")
    + _card(4, "Trail", "$1,190", "15,020 mi.", "Salem, OR (40 mi)")
    + _card(5, "Road", "$1,020", "9,900 mi.", "Medford, OR (210 mi)")
    + _card(6, "Trail Pro", "$1,700", "2,050 mi.", "Bend, OR (120 mi)")
)


def test_matching_listing_cards_come_back_as_compact_records() -> None:
    query = "2019 Larkspur Trail price miles"
    reply = selection(_GRID, query, 1200).excerpt

    assert (
        "- [Used 2019 Larkspur Trail](https://example.com/listing/2)\n"
        "  $1,250 · 12,400 mi. · Harbor Cycles · 4.5 · Eugene, OR (90 mi)"
    ) in reply.text
    assert "$1,190 · 15,020 mi." in reply.text and "$1,700 · 2,050 mi." in reply.text
    # Captions, carousel dots, counters and the repeated controls are not attributes.
    for noise in ("[Image:", "1 of 4", "1.\n", "Check Availability", "Compare"):
        assert noise not in reply.text
    assert "Road" not in reply.text and "City" not in reply.text
    assert len(reply.text) <= 1200

    # Matching cards that do not fit are counted for the reply's omitted-items note.
    tight = selection(_GRID, query, 300).excerpt
    assert "$1,250" in tight.text and "$1,190" not in tight.text
    assert tight.omitted_items == 2 and len(tight.text) <= 300


def test_cards_hold_their_place_against_a_trim_table_and_a_price_paragraph() -> None:
    # The page also has a trim table whose row names carry the trim code, and an
    # overview paragraph that names "price" and "miles" without listing a single bike.
    trims = (
        "| Style | Style |\n| --- | --- |\n"
        "| [Comp Build (GT)](https://example.com/trims/1) "
        "| [Base Build (SL)](https://example.com/trims/2) |\n"
        "| Starting at $1,900 | Starting at $1,400 |"
    )
    about = (
        "## About the 2019 Larkspur\n\n"
        "The 2019 Larkspur GT price depends on the miles ridden, the parts and the region."
    )
    page = (
        "# Used 2019 Larkspur bikes near Portland\n\n"
        + _SIDEBAR
        + _card(1, "GT", "$1,250", "12,400 mi.", "Eugene, OR (90 mi)")
        + _card(2, "SL", "$980", "8,100 mi.", "Salem, OR (40 mi)")
        + _card(3, "GT", "$1,190", "15,020 mi.", "Bend, OR (120 mi)")
        + _card(4, "SL", "$1,020", "9,900 mi.", "Medford, OR (210 mi)")
        + f"\n{about}\n\n## Larkspur trims\n\n{trims}\n"
    )

    reply = selection(page, "2019 Larkspur GT price miles", 900).excerpt.text

    assert "$1,250 · 12,400 mi." in reply and "$1,190 · 15,020 mi." in reply
    assert "Starting at" not in reply and "depends on" not in reply


def test_an_activity_timeline_is_not_a_listing() -> None:
    # Each event links its author, and the bot's name shares one word with the question.
    events = "".join(
        f"{n}. [harbor-bot](https://example.com/apps/harbor-bot)\n\n"
        f"   added · triage/accepted Indicates an issue is ready · {n}d ago\n\n"
        f"   removed · needs-triage · {n}d ago\n\n"
        for n in range(1, 6)
    )
    page = (
        "# Harbor pods stuck in terminating state #4211\n\n## Description\n\n"
        "Pods stay in Terminating after the node is lost until an admin removes the finalizer."
        "\n\n" + "Logs and reproduction steps follow. " * 40 + "\n\n## Activity\n\n" + events
    )

    reply = selection(page, "harbor pods stuck terminating finalizer issue", 300).excerpt.text

    assert "harbor-bot" not in reply and "Terminating after the node" in reply


def test_a_spec_row_keeps_its_place_against_a_grid_of_accessories() -> None:
    # The product's own table answers; a related-items grid only shares the product name.
    accessories = "".join(
        f"- [Larkspur GT {name}](https://example.com/acc/{n})\n\n  ${n}9.00\n\n  4.{n} stars\n\n"
        for n, name in enumerate(("spare battery", "pedal set", "bottle cage", "rear rack"), 1)
    )
    page = (
        "# Larkspur GT electric bike\n\n"
        "| Spec | Value |\n| --- | --- |\n| Frame size | 54 cm |\n| Battery life | 6 hours |\n\n"
        + "Assembly notes and care advice. " * 60
        + "\n\n## Similar items\n\n"
        + accessories
    )

    reply = selection(page, "Larkspur GT battery life", 400).excerpt.text

    assert "| Battery life | 6 hours |" in reply and "spare battery" not in reply


def test_category_links_above_the_cards_do_not_hide_the_grid() -> None:
    # A results page can list a few shortcut links in the same section before its cards.
    shortcuts = "".join(f"- [Larkspur {kind}](https://example.com/c/{kind})\n\n" for kind in "ABCD")
    page = (
        "# Larkspur bikes\n\n## Results (12)\n\n"
        + shortcuts
        + _card(1, "GT", "$1,250", "12,400 mi.", "Eugene, OR (90 mi)")
        + _card(2, "SL", "$980", "8,100 mi.", "Salem, OR (40 mi)")
        + _card(3, "GT", "$1,190", "15,020 mi.", "Bend, OR (120 mi)")
        + "\nFooter links and legal text. " * 60
    )

    reply = selection(page, "2019 Larkspur GT price", 600).excerpt.text

    assert "$1,250 · 12,400 mi." in reply and "$1,190 · 15,020 mi." in reply
