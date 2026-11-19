"""What a tool's input schema needs to say to a calling agent, and nothing more.

Every session pays for each character of every tool definition on every turn. On a
30-question agent run (2026-11-19) the fourteen tool definitions were about two thirds of
the tokens a question cost. pydantic writes a `title` for every property and for the
argument object, and `default: null` for every optional one; both are annotations, so
dropping them changes nothing a validator checks.
"""

from typing import Any

# Keys whose value maps a name to a schema: a property may be called "title" or "default".
_NAME_MAPS = frozenset({"properties", "$defs", "definitions", "patternProperties"})


def lean_schema(schema: Any) -> Any:
    """The same schema without `title` annotations and without `default: null`."""
    if isinstance(schema, list):
        return [lean_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    lean: dict[str, Any] = {}
    for key, value in schema.items():
        if (key == "title" and isinstance(value, str)) or (key == "default" and value is None):
            continue
        if key in _NAME_MAPS and isinstance(value, dict):
            lean[key] = {name: lean_schema(named) for name, named in value.items()}
        else:
            lean[key] = lean_schema(value)
    return lean
