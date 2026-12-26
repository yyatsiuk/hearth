"""Playwright's own page calls count as a person's click, which lets a page open pop-ups."""

import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "hearth"
# Page calls that Playwright runs as a gesture.
_CALLS = re.compile(
    r"\bpage\.(?:evaluate|evaluate_handle|eval_on_selector|eval_on_selector_all|content\(|title\(|"
    r"wait_for_function|wait_for_selector|click|locator|screenshot|query_selector)"
)
# Pictures need Playwright; `SHUT` closes the page's ways out first. A selector that only
# Playwright understands needs it too.
_ALLOWED = {"engine/browser/shots.py": 2, "engine/browser/page_script.py": 1}


def test_readers_run_scripts_without_a_gesture() -> None:
    found: dict[str, int] = {}
    for path in SOURCE.rglob("*.py"):
        code = "\n".join(
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if "await " in line or "locator" in line
        )
        if count := len(_CALLS.findall(code)):
            found[path.relative_to(SOURCE).as_posix()] = count
    assert found == _ALLOWED
