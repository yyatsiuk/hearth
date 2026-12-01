"""The row scanner's generated count prefix, also present in previously stored readings."""

import re

from hearth.caller import arg, command, scrape_step, words

# Match only the scanner's count and its own instructions. Column labels, missing values,
# archive member names and data rows can contain the same words and stay verbatim.
_COUNT = re.compile(
    r"^(Rows: (?:[\d,]+ matched(?: · [\d,]+ omitted| · rows [\d,]+-[\d,]+ shown"
    r" · [\d,]+ after them)?|rows [\d,]+-[\d,]+ shown, the rest not scanned"
    r"|no rows shown, the rest not scanned)\. )"
    r"(?:Next rows: offset=(?P<next>\d+) with the same query"
    r"(?P<larger>, or a larger max_chars)?"
    r"(?P<save>; save_to \(CLI -o\) with this query writes every matched row "
    r"\(CSV for a \.csv path\))?"
    r"|offset=(?P<past>\d+) is past the last match"
    r"|Increase max_chars(?P<row> to show row [\d,]+)?)\."
)


def row_hints(body: str, *, record_query: bool = False) -> str:
    match = _COUNT.match(body)
    if not match:
        return body
    size = arg(
        "max_chars_each" if command() in {"batch_scrape", "search", "batch_search"} else "max_chars"
    )
    if record_query and match["next"]:
        step = f"Increase {size} for more matching rows"
    elif (start := match["next"]) is not None:
        step = words(
            f"Next rows: offset={start} with the same query",
            f"Next: --offset {start} (same --query)",
        )
        if match["larger"]:
            step += words(", or a larger max_chars", ", or raise --max-chars")
        if match["save"]:
            step += (
                f"; {arg('save_to')} with this query writes every matched row (CSV for a .csv path)"
            )
        if command() != "scrape":
            step = "Next rows: " + scrape_step(
                f'offset={start}, query="WORDS"', f"--offset {start} --query WORDS"
            )
    elif (past := match["past"]) is not None:
        step = f"{arg('offset', past)} is past the last match"
    else:
        step = f"Increase {size}" + (match["row"] or "")
    return match[1] + step + "." + body[match.end() :]
