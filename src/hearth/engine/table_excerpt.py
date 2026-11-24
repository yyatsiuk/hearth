"""Keep a bounded table lookup together when it shares a reply with other sources."""


def excerpt(lookup: str, limit: int) -> str:
    if len(lookup) <= limit:
        return lookup
    # The scan's omitted count describes its own output. An excerpt can show fewer rows.
    count, _, rest = lookup.partition("\n")
    if " · " in count:
        count = count.partition(" · ")[0] + "."
    elif count.startswith("Rows: first "):
        count = "Rows: column sample. The rest was not scanned."
    note = "Excerpt shortened to fit."
    room = limit - len(count) - len(note) - 2
    lines: list[str] = []
    last_row = 0
    in_table = False
    for line in rest.splitlines():
        if len(line) > room:
            break
        room -= len(line) + 1
        lines.append(line)
        if line.startswith("|---"):
            in_table = True
        elif line.startswith("| ") and in_table:
            last_row = len(lines)
        else:
            in_table = False
    text = "\n".join((count, *lines[:last_row], note))
    return text if len(text) <= limit else ""
