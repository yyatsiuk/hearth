"""Behavior of question-directed ranking, independent of the page renderer."""

from hearth.answers.passages.select import select


def test_stronger_body_wins_at_either_end_of_the_page() -> None:
    weak = "The inlet valve is opened whenever the backup pump is running."
    strong = "The inlet valve relieves pressure by draining the return pipe."
    spacer = "Water flows through the station. " * 60
    for first, last in ((weak, strong), (strong, weak)):
        page = f"{first}\n\n{spacer}\n\n{last}"
        assert select(page, "inlet valve pressure", 92).text == strong


def test_title_and_broad_heading_cannot_promote_furniture() -> None:
    noise = "Phone edition\n\nScan to install\n\nAdvertisements"
    tip = "Read the serial number printed on the fuse."
    page = (
        f"# Thermal fuse\n\n## Thermal manual\n\n{noise}\n\n{tip}\n\n"
        f"### Support\n\n{noise}\n\n## Appendix\n\n" + "Dust and ash. " * 25
    )
    assert select(page, "thermal fuse", 260).text == "# Thermal fuse\n\n## Thermal manual\n\n" + tip
    assert not select(page, "thermal", 80).matched
    # Each candidate has the same body. Only a narrow, nearby heading can distinguish them.
    same = "Check the serial number printed on the case."
    scoped = f"## Thermal index\n\n{same}\n\n" + "Dust.\n\n" * 8 + f"## Thermal gauge\n\n{same}"
    assert select(scoped, "thermal serial", 72).text == "## Thermal gauge\n\n" + same
    # Both headings are narrow here. Move the identical hit farther from the first one.
    scoped = f"## Thermal index\n\n{'Dust. ' * 30}\n\n{same}\n\n## Thermal gauge\n\n{same}"
    scoped += "\n\n## Appendix\n\n" + "Glass.\n\n" * 8
    assert select(scoped, "thermal serial", 72).text == "## Thermal gauge\n\n" + same


def test_short_runs_and_configuration_examples_travel_together() -> None:
    intro = "Set the pump controls before startup:"
    commands = "RATE=3\n\nMODE=drain\n\nWAIT=5\n\nLOCK=on"
    setup = f"{intro}\n\n{commands}"
    steps = "Drain the inlet.\n\nLet it cool.\n\nDrain the tank."
    page = f"# Manual\n\n## Setup\n\n{setup}\n\n## Shutdown\n\n{steps}\n\n" + "Ash. " * 90
    excerpt = select(page, "pump drain", 240)
    assert setup in excerpt.text and steps in excerpt.text
    assert "Ash." not in excerpt.text
    gutter = page.replace(commands, "pump.cfg\n\n1\n\n2\n\n3\n\n4\n\n" + commands)
    excerpt = select(gutter, "pump drain", 240)
    assert intro in excerpt.text and commands in excerpt.text and "pump.cfg" not in excerpt.text
    lead = "Apply these settings:"
    for example in (
        "- Set the relay.\n- Close the lid.",
        "| Device | Pin |\n|---|---|\n| relay | 4 |",
    ):
        page = f"{lead}\n\n{example}\n\n" + "Ash. " * 60
        text = select(page, "relay", 100).text
        assert text.startswith(lead) and "relay" in text and "Ash." not in text

    # Read the problem, worked example and explanation as one passage.
    lead = "A relay latches.\n\nTry this:"
    code = "```\nrelay = true\n```"
    explanation = "The relay now stays closed when the input changes."
    passage = f"{lead}\n\n{code}\n\n{explanation}"
    assert select(passage + "\n\n" + "Dust. " * 40, "relay", 120).text == passage


def test_spare_budget_buys_new_query_terms_and_a_new_section() -> None:
    first = "A thermal relay opens the circuit when the winding becomes too hot."
    repeat = "Another thermal relay opens the circuit when the winding gets hot."
    fresh = "A latch permits a manual reset once the coil has cooled down."
    page = f"## Trip\n\n{first}\n\n" + "Ash. " * 34 + f"\n\n{repeat}\n\n## Restore\n\n{fresh}"
    excerpt = select(page, "thermal relay circuit reset", 183)
    assert first in excerpt.text and fresh in excerpt.text and repeat not in excerpt.text

    sibling = fresh.replace("A latch permits a manual reset", "A thermal relay opens the circuit")
    excerpt = select(page.replace(fresh, sibling), "thermal relay circuit", 187)
    assert first in excerpt.text and sibling in excerpt.text and repeat not in excerpt.text


def test_followups_skip_enclosing_sections_and_stop_at_four() -> None:
    def payload(name: str) -> str:
        return f"\n\n```text\nvalve {name}\n" + "0123456789" * 20 + "\n```"

    page = "Preface.\n\n# Manual" + payload("root")
    page += "".join(f"\n\n## Station {n}" + payload(str(n)) for n in range(6))
    assert select(page, "valve", 90).more == tuple(f"Station {n}" for n in range(4))


def test_one_specific_passage_leaves_the_rest_of_the_budget_unused() -> None:
    answer = "A zirconium spring isolates the thermal fuse during calibration."
    background = "Temperature is logged once a day."
    weak = "The fuse is visible behind the instrument panel."
    page = f"## Service\n\n{answer}\n\n" + f"{background}\n\n{weak}\n\n" * 12
    excerpt = select(page, "zirconium spring thermal fuse calibration", 550)
    assert excerpt.text == "## Service\n\n" + answer

    explanation = (
        "A fuse opens the circuit. Use a fuse rated for the motor when replacing the fuse."
    )
    links = "\n\n".join(
        f"## Shelf {n}\n\n[Fuse {n}](https://example.com/catalog/{n})" for n in range(15)
    )
    assert select(f"{explanation}\n\n{links}", "fuse", 350).text == explanation


def test_early_preference_for_comparable_matches_decays() -> None:
    early = "The relay keeps the alarm on until the motor has cooled."
    later = "The relay keeps the alarm on. A second relay can restart the alarm."
    spacer = "The wheel turns freely. " * 125
    page = f"{early}\n\n{spacer}\n\n{later}"
    assert select(page, "relay alarm", 75).text == early
    assert select(f"{spacer}\n\n{page}", "relay alarm", 75).text == later
    # Even a pair of partial matches can benefit if the full match cannot fit.
    example = "\n\n## Bench\n\n```text\nrelay alarm shutter threshold\n" + "release " * 24 + "\n```"
    assert select(page + example, "relay alarm shutter threshold", 75).text == early


def test_prose_neighbors_use_spare_budget_after_direct_matches() -> None:
    anchor = "The copper relay opens when the housing reaches its rated temperature."
    neighbor = "Allow it to cool completely before restoring power."
    next_one = "There is a second indicator beside the switch."
    direct = "The silver relay carries the load during the changeover."
    tail = "\n\n## Storage\n\n" + "Keep the cabinet dry. " * 16
    for paragraphs in ((neighbor, anchor), (anchor, neighbor, next_one)):
        first = "\n\n".join(paragraphs)
        page = f"## Trip\n\n{first}\n\n## Bypass\n\n{direct}{tail}"
        tight = select(page, "copper silver relay", 182)
        assert anchor in tight.text and direct in tight.text and neighbor not in tight.text
        roomy = select(page, "copper silver relay", 260)
        assert neighbor in roomy.text and next_one not in roomy.text and "cabinet" not in roomy.text
    furniture = ("Phone edition", "[Panel manual.](guide) [Read the log.](log)", "- Buy a spare.")
    for label in furniture:
        assert select(label + "\n\n" + anchor + tail, "copper", 260).text == anchor


def test_image_captions_do_not_count_as_matching_text() -> None:
    gallery = "[" + "[Image: Brass storm lantern]" * 5 + "](https://example.com/p/7)"
    answer = "The brass storm lantern burns nine hours on one filling."
    spacer = "Our shop also sells rope and canvas. " * 30
    page = f"{gallery}\n\n{spacer}\n\n{answer}"

    assert select(page, "brass storm lantern", 70).text == answer
    assert not select(f"{gallery}\n\n{spacer}", "brass storm lantern", 300).matched
