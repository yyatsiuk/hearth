"""A match on one line longer than the room is cut to the room, never returned empty."""

from hearth.answers.passages.select import select, selection


def _line(records: int = 80) -> str:
    items = ",".join(
        f'{{"name":"Currency {n}","code":"C{n:02d}","transfer":"{25000 + n}.00"}}'
        for n in range(records)
    )
    return f'{{"Count":{records},"Data":[{items}]}}'


def test_one_long_line_is_cut_to_the_room_and_says_where_it_goes_on() -> None:
    page = _line()
    assert len(page) > 4600
    chosen = selection(page, "currency transfer", 4600)
    excerpt = chosen.excerpt
    assert excerpt.matched and 0 < len(excerpt.text) <= 4600
    assert excerpt.text.startswith('{"Count":80')
    assert excerpt.budget_limited and excerpt.clipped
    assert "start" in excerpt.note
    # The cut block keeps its place in the page, so a reply can point at it.
    assert chosen.visible and chosen.visible[0].start == 0


def test_a_cut_line_respects_a_small_room_and_a_fitting_line_is_left_whole() -> None:
    page = _line()
    assert 0 < len(select(page, "currency transfer", 300).text) <= 300
    short = _line(3)
    assert select(short, "currency transfer", 4600).text == short
