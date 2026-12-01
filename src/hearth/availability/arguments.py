"""Translate availability argument errors into the caller's spelling."""

import re
from typing import Literal

from pydantic import ValidationError

# Only option names need translation. The CLI takes kind and destination positionally.
_OPTIONS = re.compile(
    r"\b(start|end|origin|adults|compare|sort|limit|max_stops|max_price|free_cancellation|"
    r"min_rating|breakfast|property_name|distance_m|pickup_hour|dropoff_hour|car_class)\b"
)


def argument_error(error: ValidationError, caller: Literal["cli", "mcp"]) -> str:
    issue = error.errors(include_url=False, include_input=False)[0]
    field = ".".join(map(str, issue["loc"]))
    message = str(issue["msg"]).removeprefix("Value error, ")
    if issue["type"] == "missing":
        message = f"Provide {field}."
    elif field in {"start", "end"}:
        message = f"Use YYYY-MM-DD for {field}."
    elif field and issue["type"] != "value_error":
        message = f"{field}: {message.rstrip('.')}."
    if caller == "cli":
        return re.sub(
            r"(--[a-z-]+)=(\d+)",
            r"\1 \2",
            _OPTIONS.sub(lambda m: "--" + m[0].replace("_", "-"), message),
        )
    return message
