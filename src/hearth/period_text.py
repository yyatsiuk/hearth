"""Printed period wording shared by the PDF reader and passage selection."""

import re

MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
YEAR = r"(?:19|20)\d{2}"
DAY = re.compile(rf"(?:{MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{MONTH}),?", re.I)
DATE = re.compile(rf"{DAY.pattern}\s+{YEAR}", re.I)
PERIOD = re.compile(rf"{YEAR}|{DATE.pattern}|[1-4]Q(?:\d{{2}}|{YEAR})", re.I)
QUALIFIER = re.compile(
    rf"(?:(?:fiscal\s+)?(?:\w+\s+){{0,2}}(?:years?|months?|weeks?|quarters?)\s+ended"
    rf"|as\s+(?:of|at))(?:\s+{DAY.pattern})?",
    re.I,
)
