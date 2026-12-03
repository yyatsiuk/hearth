"""A table larger than the budget still answers a question about one of its rows."""

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.ranking import answering_rows
from hearth.answers.passages.select import select
from hearth.engine.adapters.common import html_markdown


def _holdings(rows: int) -> str:
    lines = [
        "| 1 | [Apricot Works](https://example.com/h/apw/) | APW | 7.70% |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {i} | [Holding {i} Corp](https://example.com/h/h{i}/) | H{i} | 0.{i:03d}% |"
        for i in range(2, rows)
    ]
    lines.insert(40, "| 40 | [Marigold Foundry](https://example.com/h/mgf/) | MGF | 2.38% |")
    return "## Positions\n\nThe list is sorted by weight.\n\n" + "\n".join(lines)


def test_a_named_row_of_an_oversized_table_is_returned() -> None:
    source = _holdings(250)
    assert len(source) > 15_000

    excerpt = select(source, "Marigold MGF weight", 600)

    assert "| 40 | [Marigold Foundry](https://example.com/h/mgf/) | MGF | 2.38% |" in excerpt.text
    assert len(excerpt.text) <= 600


def test_a_table_that_fits_stays_whole() -> None:
    source = _holdings(8)

    excerpt = select(
        source + "\n\n" + "Closing remarks about the fund.\n\n" * 60, "Marigold MGF", 900
    )

    assert "Apricot Works" in excerpt.text and "Holding 5 Corp" in excerpt.text


def test_rows_naming_less_of_the_question_stay_out() -> None:
    # Every row shares ".com", and several share a word of the site the question names.
    sites = ["harbor", "juniper", "kestrel", "lantern", "marigold", "nettle", "orchard"]
    rows = [
        f"| {i} | [{name}.com](https://example.com/s/{name}) | {900 - i * 7}.{i}M |"
        for i, name in enumerate(sites * 12, 1)
    ]
    asked = "| 5 | [marigold-inn.com](https://example.com/s/marigold) | 865.5M |"
    assert rows[4] == asked.replace("marigold-inn.com", "marigold.com")
    rows[4] = asked
    source = "## Ranking\n\n| Rank | Site | Visits |\n| --- | --- | --- |\n" + "\n".join(rows)
    assert len(source) > 4000

    kept = answering_rows(blocks(source, 700), "marigold-inn.com visits", 700)

    assert [block.text for block in kept if block.kind == "table"] == [asked]
    assert asked in select(source, "marigold-inn.com visits", 700).text


def test_a_continuation_row_stays_with_the_row_that_labels_it() -> None:
    # One vehicle per three rows: the label row, then values and range with an empty label.
    rows = []
    for n, (name, mpg, cost) in enumerate(
        [("Heron 2.0 FWD", 40, "$1,350"), ("Heron 2.0 AWD", 37, "$1,500")] * 6
    ):
        rows += [
            f"| [{name}](https://example.com/v/{n}) 2.0 L, 4 cyl |  |  |",
            f"|  | {mpg} combined mpg | {cost} |",
            f"|  | {mpg * 14} miles total range |  |",
        ]
    header = "| Vehicle | Fuel economy | Annual fuel cost |\n| --- | --- | --- |\n"
    source = header + "\n".join(rows)
    assert len(source) > 1500

    reply = select(source, "Heron AWD combined mpg annual fuel cost", 500).text

    label = "| [Heron 2.0 AWD](https://example.com/v/1) 2.0 L, 4 cyl |  |  |"
    assert label + "\n|  | 37 combined mpg | $1,500 |" in reply
    # A values row may never appear without the vehicle it belongs to.
    assert "40 combined mpg" not in reply and len(reply) <= 500


def test_a_row_shared_by_tables_retains_its_own_price_basis_and_periods() -> None:
    def series(basis: str, amount: str) -> str:
        title = f"Table: Annual output. {basis} prices in coins¹."
        header = "| Region | 2031 | 2032 |\n| --- | --- | --- |"
        rows = [f"| District {i} | 2 300 | 5 600 |" for i in range(30)]
        rows.append(f"| North district, all outlets | {amount} | 89 |")
        return "\n\n".join(
            ("- Annual output", "  Download options", "  " + title, header + "\n" + "\n".join(rows))
        )

    summary = "| Region | 2031 | 2032 |\n| --- | --- | --- |\n| North district | 3.5% | 5% |"
    source = "\n\n".join([summary, series("Historic", "2 399"), series("Current", "1 234 567")])
    reply = select(source, "Current prices coins North district 2031", 450).text

    assert "Table: Annual output. Current prices in coins¹." in reply
    assert (
        "| Region | 2031 | 2032 |" in reply
        and "| North district, all outlets | 1 234 567 | 89 |" in reply
    )
    assert "2 399" not in reply and "3.5%" not in reply and len(reply) <= 450


def test_a_heading_inside_a_caption_identifies_the_table_for_a_row_query() -> None:
    header = "<tr><th>Region</th><th>2031</th><th>2032</th></tr>"
    summary = f"<table>{header}<tr><td>North district</td><td>3.5%</td><td>5%</td></tr></table>"

    def series(basis: str, amount: str) -> str:
        caption = f"<caption><h5>Annual output. {basis} prices in coins¹.</h5></caption>"
        rows = "".join(
            f"<tr><td>District {i}</td><td>2 300</td><td>89</td></tr>" for i in range(30)
        )
        north = f"<tr><td>North district, all outlets</td><td>{amount}</td><td>89</td></tr>"
        return f"<table>{caption}{header}{rows}{north}</table>"

    page = html_markdown(summary + series("Historic", "2 399") + series("Current", "1 234 567"), "")
    reply = select(page, "Current prices coins North district 2031", 450).text

    assert "##### Annual output. Current prices in coins¹." in reply
    assert "| Region | 2031 | 2032 |" in reply
    assert "| North district, all outlets | 1 234 567 | 89 |" in reply
    assert "Historic" not in reply and "3.5%" not in reply
