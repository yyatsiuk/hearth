"""Seconds between two car reads on one host: marketplace pages default, official JSON faster."""

# Official JSON, not a page: the 30 reads of a ten-model-year problems call (Focus 2009-2018)
# answered at 1 s apart with no refusal, rate limit or cool-down (2026-11-26).
_FASTER_S = {"api.nhtsa.gov": 1.0}


def spacing_s(host: str, default: float) -> float:
    """The spacing for this host; never longer than the caller's default."""
    return min(default, _FASTER_S.get(host, default))
