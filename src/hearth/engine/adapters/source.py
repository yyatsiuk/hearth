"""Clean links in source Markdown without rewriting code or nested badge labels."""

import re
from collections.abc import Mapping

from hearth.engine.urls import clean_url
from hearth.models import ScrapeOptions


def _end(text: str, start: int, opening: str, closing: str) -> int:
    depth = 0
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index
    return -1


def _key(label: str) -> str:
    return " ".join(label.split()).lower()


def _link(text: str, i: int, references: Mapping[str, str]) -> tuple[int, int, int, str] | None:
    start = i + int(text.startswith("![", i))
    close = _end(text, start, "[", "]")
    if close == -1:
        return None
    if text[close + 1 : close + 2] == "(":
        end = _end(text, close + 1, "(", ")")
        target = re.fullmatch(
            r"""(?:<([^<>]*)>|(\S+?))(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?""",
            text[close + 2 : end].strip(),
        )
        if end != -1 and target:
            return start, close, end, target[1] or target[2]
        return None
    end, label = close, text[start + 1 : close]
    if text[close + 1 : close + 2] == "[":
        end = _end(text, close + 1, "[", "]")
        if end == -1:
            return None
        label = text[close + 2 : end] or label
    target_url = references.get(_key(label))
    return (start, close, end, target_url) if target_url else None


def _autolink(text: str, i: int) -> tuple[int, str] | None:
    match = re.match(r"<?https?://[^\s<>\"`]+", text[i:])
    if not match or (i and text[i - 1] not in " \t\n(>"):
        return None
    raw = match[0].lstrip("<").rstrip(".,;:!?")
    while raw.endswith(")") and raw.count(")") > raw.count("("):
        raw = raw[:-1]
    end = i + int(match[0].startswith("<")) + len(raw)
    if match[0].startswith("<") and text[end : end + 1] == ">":
        end += 1
    return end, raw


def _alone(text: str, start: int, end: int) -> bool:
    """Whether text[start:end] is everything on its line."""
    before = text[text.rfind("\n", 0, start) + 1 : start]
    line_end = text.find("\n", end)
    after = text[end : len(text) if line_end == -1 else line_end]
    return not before.strip() and not after.strip()


def _inline(
    text: str,
    base: str,
    options: ScrapeOptions,
    links: list[str],
    references: Mapping[str, str],
    depth: int = 0,
    *,
    in_label: bool = False,
) -> str:
    if depth > 32:
        raise ValueError("Markdown link nesting exceeds limit")
    result: list[str] = []
    i = 0
    while i < len(text):
        if text[i] == "\\":
            result.append(text[i : i + 2])
            i += 2
            continue
        if text[i] == "`":
            ticks = re.match(r"`+", text[i:])
            assert ticks is not None
            end = text.find(ticks[0], i + len(ticks[0]))
            end = i + len(ticks[0]) if end == -1 else end + len(ticks[0])
            result.append(text[i:end])
            i = end
            continue
        # A link's label is never a second link: `[https://x](https://x)` is one link.
        auto = _autolink(text, i) if text[i] in {"<", "h"} and not in_label else None
        if auto:
            end, raw = auto
            resolved = clean_url(raw, base)
            if resolved:
                links.append(resolved)
                target = resolved.replace("(", "%28").replace(")", "%29")
                result.append(f"[{raw}]({target})" if options.include_links else raw)
                i = end
                continue
        image = text.startswith("![", i)
        if text[i] == "[" or image:
            parsed = _link(text, i, references)
            if parsed:
                start, close, end, target = parsed
                label = _inline(
                    text[start + 1 : close],
                    base,
                    options,
                    links,
                    references,
                    depth + 1,
                    in_label=True,
                )
                resolved = clean_url(target, base)
                if resolved and resolved.startswith(("http://", "https://")) and not image:
                    links.append(resolved)
                if image and not options.include_images:
                    # An image alone on its line is a figure, and a section can be nothing
                    # else; badges sit inside links or beside text and stay out.
                    figure = depth == 0 and label.strip() and _alone(text, i, end + 1)
                    label = f"[Image: {label.strip()}]" if figure else ""
                elif resolved and options.include_links and label:
                    resolved = resolved.replace("(", "%28").replace(")", "%29")
                    label = ("!" if image else "") + f"[{label}]({resolved})"
                result.append(label)
                i = end + 1
                continue
        result.append(text[i])
        i += 1
    return "".join(result)


def _definitions(markdown: str) -> tuple[list[tuple[str, bool]], dict[str, str]]:
    lines: list[tuple[str, bool]] = []
    references: dict[str, str] = {}
    fence = ""
    for line in markdown.splitlines(keepends=True):
        ticks = re.match(r"^(?:[ \t]*> ?)*[ \t]*(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if ticks:
            if not fence and not (ticks[1][0] == "`" and "`" in ticks[2]):
                fence = ticks[1]
            elif ticks[1].startswith(fence) and not ticks[2].strip():
                fence = ""
            lines.append((line, True))
        elif fence:
            lines.append((line, True))
        elif definition := re.match(r"^ {0,3}\[([^\]]+)\]:\s*(?:<([^>]+)>|(\S+))", line):
            references.setdefault(_key(definition[1]), definition[2] or definition[3])
        else:
            lines.append((line, False))
    return lines, references


def clean_markdown(markdown: str, base: str, options: ScrapeOptions) -> tuple[str, tuple[str, ...]]:
    links: list[str] = []
    lines, references = _definitions(markdown)
    result: list[str] = []
    prose: list[str] = []
    for line, code in lines:
        if code:
            result.extend((_inline("".join(prose), base, options, links, references), line))
            prose = []
        else:
            prose.append(line)
    result.append(_inline("".join(prose), base, options, links, references))
    return "".join(result), tuple(dict.fromkeys(links))


_FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?\r?\n)??---[ \t]*(?:\r?\n|\Z)", re.S)
# A line of YAML: a comment, a list item, a flow value, a continuation, or `key:`.
_YAML_LINE = re.compile(r"""[ \t]|#|-(?:[ \t]|$)|[\[\]{}]|[\w"'][^:\n]*:(?:[ \t]|$)""")


def split_front_matter(markdown: str) -> tuple[str, str]:
    """A Markdown file's leading YAML block (without its `---` lines) and the document after it.

    Left in place, the closing `---` turns the last metadata line into a setext heading.
    A page can also open with a horizontal rule: the block counts only when every line in
    it reads as YAML and at least one is more than a comment ("# Title" between two rules
    is a heading).
    """
    match = _FRONT_MATTER.match(markdown)
    if match is None:
        return "", markdown
    lines = [line for line in (match.group(1) or "").splitlines() if line.strip()]
    data = [line for line in lines if not line.lstrip().startswith("#")]
    if not data or not all(_YAML_LINE.match(line) for line in lines):
        return "", markdown
    return match.group(1), markdown[match.end() :]


def close_fences(markdown: str) -> str:
    """Keep each API-supplied fragment from consuming subsequent generated structure."""
    fence = ""
    prefix = ""
    for line in markdown.splitlines():
        match = re.match(r"^((?:[ \t]*> ?)*[ \t]*)(`{3,}|~{3,})(.*)$", line)
        if not match:
            continue
        run, tail = match[2], match[3]
        if not fence and not (run[0] == "`" and "`" in tail):
            fence, prefix = run, match[1]
        elif fence and run[0] == fence[0] and len(run) >= len(fence) and not tail.strip():
            fence = ""
    return markdown.rstrip("\n") + "\n" + prefix + fence if fence else markdown
