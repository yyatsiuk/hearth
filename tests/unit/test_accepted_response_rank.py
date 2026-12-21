"""The marked writer's complete response, including sibling headings, is the ranking unit."""

from hearth.answers.passages.accepted import accepted_reply
from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.select import select

TITLE = "Why does the copper latch jam after cooling?"
QUESTION = "# " + TITLE + "\n\n**Reader** · score 3 · 2024-05-01\n\n"
ACCEPTED = (
    "## Accepted answer\n\n**Writer** · score 4 · 2024-05-02\n\nA pin bends.\n\n"
    "## Inspection\n\n- Inspect the rear pin.\n- Lubricate each contact.\n\n"
    "```text\npin = straight\n```"
)
ANOTHER = (
    "\n\n- **Visitor** · score 2 · 2024-05-03\n  Comment from another writer."
    "\n\n## Answer\n\n**Engineer** · score 1 · 2024-05-04\n\n"
    "A copper latch can also jam after cooling because the bolt shifts."
)


def test_page_question_reserves_whole_attributed_response_across_headings() -> None:
    filler = "\n\n".join("Cooling the copper latch after repairs. " + str(n) for n in range(55))
    page = QUESTION + filler + "\n\n" + ACCEPTED + ANOTHER
    source = blocks(page, 900)
    marked = [source[i].text for i in accepted_reply(source, TITLE)]
    assert "A pin bends." in marked and "```text\npin = straight\n```" in marked
    assert all("Visitor" not in b and "Engineer" not in b for b in marked)
    reply = select(page, TITLE, 900)
    assert "A pin bends." in reply.text and "- Lubricate each contact." in reply.text
    assert "```text\npin = straight\n```" in reply.text and len(reply.text) <= 900
    assert "the bolt shifts" in reply.text


def test_other_question_and_unattributed_heading_do_not_reserve_a_response() -> None:
    page = QUESTION + ACCEPTED + ANOTHER
    assert not accepted_reply(blocks(page, 1024), "When does the copper latch jam after cooling?")
    assert not accepted_reply(blocks(page, 1024), "Why does the copper latch jam after polishing?")
    unmarked = page.replace("**Writer** · score 4 · 2024-05-02", "An ordinary instruction.")
    assert not accepted_reply(blocks(unmarked, 1024), TITLE)


def test_oversized_answer_leaves_the_matching_passage_eligible() -> None:
    lead = "\n\n".join(f"Wrap the replacement carrier from crate {n} in wool." for n in range(26))
    page = (
        QUESTION
        + ACCEPTED.replace(
            "A pin bends.",
            lead + "\n\nCooling jams the copper latch because the blue stop pin is bent.",
        )
        + ANOTHER
    )
    assert "the blue stop pin is bent" in select(page, TITLE, 520).text


def test_opposite_question_does_not_prioritize_the_marked_response() -> None:
    page = (QUESTION + ACCEPTED + ANOTHER).replace("latch jam", "latch not jam", 1)
    assert not accepted_reply(blocks(page, 800), TITLE)


def test_authors_own_headings_do_not_separate_the_question_from_its_response() -> None:
    notes = "# Background\n\nObservations from the factory floor.\n\n"
    assert accepted_reply(blocks(QUESTION + notes + ACCEPTED, 1024), TITLE)
    other = "# How are they stored?\n\n**Shipper** · score 2 · 2024-04-06\n\n"
    assert not accepted_reply(blocks(QUESTION + other + ACCEPTED, 1024), TITLE)
