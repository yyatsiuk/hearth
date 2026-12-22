"""The row scanner's generated count prefix, also present in previously stored readings."""

import re

from hearth.reading.continuation import save_call
from hearth.tools.caller import arg, command, sizing, words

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


def _rows_save() -> str:
    """How to write every matched row: the query goes with the save."""
    call = words(save_call("rows.csv", rows=True), "-o FILE with this query")
    return f"{call} writes every matched row"


def next_row(body: str) -> int | None:
    count = body.partition("\n")[2] if body.startswith("File: ") else body
    match = _COUNT.match(count)
    return int(match["next"]) if match and match["next"] else None


def row_hints(body: str, *, record_query: bool = False, separate_step: bool = False) -> str:
    if sizing():
        return body
    first, newline, rest = body.partition("\n")
    if first.startswith(("This data file is ", "This is a zipped data file,")):
        # Only the scanner's preview lead, before the archive description and source cells.
        line = first.replace("so offset cannot page it", f"so {arg('offset')} cannot page it")
        line = line.replace(
            "A query reads all of its rows", words("A query", "--query") + " reads all of its rows"
        )
        return line + newline + rest
    prefix = first + newline if first.startswith("File: ") else ""
    count = body[len(prefix) :]
    match = _COUNT.match(count)
    if not match:
        return body
    size = arg(
        "max_chars_each" if command() in {"batch_scrape", "search", "batch_search"} else "max_chars"
    )
    if separate_step and match["next"]:
        save = f" {_rows_save()}." if match["save"] else ""
        return prefix + match[1].rstrip() + save + count[match.end() :]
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
            step += f"; {_rows_save()} (CSV for a .csv path)"
        if command() != "scrape":
            step = words(
                f"Next: scrape(url, query, offset={start})",
                f"hearth scrape URL --offset {start} --query Q",
            )
    elif (past := match["past"]) is not None:
        step = f"{arg('offset', past)} is past the last match"
    else:
        step = words("Increase", "Raise") + f" {size}" + (match["row"] or "")
    if (
        len(step) > match.end() - len(match[1]) - 1
        and (record_query or not match["next"])
        and not match["past"]
    ):
        step = f"Use {size}" + (match["row"] or "")
    return prefix + match[1] + step + "." + count[match.end() :]
