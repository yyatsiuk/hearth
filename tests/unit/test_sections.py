from hearth.output.sections import find, sections

PAGE = """# Guide

Intro text.

## Install

Run it.

```bash
# not a heading inside code
pip install x
```

### macOS

Use brew.

## [Usage](https://docs.example/guide#usage)

Call it.
"""


def test_sections_nest_and_skip_headings_in_code() -> None:
    found = sections(PAGE)
    assert [(s.number, s.level, s.title) for s in found] == [
        (1, 1, "Guide"),
        (2, 2, "Install"),
        (3, 3, "macOS"),
        (4, 2, "Usage"),
    ]
    install = found[1]
    # A section spans its subsections and stops at the next heading of its level.
    assert PAGE[install.start : install.end].startswith("## Install")
    assert "Use brew." in PAGE[install.start : install.end]
    assert "## Usage" not in PAGE[install.start : install.end]
    assert found[2].path == ("Guide", "Install", "macOS")
    assert found[0].end == len(PAGE)


def test_sections_are_found_by_number_title_path_or_fragment() -> None:
    found = sections(PAGE)
    assert find(found, "3") is found[2]
    assert find(found, "usage") is found[3]
    assert find(found, "Guide > Install > macOS") is found[2]
    assert find(found, "## inst") is found[1]
    assert find(found, "mac") is found[2]
    assert find(found, "missing") is None


def test_longer_fence_is_not_closed_by_a_shorter_one_inside_it() -> None:
    # A Markdown file shown as source sits in a four-backtick fence; its own code blocks
    # used to end that fence, so their comments became sections and the headings did not.
    page = (
        "# Example\n\n"
        "````markdown\n"
        "## Not a section\n\n"
        "```python\n"
        "# Step 1: encode\n"
        "```\n\n"
        "## Still source\n"
        "````\n\n"
        "## After\n\n"
        "~~~text\n"
        "# tilde code\n"
        "```\n"
        "# a backtick fence does not close a tilde fence\n"
        "~~~\n\n"
        "```python title\n"
        "# an opening fence with an info string\n"
        "``` not a closing fence\n"
        "# still code\n"
        "```\n\n"
        "### Last\n"
    )

    assert [(s.level, s.title) for s in sections(page)] == [
        (1, "Example"),
        (2, "After"),
        (3, "Last"),
    ]
