"""The documented settings and commands must match the code.

docs/CONFIGURATION.md lists every setting in TOML blocks with a range comment on each
bounded key, and docs/USAGE.md and README.md show commands. These tests read those files
and compare them with `hearth.config.Settings` and the real command line, so a wrong bound,
a missing setting or a misspelled flag fails the build instead of reaching a reader.
"""

import re
import shlex
import tomllib
import typing
from enum import Enum
from pathlib import Path

import typer
from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined
from typer.core import TyperGroup

from hearth import registry
from hearth.cli import app
from hearth.config import Settings
from hearth.evalkit.cli import eval_app

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DOC = ROOT / "docs" / "CONFIGURATION.md"
COMMAND_DOCS = (ROOT / "docs" / "USAGE.md", ROOT / "README.md")

# `automatic_reads_per_hour` has one range comment for all three tables: "0 to 1000, in
# all three tables below", on the first table. The other two keys repeat no comment.
BOUND_COVERED_BY_FIRST_TABLE = {
    "connected_shops.automatic_reads_per_hour",
    "connected_product_pages.automatic_reads_per_hour",
}
# Settings the page documents elsewhere than in a key line: none today. Add a key here
# only when documenting it would be wrong, with the reason.
UNDOCUMENTED_SETTINGS: dict[str, str] = {}
# Keys that are in the TOML blocks but are not Settings fields: the contact address is
# read from the config file by the official-sources code, not from Settings.
DOCUMENTED_NON_FIELDS = {"official_sources.contact"}
# Uncommented key lines whose documented value deliberately differs from the model default.
# Prefer commenting the line out or showing the default; add here only with a reason.
# Keyed by the exact line, because the default is also documented correctly elsewhere.
ILLUSTRATIVE_DEFAULTS: dict[str, str] = {
    'disabled_engines = ["yandex", "naver"]': "the page's own example of excluding engines",
    'disabled_engines = ["keenable"]': "the page's example of turning Keenable off",
    'batch = "office"': "the egress example routes bulk jobs through a named proxy",
    'credentials = "keychain:hearth-office-proxy"': "the egress example names a Keychain item",
    'crawl = "office"': "the egress example routes bulk jobs through a named proxy",
}
# Command lines that cannot be parsed against the CLI: none today. Counted and capped.
UNPARSEABLE_COMMAND_LINES: set[str] = set()
BOUND_NAMES = ("ge", "gt", "le", "lt")
KEY_LINE = re.compile(r"^#?\s*([a-z_0-9]+)\s*=\s*(.+?)(?:\s+#\s*(.*))?$")
TABLE_LINE = re.compile(r"^#?\s*\[\[?([A-Za-z0-9_.]+)\]\]?\s*$")


def _model_of(annotation: object) -> type[BaseModel] | None:
    """The model behind a field: itself, or the element of a tuple or dict."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for arg in typing.get_args(annotation):
        if (found := _model_of(arg)) is not None:
            return found
    return None


def _is_dict(annotation: object) -> bool:
    return typing.get_origin(annotation) is dict


def _resolve(path: list[str]) -> tuple[str, FieldInfo] | None:
    """The canonical dotted name and field of a documented key, or None when no such field.

    A table named under a dict-of-models field (`[egress.office]`) skips the free-form name.
    """
    model: type[BaseModel] | None = Settings
    field: FieldInfo | None = None
    canonical: list[str] = []
    skip_name = False
    for part in path:
        if skip_name:
            skip_name = False
            continue
        if model is None or part not in model.model_fields:
            return None
        field = model.model_fields[part]
        canonical.append(part)
        skip_name = _is_dict(field.annotation)
        model = _model_of(field.annotation)
    return (".".join(canonical), field) if field is not None else None


def _leaves(model: type[BaseModel], prefix: str = "") -> list[str]:
    names: list[str] = []
    for name, field in model.model_fields.items():
        inner = _model_of(field.annotation)
        names += _leaves(inner, f"{prefix}{name}.") if inner else [f"{prefix}{name}"]
    return names


def _documented_keys() -> list[tuple[str, str, str]]:
    """(canonical name, path as written, comment) for each key line in a toml block."""
    keys: list[tuple[str, str, str]] = []
    for block in re.findall(r"```toml\n(.*?)```", CONFIG_DOC.read_text(encoding="utf-8"), re.S):
        table: list[str] = []
        for raw in block.splitlines():
            line = raw.strip()
            if match := TABLE_LINE.match(line):
                table = match.group(1).split(".")
            elif match := KEY_LINE.match(line):
                path = [*table, match.group(1)]
                resolved = _resolve(path)
                keys.append((resolved[0] if resolved else "", ".".join(path), match.group(3) or ""))
    return keys


def _model_bounds(field: FieldInfo) -> dict[str, float]:
    found: dict[str, float] = {}
    for item in field.metadata:
        for name in (*BOUND_NAMES, "max_length"):
            if (value := getattr(item, name, None)) is not None:
                found[name] = float(value)
    return found


def _documented_bounds(comment: str) -> dict[str, float]:
    if m := re.search(r"(?<![\w.])(-?[\d.]+) to (-?[\d.]+)(?=[;,\s)]|$)", comment):
        return {"ge": float(m.group(1)), "le": float(m.group(2))}
    if m := re.search(r"above ([\d.]+), at most ([\d.]+)", comment):
        return {"gt": float(m.group(1)), "le": float(m.group(2))}
    if m := re.search(r"([\d.]+) or more", comment):
        return {"ge": float(m.group(1))}
    if m := re.search(r"at most (\d+)\)", comment):
        return {"max_length": float(m.group(1))}
    return {}


def test_documented_bounds_equal_the_models_bounds() -> None:
    """Rule: a range comment equals the field's constraints, and a numeric bound has a
    comment. A list-length bound (`max_length`) is compared only when a comment gives one,
    because the page promises ranges for numeric keys only."""
    checked = 0
    for name, written, comment in _documented_keys():
        resolved = _resolve(written.split("."))
        if resolved is None:
            continue
        model = _model_bounds(resolved[1])
        documented = _documented_bounds(comment)
        if name in BOUND_COVERED_BY_FIRST_TABLE:
            assert not documented, f"{name}: drop the exemption, its comment now has a range"
            continue
        if not documented and set(model) <= {"max_length"}:
            continue
        checked += 1
        assert documented == model, (
            f"docs/CONFIGURATION.md key `{written}` (comment `{comment}`) says "
            f"{documented or 'no range'} but Settings says {model or 'no bound'}"
        )
    assert checked > 40, f"only {checked} bounded keys were checked; the parser lost the blocks"


def test_every_setting_is_documented() -> None:
    documented = {name for name, _, _ in _documented_keys() if name}
    missing = [
        leaf
        for leaf in _leaves(Settings)
        if leaf not in documented and leaf not in UNDOCUMENTED_SETTINGS
    ]
    assert not missing, f"docs/CONFIGURATION.md has no key line (even commented) for: {missing}"
    unknown = [
        written
        for name, written, _ in _documented_keys()
        if not name and written not in DOCUMENTED_NON_FIELDS
    ]
    assert not unknown, f"docs/CONFIGURATION.md documents keys Settings does not have: {unknown}"


def _command_lines(path: Path) -> list[str]:
    lines: list[str] = []
    for block in re.findall(r"```bash\n(.*?)```", path.read_text(encoding="utf-8"), re.S):
        joined = re.sub(r"\\\n\s*", " ", block)
        lines += [x.strip() for x in joined.splitlines() if x.strip().startswith("hearth ")]
    return lines


def _flags(command: typing.Any) -> set[str]:
    names = {opt for param in command.params for opt in (*param.opts, *param.secondary_opts)}
    return {name for name in names if name.startswith("-")} | {"--help"}


def _check_line(root: TyperGroup, line: str) -> str | None:
    """A problem with one documented command line, or None."""
    tokens = shlex.split(line, comments=True)[1:]
    command: typing.Any = root
    for token in tokens:
        if token.startswith("-") or not isinstance(command, TyperGroup):
            break
        if token not in command.commands:
            return f"`{token}` is not a subcommand of `{command.name or 'hearth'}`"
        command = command.commands[token]
        if command is root.commands.get("eval"):
            # `hearth eval` forwards its arguments to the eval kit's own Typer app.
            command = typer.main.get_command(eval_app)
    if isinstance(command, TyperGroup) and not any(t.startswith("-") for t in tokens):
        return f"`{command.name}` is a command group and the line names no subcommand"
    known = _flags(command) | (_flags(root) if command is root else set())
    for token in tokens:
        flag = token.split("=", 1)[0]
        if re.fullmatch(r"--[a-z][a-z0-9-]*|-[A-Za-z]", flag) and flag not in known:
            return f"`{flag}` is not an option of `{command.name}` (it has {sorted(known)})"
    return None


def test_every_documented_command_exists_with_those_flags() -> None:
    assert registry.present(), "the offers kinds are not registered, so `hearth offers` is missing"
    root = typer.main.get_command(app)
    assert isinstance(root, TyperGroup)
    root_flags = _flags(root)
    checked = skipped = 0
    for path in COMMAND_DOCS:
        for line in _command_lines(path):
            if line in UNPARSEABLE_COMMAND_LINES or "|" in shlex.split(line, comments=True):
                skipped += 1
                continue
            problem = _check_line(root, line)
            assert problem is None, f"{path.relative_to(ROOT)}: `{line}`: {problem}"
            checked += 1
    assert "--version" in root_flags
    assert skipped <= 3, f"{skipped} command lines were skipped; parse them instead"
    assert checked > 60, f"only {checked} command lines were checked; the parser lost the blocks"


def test_offers_commands_have_help_and_usage_names_those_that_print_json() -> None:
    root = typer.main.get_command(app)
    assert isinstance(root, TyperGroup)
    offers = root.commands["offers"]
    assert isinstance(offers, TyperGroup)
    listed = {name: command for name, command in offers.commands.items() if not command.hidden}
    assert not [name for name, command in listed.items() if not command.help]

    usage = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")
    sentence = re.search(r"`hearth offers` kinds returns structured output: (.+?)\.", usage, re.S)
    assert sentence, "USAGE.md no longer names the offers kinds that take --json"
    documented = set(re.findall(r"`([a-z_*]+)`", sentence.group(1)))
    prefixes = tuple(name[:-1] for name in documented if name.endswith("*"))
    takes_json = {name for name, command in listed.items() if "--json" in _flags(command)}
    assert takes_json == {
        name for name in listed if name in documented or (prefixes and name.startswith(prefixes))
    }


def _plain(value: object) -> object:
    """A default or documented value in the form TOML would write it."""
    if isinstance(value, Enum):
        return _plain(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_plain(item) for item in value]
        return sorted(items, key=repr) if isinstance(value, (set, frozenset)) else items
    return value


def _model_default(field: FieldInfo) -> object:
    if field.default is not PydanticUndefined:
        return _plain(field.default)
    if field.default_factory is None:
        return PydanticUndefined
    return _plain(field.default_factory())  # type: ignore[call-arg]


def _active_lines() -> list[tuple[str, str, FieldInfo]]:
    """(canonical name, `key = value` text, field) for each uncommented key line."""
    found: list[tuple[str, str, FieldInfo]] = []
    for block in re.findall(r"```toml\n(.*?)```", CONFIG_DOC.read_text(encoding="utf-8"), re.S):
        table: list[str] = []
        for raw in block.splitlines():
            line = raw.strip()
            if match := TABLE_LINE.match(line):
                table = match.group(1).split(".")
            elif not line.startswith("#") and (match := KEY_LINE.match(line)):
                resolved = _resolve([*table, match.group(1)])
                if resolved:
                    found.append((resolved[0], f"{match.group(1)} = {match.group(2)}", resolved[1]))
    return found


def test_documented_defaults_equal_the_models_defaults() -> None:
    """An uncommented key line shows the default. A setting with no default (None) is shown
    commented out, as an example; commented lines are not compared."""
    compared = 0
    for name, text, field in _active_lines():
        if text in ILLUSTRATIVE_DEFAULTS:
            continue
        documented = _plain(tomllib.loads(text)[text.split(" =")[0]])
        actual = _model_default(field)
        if actual is PydanticUndefined:
            continue  # a required setting (an egress route's proxy) has no default to show
        compared += 1
        assert documented == actual, (
            f"docs/CONFIGURATION.md line `{text}` shows {documented!r} for `{name}` "
            f"but Settings defaults to {actual!r}"
            + (" (comment the line out: it has no default)" if actual is None else "")
        )
    assert compared > 80, f"only {compared} defaults were compared; the parser lost the blocks"
