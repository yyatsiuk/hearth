from datetime import UTC, datetime

from hearth.engine.job_board_line import board_line, with_pointer
from hearth.models import Document
from hearth.passages import select

ROWS = "\n".join(
    f"| [Engineer {n}](https://job-boards.greenhouse.io/acme/jobs/{5000 + n}) |" for n in range(3)
)
LIST = f"# Open Roles\n\n## 512 jobs\n\n| Job |\n| --- |\n{ROWS}"


def test_a_board_front_page_names_the_call_that_reads_it_in_full() -> None:
    line = board_line("https://job-boards.greenhouse.io/acme", LIST)
    assert line == "This board lists 512 jobs and the text read holds 3 of them."
    document = Document(
        url="https://job-boards.greenhouse.io/acme",
        final_url="https://job-boards.greenhouse.io/acme",
        status="ok",
        markdown=f"{line}\n\n{LIST}",
        fetched_at=datetime.now(UTC),
    )
    # The daemon adds the call for each caller (daemon/documents.py, test_offers_seam.py).
    named = with_pointer(document, tool=True)
    assert named.markdown.split("\n")[0] == (
        "This board lists 512 jobs and the text read holds 3 of them. `offers` with kind "
        '`job` and employer `acme` reads the whole board (CLI: `hearth offers job "<role>" '
        "--employer acme`)."
    )
    assert named.stats.chars == len(named.markdown)
    assert with_pointer(named, tool=True) == named
    assert board_line("https://jobs.lever.co/acme", LIST.replace("512 jobs", "40 jobs"))


def test_no_line_when_the_list_is_whole_or_the_page_is_no_board() -> None:
    assert board_line("https://job-boards.greenhouse.io/acme", LIST.replace("512", "3")) == ""
    assert board_line("https://job-boards.greenhouse.io/acme/jobs/5001", LIST) == ""
    assert board_line("https://www.example-board.com/acme", LIST) == ""
    assert board_line("https://job-boards.greenhouse.io/acme-corp", LIST) == ""


def test_the_line_leads_a_focused_reply_that_would_leave_it_out() -> None:
    line = board_line("https://job-boards.greenhouse.io/acme", LIST)
    rest = "\n\n".join(f"## Team {n}\n\nWe build things, part {n}." for n in range(80))
    reply = select(f"{line}\n\n{LIST}\n\n{rest}", "part 42", 1500).text
    assert reply.startswith(line) and "part 42" in reply
