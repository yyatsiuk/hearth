import runpy

from hearth.evalkit.cases import Case
from hearth.evalkit.normalization import normalise, squash
from hearth.evalkit.score import score


def test_content_recall_and_spacing_are_independent() -> None:
    case = Case(
        id="docs-spacing",
        url="https://example.com",
        category="docs",
        expect="ok",
        needles=("from fastapi import FastAPI", "serializing data"),
    )
    result = score(case, "fromfastapiimportFastAPI; ser ializing data")
    assert result.recall == 1
    assert result.spacing == 0


def test_normalization_matches_maintainer_reference() -> None:
    reference = runpy.run_path("evals/tools/verify_cases.py")
    examples = [
        '[OS](https://example.com/OS_(disambiguation) "OS (x)")',
        "[a [nested] label](https://example.com/x(y(z)))",
        "serial_izing | \\*text\\*",
        "\uff21 “Hello”—world\u200b\u00ad",
        "日本[語](https://example.com) の文章",
        "[unclosed](url(a)",
    ]
    for text in examples:
        assert normalise(text) == reference["normalise"](text)
        assert squash(text) == reference["squash"](text)
