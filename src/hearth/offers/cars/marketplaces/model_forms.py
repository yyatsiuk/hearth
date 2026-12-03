"""Publisher model selectors for public searches, separate from displayed vehicle names."""

import re


def model_form(source: str, label: str, *, alternate: bool = False) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*", label):
        return None
    compact = re.sub("[ -]", "", label)
    hyphenated = label.replace(" ", "-")
    if source == "autotempest":
        # Its selector keys remove punctuation: f150, crv, model3, grandcherokee.
        primary = compact
    elif source in {"autotrader", "carmax"}:
        # Both publish /ford/f150 and /ford/f250, but /honda/cr-v and /mazda/cx-5.
        primary = re.sub(r"^([a-z])-([0-9]{3})(?=-|$)", r"\1\2", hyphenated, flags=re.I)
    elif source in {"lithia", "carvana_filter"}:
        primary = label  # Dealer.com and Carvana's share links use a display label.
    else:
        primary = hyphenated
    other = compact if compact != primary else hyphenated
    if other == primary:
        # Compact alphanumeric names have one other common spelling, e.g. RAV4 / RAV-4.
        other = re.sub(r"(?<=[a-z])(?=[0-9])", "-", other, count=1, flags=re.I)
    if alternate and other == primary:
        return None
    chosen = other if alternate else primary
    return chosen if source in {"lithia", "carvana_filter"} else chosen.lower()
