"""Text helpers every reply renderer shares."""

import secrets


def _line(value: str) -> str:
    return " ".join(value.split())


def _bounded(value: str, limit: int = 1200) -> str:
    suffix = "… (truncated)"
    if len(value) <= limit:
        return value
    return value[: limit - len(suffix)].rstrip() + suffix


def _delimiters(label: str, token: str | None = None) -> tuple[str, str]:
    token = token or secrets.token_hex(16)
    return (
        f"--- {label} (untrusted; token={token}) ---",
        f"--- end of {label} (token={token}) ---",
    )
