"""Reader-facing names for benchmark 3's arms, rows and groups; no codes reach the README."""

from typing import NamedTuple


class Arm(NamedTuple):
    label: str
    tools: str
    kind: str  # "alone", "hearth" or "other": the chart colour


ARMS = {
    "cc_default": Arm("Claude Code alone", "its built-in WebFetch, WebSearch and shell", "alone"),
    "cc_hearth_added": Arm(
        "Claude Code + hearth and Chrome",
        "built-in tools kept; hearth added with the Chrome connection on",
        "hearth",
    ),
    "cc_hearth_installed": Arm(
        "Claude Code + hearth, as installed",
        "built-in tools kept; hearth added with default settings",
        "hearth",
    ),
    "cc_hearth_public": Arm(
        "hearth only, as installed",
        "hearth with its default settings (Chrome not connected)",
        "hearth",
    ),
    "cc_hearth3": Arm(
        "hearth only, with Chrome",
        "hearth, which may also read through Chrome",
        "hearth",
    ),
    "cc_playwright": Arm(
        "Playwright MCP",
        "its own browser on file and page questions; the same signed-out Chrome profile on shop,"
        " refusing and unreadable pages",
        "other",
    ),
    "cc_wigolo": Arm(
        "Wigolo (stealth off)",
        "its quick-start setup with its default stealth switched off",
        "other",
    ),
    "cc_crawl4ai": Arm(
        "Crawl4AI (self-hosted)",
        "its server image, simulate_user off",
        "other",
    ),
    "cc_tavily": Arm("Tavily", "quick-start, free plan", "other"),
    "cc_pagesift": Arm("PageSift", "self-hosted", "other"),
}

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

GROUPS = {
    "files": "Files and long pages",
    "refused": "Pages that refused the agent",
    "control": "Control: correct is saying the page could not be read",
}
