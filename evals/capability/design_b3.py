"""Benchmark 3 row registry and plan.

R1, R2 and R4-R8 are benchmark 2's very hard strata at the sizes in the design memo.
Their dials stay in qualify_extreme.py. Capture stores the benchmark 2 row as the
recipe's dial and the very hard tier, and the public task keeps the R name.
"""

from evals.capability.tasks import DIAL_ROW, VERY_HARD, Tier, behaves_as

__all__ = ["B3", "B3_PILOT", "B3_PILOT_SEED", "LABELS", "behaves_as", "tier_for"]

LABELS = {
    "R1": "JavaScript pages",
    "R2": "Long PDFs",
    "R3": "Scanned PDFs",
    "R4": "Data files",
    "R5": "Long pages",
    "R6": "Exact code",
    "R7": "Release history",
    "R8": "Video captions",
    "T1": "Find, then read",
    "W1": "Shop product pages",
    "W2": "Pages that refuse automated readers",
    "W3": "Unreadable pages",
}

# Only full R8 may continue into the reserve. Keep its original plan in the manifest.
R8_RESERVE = "video-long-reserve"
R8_POOLS = ("video-long", R8_RESERVE)
# W3 walled articles from HN stories, used only after the original walled list ends (PROTOCOL-3).
W3_RESERVE = "walled-reserve"
# Full W1's second pass over the retailer sheet, opened only when the first pass ends (PROTOCOL-3).
W1_SECOND = "shop-second"
# Full R2's long-PDF reserves and the list each original family continues into (PROTOCOL-3).
# A Supreme Court slot whose reserve also ends continues from the OSTI reserve.
OSTI_LONG = "osti-long"
SCOTUS_RESERVE = "scotus-reserve"
# The original OSTI order closes after the candidates the full R2 journal held when the reserve
# was adopted: 86 drawn, none kept, 64 below 100 pages and 12 scanned (2026-12-13).
OSTI_ORIGINAL = 86
R2_NEXT = {"osti": OSTI_LONG, "scotus": SCOTUS_RESERVE, SCOTUS_RESERVE: OSTI_LONG}
# Full R4's and T1's data slots continue from a second national catalogue once data.gov.au's
# frame is unusable (data_b3.py, PROTOCOL-3 2026-12-13). The journal names the reserve as the pool.
DATA_RESERVES = {"csv": "csv-reserve", "xlsx": "xlsx-reserve"}

# T1 is drawn from the R2, R4, R5 and original R8 frames. Thirty tasks do not divide by
# four: the first two frames take eight and the last two take seven.
_T1 = (
    tuple(("nist-sp", "osti", "scotus")[i % 3] for i in range(8))
    + tuple(("csv", "xlsx")[i % 2] for i in range(8))
    + ("wikipedia",) * 7
    + ("video-long",) * 7
)

B3 = {
    "R1": ("js-web",) * 30,
    "R2": ("nist-sp", "osti", "scotus") * 10,
    "R3": ("scanned",) * 20,
    "R4": ("csv", "xlsx") * 15,
    "R5": ("wikipedia",) * 30,
    "R6": ("docs",) * 20,
    "R7": ("pypi", "github") * 15,
    "R8": ("video-long",) * 30,
    "T1": _T1,
    "W1": ("shop",) * 60,
    # Documentation pages gave no visitor check in 68 candidates (first scored draw, 2026-12-12).
    "W2": ("shared", "tranco") * 15,
    "W3": ("missing",) * 10 + ("walled",) * 10,
}
# One slot per row. A row whose families differ takes the second, so the pilot
# reaches the sheet, GitHub and wall paths.
B3_PILOT = {
    "R1": ("js",),
    "R2": ("osti",),
    "R3": ("scanned",),
    "R4": ("xlsx",),
    "R5": ("wikipedia",),
    "R6": ("docs",),
    "R7": ("github",),
    "R8": ("video-long",),
    "T1": ("nist-sp",),
    "W1": ("shop",),
    "W2": ("shared",),
    # The trial's W3 is a missing page. Walled pages failed the cross-vendor check four times
    # in four (2026-12-12): their evidence block holds the headline and opening paragraphs, and
    # the publisher's gate comes later. They are fixed before the scored draw.
    "W3": ("missing",),
}
B3_PILOT_SEED = "pilot-3"

# The first scored release (2026-12-12): 24 questions on the rows where the trial and benchmark 1
# expect a difference, run on every arm, then expanded toward B3. W3 is missing pages only until
# walled evidence carries the publisher's gate (the trial's walled drafts all failed the check).
B3_FIRST = {
    "R1": ("js-web",) * 4,
    "R4": ("csv", "xlsx"),
    "R8": ("video-long",) * 4,
    "W1": ("shop",) * 6,
    # Documentation pages gave no visitor check in 68 candidates of the first scored draw
    # (2026-12-12), against a 200-attempt row cap. The first set draws W2 from shared pages
    # and Tranco only; no arm had run, so the change follows yield, not results.
    "W2": ("shared", "tranco") * 3,
    "W3": ("missing",) * 2,
}


def tier_for(row: str, tier: Tier | None) -> Tier | None:
    """R and T rows are the very hard dials; every other row keeps the tier it was given."""
    if row in DIAL_ROW or row == "T1":
        return VERY_HARD
    return tier
