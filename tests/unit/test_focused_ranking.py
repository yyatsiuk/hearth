"""Passage coverage and the point at which a question has enough evidence."""

from hearth.passage_blocks import blocks
from hearth.passage_ranking import Candidate, Terms, choose, rank


def _chosen(markdown: str, query: str) -> list[str]:
    page = blocks(markdown, 30000)
    ranked, evidence = rank(page, query, 30000, {}, focused=True)
    found: list[str] = []

    def take(candidate: Candidate) -> Terms:
        found.append(" ".join(page[i].text for i in candidate.unit.indices))
        return frozenset(candidate.terms)

    choose(ranked, evidence.weights, take, focused=True)
    return found


def test_common_term_cannot_fill_remaining_room() -> None:
    background = "\n\n".join(f"## Topic {i}\n\nThe drum turns again and again." for i in range(12))
    page = background + "\n\n## Bearings\n\nA drum bearing needs oil before fitting."
    answer = _chosen(page, "What does the drum bearing need?")
    assert answer == ["A drum bearing needs oil before fitting."]
    assert answer == _chosen(page, "drum bearing")


def test_single_common_term_still_has_an_answer() -> None:
    page = "## Drum\n\nThe drum carries the load.\n\n## Workbench\n\nThe drum sits here."
    assert _chosen(page, "drum") == ["The drum carries the load."]


def test_two_facets_keep_both_even_under_separate_headings() -> None:
    page = (
        "## Assembly\n\nA drum bearing needs oil before fitting.\n\n"
        "## Mount\n\nThe mounting bracket takes two bolts.\n\n"
        "## Inventory\n\nA drum is stored here."
    )
    assert set(_chosen(page, "drum bearing and mounting bracket")) == {
        "A drum bearing needs oil before fitting.",
        "The mounting bracket takes two bolts.",
    }


def test_identifier_parts_do_not_vote_as_independent_topics() -> None:
    page = (
        "## Other notes\n\nThe pause interval in seconds is the period of a cycle.\n\n"
        "## Defaults\n\nSet pauseIntervalSeconds to five."
    )
    assert _chosen(page, "How do I set pauseIntervalSeconds?") == [
        "Set pauseIntervalSeconds to five."
    ]


def test_a_subject_only_linked_does_not_borrow_another_subjects_value() -> None:
    elsewhere = "## Other tools\n\nThe clamp has a weight of 6 kg."
    link = "- [Caliper](caliper)"
    page = f"{elsewhere}\n\n## Catalogue\n\n{link}"
    assert _chosen(page, "What is the weight of Caliper?") == [link]
    measured = "- [Caliper](caliper) weight 2 kg"
    assert _chosen(page.replace(link, measured), "What is the weight of Caliper?") == [measured]


def test_a_phrase_named_as_an_option_beats_its_separate_words() -> None:
    separated = "A brush belonging to a damaged lamp requires a soft cloth."
    phrase = "Choose the `SOFT BRUSH` option for varnished surfaces."
    page = f"## Handle\n\n{separated}\n\n## Settings\n\n{phrase}"
    assert _chosen(page, "What does SOFT BRUSH do?") == [phrase]


def test_a_subscript_can_name_the_variable_in_a_question() -> None:
    page = "## Counts\n\nThe total number of rows is 31.\n\n## Rows\n\nSet x<sub>rows</sub> = 12."
    assert _chosen(page, "number of rows x_rows") == ["Set x<sub>rows</sub> = 12."]


def test_question_phrasing_adds_no_topics_across_languages() -> None:
    for question, keys in (
        ("Welche Größe hat der Filter?", "Größe Filter"),
        ("Quel est le débit du filtre?", "débit filtre"),
        ("¿Cuál es el flujo del filtro?", "flujo filtro"),
        ("Какой расход у фильтра?", "расход фильтра"),  # noqa: RUF001 (Russian)
        ("真空管の電圧は何ですか", "真空管 電圧"),
        ("真空管的电压是多少", "真空管 电压"),
    ):
        answer = " — ".join(keys.split())
        filler = question.replace(keys.split()[0], "").replace(keys.split()[1], "")
        page = f"## Setup\n\n{answer}\n\n## Elsewhere\n\n{filler}\n\n## Appendix\n\nDone."
        assert _chosen(page, question) == _chosen(page, keys) == [answer]


def test_literal_flag_and_name_survive_question_grammar() -> None:
    page = (
        "## Shaping\n\nThe die presses the plate into a curve.\n\n"
        "## Drying\n\nDry the second plate with a towel.\n\n"
        "## Settings\n\nEnable `--with-shim` before attaching the plate."
    )
    assert _chosen(page.replace("--with-shim", "--with-shim-extra"), "--with-shim") == []
    assert _chosen(page, "die") == ["The die presses the plate into a curve."]
    assert _chosen(page, "How do I use --with-shim?") == [
        "Enable `--with-shim` before attaching the plate."
    ]


def test_directory_whose_only_evidence_is_its_links_keeps_them() -> None:
    directory = "".join(f"[Office {n}](office-{n})" for n in range(4))
    page = f"## Contacts\n\n{directory}\n\n## Services\n\nForms are available on request."
    assert _chosen(page, "office") == [directory]
