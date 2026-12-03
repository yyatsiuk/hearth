from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.directive import missing_default
from hearth.answers.passages.select import select


def test_default_field_wins_over_an_example_naming_a_directive_or_its_parameter() -> None:
    filler = "\n\n".join(f"Example {n} sets Cache with ttl=30." for n in range(40))
    page = (
        "# Manual\n\n## Setup\n\n### Default\n\nCache can use a different ttl.\n\n"
        + filler
        + "\n\n## Cache directive\n\nSyntax: Cache size [ttl=time]\n\n"
        "Default:\n\n```\nCache 2m ttl=75;\n```\n\nContext: worker\n\n"
        "## Usage\n\nCache ttl is measured in seconds."
    )
    for query in ("What is the default of Cache?", "What is the default of ttl?"):
        result = select(page, query, 650)
        assert "Cache 2m ttl=75;" in result.text
        assert "## Usage" in result.text or "Example" in result.text


def test_parameter_must_be_assigned_in_a_unique_default_record() -> None:
    template = "## {name}\n\nSyntax: {name} ttl=time\n\nDefault: {name} {value}\n\nContext: worker"
    first = template.format(name="Amber", value="on")
    second = template.format(name="Birch", value="ttl=75")
    assert not missing_default(blocks(first, 500), "default of ttl", "", 500)
    assert not missing_default(blocks("```\n" + second + "\n```", 500), "default of ttl", "", 500)
    ambiguous = second + "\n\n" + template.format(name="Fern", value="ttl=30")
    assert not missing_default(blocks(ambiguous, 500), "default of ttl", "", 500)


def test_default_parameter_respects_owner_scope_quotes_and_complete_values() -> None:
    amber = 'Syntax: Amber timeout\n\nDefault: Amber timeout=75 msg="ttl=3"\n\nContext: worker'
    page = blocks(amber, 500)
    assert not missing_default(page, "What is the default timeout for Birch?", "", 500)
    assert not missing_default(page, "What is the default ttl?", "", 500)
    assert missing_default(page, "What is the default timeout for Amber?", "", 500)
    short = "## Current\n\nSyntax: Cache size\n\nDefault: Cache 12"
    assert missing_default(blocks(short, 500), "default of Cache", "Cache 128.", 500)
    other = short + "\n\n## Legacy\n\nSyntax: Cache size\n\nDefault: Cache 128\n\nContext: global"
    assert not missing_default(blocks(other, 500), "default of Cache", "", 500)
