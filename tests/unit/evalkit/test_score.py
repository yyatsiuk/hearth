from pathlib import Path

import pytest

from hearth.evalkit.cases import Case, Structure, load_cases
from hearth.evalkit.report import Run, ratchet_errors
from hearth.evalkit.score import normalize, score


def case(**values: object) -> Case:
    return Case.model_validate(
        {
            "id": "docs-example",
            "url": "https://example.com",
            "category": "docs",
            "expect": "ok",
            "needles": ["hello world"],
            **values,
        }
    )


def test_matching_normalizes_unicode_quotes_links_escapes_and_tables() -> None:
    assert (
        normalize("\uff21 “Hello”—[World](https://example.com) \\*text\\* | cell |")
        == 'a "hello"-world text cell'
    )
    result = score(
        case(needles=["hello world", "x_y = 1"]),
        "# Header\n\n**Hello** [world](/foo)\n\n```py\nx_y = 1\n```",
    )
    assert result.recall == 1
    assert result.status_ok


def test_strip_links_keeps_unmatched_syntax_around_nested_images() -> None:
    source = "![broken [outer ![inner](pic)](url_(v2)) ![ok](src) [bad](end"
    assert normalize(source) == "![broken outer inner ok [bad](end"


def test_structure_ignores_fake_headings_inside_code() -> None:
    result = score(
        case(
            structure=Structure(
                min_headings=1, min_code_blocks=1, min_tables=1, links=("https://example.com/a",)
            )
        ),
        "```\n# code\n```\n\n| Name | Value |\n| --- | --- |\n| a | b |\n[link](https://example.com/a)",
    )
    assert result.structure == 0.75


def test_status_and_noise_are_not_hidden_by_recall() -> None:
    result = score(
        case(anti_needles=["cookie settings"]), "hello world cookie settings", status="blocked"
    )
    assert result.recall == 1 and result.noise == 1
    assert not result.status_ok and not result.passed
    blocked = case(expect="blocked", block_kind="cloudflare_challenge", needles=[])
    assert not score(blocked, "", status="blocked", block_kind="http_403").passed
    assert score(blocked, "", status="blocked", block_kind="cloudflare_challenge").passed


def test_case_loader_rejects_unknown_fields_duplicates_and_path_ids(tmp_path: Path) -> None:
    data = """- id: docs-test
  url: https://example.com
  category: docs
  expect: ok
  needles: [hello]
"""
    (tmp_path / "cases.yaml").write_text(data, encoding="utf-8")
    assert len(load_cases(tmp_path)) == 1
    (tmp_path / "cases.yaml").write_text(data + "  typo: true\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(tmp_path)
    (tmp_path / "cases.yaml").write_text(data + data, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        load_cases(tmp_path)
    (tmp_path / "cases.yaml").write_text(data.replace("docs-test", "../escape"), encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(tmp_path)


def test_ratchet_protects_passed_cases_and_missing_categories() -> None:
    old = Run(label="before", results=(score(case(), "hello world"),))
    bad = Run(label="after", results=(score(case(), "hello"),))
    assert ratchet_errors(old, bad)
    assert ratchet_errors(old, Run(label="empty", results=()))
    assert ratchet_errors(old, old) == ()


def test_structure_recognizes_quoted_fences_and_equivalent_link_targets() -> None:
    assert (
        score(
            case(structure=Structure(links=("https://example.com/",))),
            "[Root](https://example.com)",
        ).structure
        == 1
    )
    result = score(
        case(
            structure=Structure(
                min_code_blocks=1,
                links=(
                    "https://example.com/Type_(name)",
                    "https://example.com/page",
                ),
            )
        ),
        "> ```py\n> # not a heading\n> ```\n"
        "[Type](https://example.com/Type_%28name%29#details)\n"
        "[Page](https://example.com/page#section)\n",
    )
    assert result.structure == 1
    assert (
        score(
            case(structure=Structure(links=("https://example.com/page",))),
            "[Different](https://example.com/page2)",
        ).structure
        == 0
    )
    assert (
        score(
            case(structure=Structure(links=("https://example.com/page#two",))),
            "[Other section](https://example.com/page#one)",
        ).structure
        == 0
    )


@pytest.mark.parametrize(
    ("expected", "actual"),
    [
        ("https://example.com/manual#section", "https://example.com/manual%23section"),
        ("https://example.com/a/b", "https://example.com/a%2Fb"),
    ],
)
def test_structure_does_not_decode_reserved_url_delimiters(expected: str, actual: str) -> None:
    assert score(case(structure=Structure(links=(expected,))), f"[link]({actual})").structure == 0
