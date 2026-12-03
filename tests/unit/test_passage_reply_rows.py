"""Focus keeps values with the source labels and contexts that identify them."""

from hearth.answers.passages.history import History, remember
from hearth.answers.passages.select import select, selection


def test_summary_rows_keep_units_and_add_distinct_facts_from_the_lead() -> None:
    lead = (
        "On April 9, the company reported revenue for the quarter ended March 28 of "
        "$5.4 billion. For the quarter, audited gross margin was 27%."
    )
    segment = "- Services division revenue of $2.5 billion."
    source = (
        f"# Quarterly results\n\n{segment}\n\n{lead}\n\n**Quarterly summary**\n\n"
        "| **Audited** | **Audited** | **Audited** |\n| --- | --- | --- |\n"
        "| *($ in billions)* | **Q1 2025\\* ** | **Q1 2024** |\n"
        "| Revenue | $5.4 | $3.2 |\n| Gross margin | 27% | 25% |\n"
        "| Operating cost | $1.2 | $1.1 |\n"
        + "\nThe meeting will be broadcast over the internet.\n"
        * 40
    )

    reply = select(
        source, "total revenue Services division revenue audited gross margin quarter ended", 1000
    ).text

    assert segment in reply and lead in reply
    assert "| *($ in billions)* | **Q1 2025\\* ** | **Q1 2024** |" in reply
    assert len(reply) <= 1000
    assert "meeting will be broadcast" not in reply
    assert "Operating cost" not in reply


def test_named_rows_in_parallel_tables_beat_incidental_country_rows() -> None:
    header = "| Market | Stores Open as of Sep 27, 2026 |\n| --- | --- |\n"
    source = (
        f"Company-operated stores open as of Sep 27, 2026:\n\n{header}"
        "| U.S. | 24 |\n| Canada | 12 |\n| Denmark(1) | — |\n\n"
        f"Licensed stores open as of Sep 27, 2026:\n\n{header}"
        "| U.S. | 15 |\n| Canada | 4 |\n| Denmark (1) | 8 |\n\n"
        "| Market | Taxes as of Sep 27, 2026 |\n| --- | --- |\n"
        "| United States | $160 |\n| Canada | $120 |\n| Denmark | $70 |"
    )

    reply = select(source, "stores open as of Sep 27, 2026 United States Canada Denmark", 800)

    for row in ("U.S. | 24", "U.S. | 15", "Denmark(1) | —", "Denmark (1) | 8"):
        assert row in reply.text
    assert "| United States | $160" not in reply.text
    assert reply.text.count(header) == 2
    assert len(reply.text) <= 800


def test_oversized_table_rows_keep_column_periods_and_local_units() -> None:
    source = (
        "Values (in kilograms).\n\n---\n\n"
        "| **Cargo** | **Cargo** | **Cargo** |\n| --- | --- | --- |\n"
        "| *Unit* | **Winter** | **Summer** |\n"
        + "| Bolts | 24 | 22 |\n" * 40
        + "| Lantern | 17 | 14 |"
    )

    reply = select(source, "Lantern winter cargo", 200).text

    assert "Values (in kilograms)." in reply
    assert "| *Unit* | **Winter** | **Summer** |\n| Lantern | 17 | 14 |" in reply
    assert len(reply) <= 200


def test_requested_cohort_and_headed_metric_use_budget_together() -> None:
    source = (
        "## Characteristics\n\n| Attribute | Value |\n| --- | --- |\n"
        "| Fund total net assets as of 6/30/2025 | $2 billion |\n\n"
        "## Allocation\n\n### Holding details\n\n*as of 6/30/2025*\n\n---\n\n"
        "| Ticker | Holdings | % of fund |\n| --- | --- | --- |\n"
        "| D | Dogwood Inc | 6.4% |\n| C | Cedar Inc | 4.1% |\n| P | Pine Inc | 3.0% |\n\n"
        "## Expense ratio\n\n| Sample fund | 0.03% |\n| --- | --- |\n\n"
        + "Other fund documents describe a risk of losing part of an investment.\n\n"
        * 10
    )

    reply = select(
        source, "top 3 holdings percentage of fund total net assets expense ratio as of", 680
    ).text

    assert "$2 billion" in reply and "| Sample fund | 0.03% |" in reply
    assert all(f"{name} Inc" in reply for name in ("Dogwood", "Cedar", "Pine"))
    assert "*as of 6/30/2025*" in reply
    assert len(reply) <= 680


def test_requested_product_price_accompanies_a_long_specification() -> None:
    source = (
        "**Product** Finch Carrier\n- **Price** $99.20\n- **Reviews** 122\n\n"
        "*Product facts from visible price.*\n\n"
        + "The carrier is available in a variety of designs and colors.\n\n"
        * 40
        + "## Specifications\n\n"
        "The rear-facing weight limit is 35 lb. Do not use the carrier above this "
        "rear-facing weight limit, even if the harness appears to fit."
    )

    reply = select(source, "price rear-facing weight limit", 450).text

    assert "$99.20" in reply and "35 lb" in reply
    assert len(reply) <= 450


def test_rental_total_stays_with_the_matching_vehicle_class() -> None:
    source = (
        "[Image: Vehicle type: Economy - Sparrow or similar]\n\n"
        "Sparrow\n\nor similar Economy\n\nDepot: Seabury\n\nRent a Car\n\n$80\n\n"
        "Total\n\nOther Rentals\n\n$92\n\n"
        "[Image: Vehicle type: Intermediate - Falcon or similar]\n\n"
        "Falcon\n\nor similar Intermediate\n\nDepot: Seabury\n\nRent a Car\n\n$105\n\n"
        "Total\n\nOther Rentals\n\n$115"
    )

    reply = select(source, "midsize car total price Seabury", 600).text

    assert "Falcon" in reply and "Intermediate" in reply and "$105" in reply
    assert "$80" not in reply
    assert len(reply) <= 600


def test_pdf_timetable_keeps_split_station_times_and_service_labels() -> None:
    header = "## Monday, April 14\n\n41\n\nService Number\n\n42\n\n## Shore Route"
    source = (
        f"<!-- page 1 -->\n\n{header}\n\n"
        "8:42a\n\nSpruce Harbor (SPH)\n\n7:53p\n\n"
        "9:01a\n\nFirth Junction (FTJ)\n\n7:14p\n\n"
        f"<!-- page 2 -->\n\n{header}\n\n"
        "9:19a\n\nOar Bay (ORB)\n\n6:56p\n\n"
        "9:39a\n\nHollow Point (HPT)\n\n6:36p\n\n"
        + "Tickets for children are available at the station.\n\n"
        * 25
    )

    reply = select(source, "Spruce Harbor Hollow Point departure time", 550).text

    assert "8:42a\n\nSpruce Harbor (SPH)\n\n7:53p" in reply
    assert "9:39a\n\nHollow Point (HPT)\n\n6:36p" in reply
    assert "41\n\nService Number\n\n42" in reply
    assert "1 -->" in reply and "2 -->" in reply
    assert "Firth Junction" not in reply and len(reply) <= 550


def test_timetable_prefers_a_named_service_over_an_earlier_route() -> None:
    def timetable(page: int, first: int, second: int, time: str) -> str:
        return (
            f"<!-- page {page} -->\n\n# Monday, April 14\n\n"
            f"{first}\n\nService Number\n\n{second}\n\n# Shore Route\n\n"
            f"{time}\n\nSpruce Harbor (SPH)\n\n7:53p\n\n"
            "9:01a\n\nFirth Junction (FTJ)\n\n7:14p\n\n"
        )

    source = timetable(1, 11, 12, "8:42a") + timetable(2, 21, 22, "8:54a")
    reply = select(source, "Spruce Harbor Firth Junction departure time service number 21", 500)

    assert "8:54a" in reply.text and "8:42a" not in reply.text
    assert "21\n\nService Number\n\n22" in reply.text


def test_timetable_service_does_not_extend_through_a_new_heading() -> None:
    source = (
        "<!-- page 1 -->\n\n# Monday, April 14\n\n11\n\nService Number\n\n12\n\n"
        "## Shore Route\n\n8:42a\n\nSpruce Harbor (SPH)\n\n7:53p\n\n"
        "9:01a\n\nFirth Junction (FTJ)\n\n7:14p\n\n"
        "## Bus Connections\n\n10:45a\n\nOar Bay (ORB)\n\n8:50p\n\n"
        "11:04a\n\nHollow Point (HPT)\n\n9:01p\n\n"
    )
    reply = select(source, "Oar Bay Hollow Point departure time", 180).text

    assert "Service Number" not in reply


def test_an_italic_data_row_does_not_become_an_oversized_tables_header() -> None:
    source = (
        "| Item | Description |\n| --- | --- |\n"
        "| *Lantern* | *Portable worklight* |\n" + "| Bolt | Attaches the mounting bracket |\n" * 19
    )
    reply = select(source, "Lantern", 185)

    assert "| *Lantern* | *Portable worklight* |" in reply.text
    assert reply.matched


def test_a_rental_total_cannot_cross_a_linked_result_image() -> None:
    source = (
        "[Image: Falcon]\n\nFalcon\n\nor similar Intermediate\n\nUnavailable\n\n"
        "[[Image: Sparrow]](https://example.com/sparrow)\n\n"
        "Sparrow\n\nEconomy class\n\nSparrow Rentals\n\n$80\n\nTotal"
    )
    reply = selection(source, "midsize car total price", 500)

    # The whole page can fit, but the unavailable result must never be synthesized
    # into a single record that combines it with the following rental's total.
    assert not any("Falcon" in block.text and "$80" in block.text for block in reply.visible)


def test_declared_price_gets_the_room_when_both_prices_do_not_fit() -> None:
    source = (
        "**Product** Finch Carrier\n"
        "- **Displayed price** USD 18.22\n"
        "- **Declared price** USD 22.00\n\n"
        + "The carrier is available in several designs and colors.\n\n"
        * 5
    )
    reply = select(source, "declared price", 44).text

    assert "USD 22.00" in reply and "USD 18.22" not in reply


def test_batch_price_history_is_local_to_the_product() -> None:
    history: History = {}
    body = "\n- **Price** $99.20\n\n" + "The carrier is available in several colors.\n\n" * 10
    first = selection("**Product** Finch Carrier" + body, "price", 100, seen=history)
    remember(history, first.visible, "https://example.com/finch")
    second = selection("**Product** Heron Carrier" + body, "price", 100, seen=history)

    assert "$99.20" in second.excerpt.text


def test_two_requested_table_headings_preserve_equal_rows_in_their_scopes() -> None:
    table = "| Component | Count |\n| --- | --- |\n| Lantern | 24 |"
    source = f"# Hardware\n\n## Domestic assembly\n\n{table}\n\n## Overseas assembly\n\n{table}"
    reply = select(source, "Lantern Domestic assembly Overseas assembly", 280).text

    assert "## Domestic assembly" in reply and "## Overseas assembly" in reply
    assert reply.count("| Lantern | 24 |") == 2


def test_parallel_tables_do_not_report_a_negative_gap_for_their_captions() -> None:
    header = "| Region | Stores |\n| --- | --- |\n"
    source = (
        f"Company-operated stores open across all international markets:\n\n{header}"
        "| Denmark | 11 |\n\n"
        f"Licensed stores:\n\n{header}"
        "| Denmark | 4 |"
    )
    reply = select(source, "Denmark stores", 500).text

    assert "| Denmark | 11 |" in reply and "| Denmark | 4 |" in reply
    assert "words skipped" not in reply


def test_oversized_row_history_distinguishes_units() -> None:
    history: History = {}
    table = (
        "| Item | Weight |\n| --- | --- |\n"
        "| Green Portable Lantern With Spare Holder | 24 |\n" + "| Bolt | 1 |\n" * 20
    )
    first = selection("Values (in kilograms).\n\n" + table, "Lantern warehouse notes", 195)
    remember(history, first.visible, "https://example.com/kilograms")
    second = selection(
        "Values (in grams).\n\n" + table, "Lantern warehouse notes", 195, seen=history
    )

    assert "Values (in grams)." in second.excerpt.text and "| 24 |" in second.excerpt.text
