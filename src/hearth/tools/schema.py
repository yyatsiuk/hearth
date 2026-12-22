"""What a tool's input schema needs to say to a calling agent, and nothing more.

Every session pays for each character of every tool definition on every turn. On a
30-question agent run (2026-11-19) the fourteen tool definitions were about two thirds of
the tokens a question cost. Structure is not cheap: on 2026-11-30 (Claude Code's
`/context`, Sonnet 5.5) one `{"type": "string"}` argument cost about 13 input tokens, an
`anyOf` with null about 12 more and a `default` about 7. pydantic writes a `title` for
every property and for the argument object, `default: null` for every optional one and
`anyOf [X, null]` for every argument that may be left out. The listing keeps what a call
needs and drops the rest:

- `title` and `default: null`: annotations; a validator ignores them.
- `anyOf [X, null]` on an argument whose default is null becomes X. Leaving the argument
  out is the same call as sending null, and the validator a call meets still accepts null.
- `default: false` and `default: 0`: an option that is off unless set; the description
  says what setting it does.
- `type: string` beside an `enum` of strings: the enum already says it.

Every call the lean schema allows, the full schema allows too; calls are validated against
the full schema in the daemon.

An argument only the command line passes is not listed at all (`without_arguments`).
"""

from collections.abc import Collection
from typing import Any

# Keys whose value maps a name to a schema: a property may be called "title" or "default".
_NAME_MAPS = frozenset({"properties", "$defs", "definitions", "patternProperties"})
_NULL = {"type": "null"}


def lean_schema(schema: Any) -> Any:
    """The same schema without the annotations and restatements listed above."""
    if isinstance(schema, list):
        return [lean_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    lean: dict[str, Any] = {}
    for key, value in schema.items():
        if (key == "title" and isinstance(value, str)) or (key == "default" and value is None):
            continue
        if key == "properties" and isinstance(value, dict):
            lean[key] = {name: _argument(lean_schema(named)) for name, named in value.items()}
        elif key in _NAME_MAPS and isinstance(value, dict):
            lean[key] = {name: lean_schema(named) for name, named in value.items()}
        else:
            lean[key] = lean_schema(value)
    return lean


def without_arguments(schema: dict[str, Any], names: Collection[str]) -> dict[str, Any]:
    """The same argument object without the named properties."""
    properties = {k: v for k, v in schema["properties"].items() if k not in names}
    return {**schema, "properties": properties}


def _argument(schema: Any) -> Any:
    """One argument's schema without the restatements: the value of a `properties` key."""
    if not isinstance(schema, dict):
        return schema
    lean = dict(schema)
    options = lean.get("anyOf")
    if (
        "default" not in lean
        and isinstance(options, list)
        and len(options) == 2
        and _NULL in options
        and isinstance(value := options[options.index(_NULL) - 1], dict)
    ):
        del lean["anyOf"]
        lean = {**lean, **value}
    default = lean.get("default")
    if default is False or (type(default) is int and default == 0):
        del lean["default"]
    enum = lean.get("enum")
    if (
        lean.get("type") == "string"
        and isinstance(enum, list)
        and all(isinstance(item, str) for item in enum)
    ):
        del lean["type"]
    return lean
