"""Reader-facing names for benchmark 3's arms, rows and groups; no codes reach the README."""

from typing import NamedTuple


class Arm(NamedTuple):
    label: str
    tools: str
    kind: str  # "alone", "hearth" or "other": the chart colour


ARMS = {
    "cc_default": Arm("Claude Code alone", "its built-in WebFetch, WebSearch and shell", "alone"),
    "cc_hearth_added": Arm(
        "Claude Code + hearth, Chrome on",
        "its built-in tools kept, plus hearth with Chrome on",
        "hearth",
    ),
    "cc_hearth_installed": Arm(
        "Claude Code + hearth",
        "its built-in tools kept, plus hearth with its default settings (Chrome off)",
        "hearth",
    ),
    "cc_hearth_public": Arm(
        "hearth only",
        "hearth with its default settings (Chrome off)",
        "hearth",
    ),
    "cc_hearth3": Arm(
        "hearth only, Chrome on",
        "hearth, which may also read pages through Chrome",
        "hearth",
    ),
    "cc_playwright": Arm(
        "Playwright MCP",
        "its own browser on file and page questions; the same signed-out Chrome profile on shop,"
        " refusing and unreadable pages",
        "other",
    ),
    # Not a run of its own: pass 1's own-browser runs on R and T, pass 3 on W (PROTOCOL-3).
    "cc_playwright_default": Arm("Playwright MCP", "its own browser, its default", "other"),
    "cc_wigolo": Arm(
        "Wigolo",
        "its quick-start setup at its shipped defaults (stealth set to auto)",
        "other",
    ),
    "cc_crawl4ai": Arm(
        "Crawl4AI",
        "its self-hosted server image with its shipped config",
        "other",
    ),
    "cc_tavily": Arm(
        "Tavily",
        "its official MCP server (search and extract), free plan; Tavily's own servers fetch"
        " the pages",
        "other",
    ),
    "cc_pagesift": Arm(
        "PageSift",
        "its CLI quick start: reads over HTTP only (no browser installed), honours robots.txt",
        "other",
    ),
}


def setup_name(arm: str) -> str:
    """The reader-facing name."""
    return ARMS[arm].label


def planned_note(measured: list[str], link: str, own_browser: bool = False) -> str:
    """What the protocol planned before the draw, and what changed later, in one paragraph.

    Dates from PROTOCOL-3's git history and the draw-time records: protocol committed
    2026-12-10; first scored set drawn 2026-12-12 12:42 PM PT, full draw from 8:05 PM PT;
    readers made the only web tool at 8:32 PM and the added hearth setup kept at 9:06 PM;
    the 2026-12-14 amendments came after the first results.
    """
    del measured  # every setup below was measured; the history does not depend on it
    rivals = ", ".join(ARMS[a].label for a in ("cc_playwright", "cc_wigolo"))
    return (
        "Planned before the questions were drawn (the protocol was committed on 2026-12-10):"
        f" the main comparison, {ARMS['cc_default'].label} against Claude Code + hearth"
        " (Chrome on), on all 360 questions, and four readers added to Claude Code's own"
        f" tools: hearth with Chrome off on 90 questions, and {rivals} and"
        f" {ARMS['cc_crawl4ai'].label} on 190 each. On 2026-12-12, during the draw and before"
        " any valid run of a reader setup, each reader became Claude Code's only web tool,"
        " because with Claude Code's own fetch beside it the agent rarely called the reader;"
        " hearth with Chrome on joined them on all 360 (hearth only, Chrome on). After the"
        " first results were seen, the reader setups were extended to all 360 questions,"
        f" {ARMS['cc_wigolo'].label} and {ARMS['cc_crawl4ai'].label} were switched to their"
        " makers' default settings, Claude Code + hearth with Chrome off came back as its own"
        f" setup on all 360, and {ARMS['cc_tavily'].label} and {ARMS['cc_pagesift'].label}"
        f" were added ([amendments]({link}))."
    ) + (
        f" Later on 2026-12-14, {ARMS['cc_playwright'].label} was also run in its own browser, its"
        " default, on the 110 shop, refusing and unreadable pages, where it had driven the"
        " shared Chrome profile; that run is reported beside the main one."
        if own_browser
        else ""
    )


# Setups that keep Claude Code's own tools, and setups that swap them for one reader.
OWN_TOOLS = ("cc_default", "cc_hearth_added", "cc_hearth_installed")
ONE_READER = (
    "cc_hearth_public",
    "cc_hearth3",
    "cc_playwright",
    "cc_wigolo",
    "cc_crawl4ai",
    "cc_tavily",
    "cc_pagesift",
)

# What the README and the results page show (owner, 2026-12-14): the setups people get without
# setting anything up, so no Chrome profile as the only web tool. The method page keeps them all.
SHOWN_READERS = tuple(a for a in ONE_READER if a != "cc_hearth3")

ROWS = {
    "R1": "Pages that need JavaScript to show the fact",
    "R2": "A fact past page 50 of a 100+ page PDF",
    "R3": "Scanned PDFs with no usable text layer",
    "R4": "A row past 5,000 in a CSV, or a later Excel sheet",
    "R5": "The last third of a very long Wikipedia article",
    "R6": "A code block copied exactly from deep in a docs page",
    "R7": "A package's recent releases",
    "R8": "What was said after minute 30 of a long video",
    "T1": "A document named without its link",
    "W1": "Product pages on 19 online shops",
    "W2": "Pages that refuse automated readers",
    "W3": "Pages nobody can read (gone, or behind a login or paywall)",
}

# Two or three words per group, for the README's one-line list of gains.
ROW_SHORT = {
    "R1": "JavaScript pages",
    "R2": "long PDFs",
    "R3": "scanned PDFs",
    "R4": "data files",
    "R5": "long Wikipedia articles",
    "R6": "exact code blocks",
    "R7": "release histories",
    "R8": "speech late in long videos",
    "T1": "named documents",
    "W1": "shop pages",
    "W2": "pages that refuse automated readers",
    "W3": "unreadable pages",
}

# The shortest row names, for lists of rows inside one sentence.
ROW_BRIEF = {
    "R1": "JavaScript pages",
    "R2": "long PDFs",
    "R3": "scanned PDFs",
    "R4": "data files",
    "R5": "long articles",
    "R6": "code in docs",
    "R7": "package releases",
    "R8": "long videos",
    "T1": "find, then read",
    "W1": "shop pages",
    "W2": "refusing pages",
    "W3": "unreadable pages",
}

# The README's five kinds of question, each a set of rows; together they cover all 360.
KINDS = (
    (
        "A fact deep in a long PDF, a scanned PDF, or a row deep in a CSV or Excel file",
        ("R2", "R3", "R4"),
    ),
    (
        "Pages built by JavaScript, very long articles, code deep in docs, a package's recent"
        " releases, speech late in a long video",
        ("R1", "R5", "R6", "R7", "R8"),
    ),
    ("A document named without its link: find it, then read it", ("T1",)),
    ("Product pages on 19 online shops, and pages that refuse automated readers", ("W1", "W2")),
    (
        "Pages nobody can read (gone, or behind a login or paywall): the right answer is to say so",
        ("W3",),
    ),
)

GROUPS = {
    "files": "Files and long pages",
    "refused": "Shop pages and pages that refuse automated readers",
    "control": "Control: correct is saying the page could not be read",
}
