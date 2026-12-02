"""Read a named option from its declaration through its own explanatory paragraphs."""

import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import groupby

from hearth.passage_blocks import Block
from hearth.passage_budget import opening
from hearth.passage_literal import text_read
from hearth.passage_ranking import Hit, _matcher
from hearth.passage_table_headers import cells

_NAME = r"(?:--?)?[A-Za-z][\w-]*"
_PATH = r"\.?[A-Za-z][\w-]*(?:\.[A-Za-z][\w-]*)+"
_TOKEN = re.compile(rf"(?<![\w.-])(?:{_PATH}|{_NAME})(?!\w|[.-]\w)")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_LABEL = re.compile(r"^\s*(?P<item>[-*+]\s+)?\*\*`?(" + _NAME + r")`?\*\*(?(item)(?:\s|$)|$)")
_OPTION = r"--?[A-Za-z0-9][\w-]*"
_FLAG = re.compile(
    rf"({_OPTION}(?:,\s*{_OPTION})*)(?:[ =](?:<[^>]+>|\[[^\]]+\]|[A-Z][A-Z0-9_]*))?$"
)
_HEADING = re.compile(r"(?i)\s+(?:directive|setting|option|parameter|property)$")


def _parts(name: str) -> str:
    return " ".join(_CAMEL.sub(" ", name).replace("_", " ").replace("-", " ").lower().split())


def _identifier(word: str) -> bool:
    return bool(any(mark in word for mark in "._-") or _CAMEL.search(word) or word.isupper())


def _declared(name: str, source: str) -> bool:
    # Bare uppercase words also label fund holdings, countries and products.
    return (
        not (name.isalpha() and name.isupper())
        or f"`{name}`" in source
        or _HEADING.search(source) is not None
    )


@dataclass(frozen=True, slots=True)
class _Asked:
    literals: frozenset[str]
    names: frozenset[str]
    spellings: tuple[str, ...]
    prose: str

    @classmethod
    def read(cls, query: str) -> "_Asked":
        terms = _TOKEN.findall(query)
        identifiers = [t for t in terms if _identifier(t) and len(t) > 1]
        # A spelled-out name is contiguous prose. Punctuation and a different
        # identifier interrupt it: "--open-full" cannot name "--open".
        return cls(
            frozenset(t if t.startswith("-") else t.lower() for t in terms),
            frozenset(_parts(t.rsplit(".", 1)[-1]) for t in identifiers if not t.startswith("-")),
            tuple(t for t in identifiers if not t.startswith("-")),
            " " + " ".join(t.lower() if t.isalpha() else "/" for t in terms) + " ",
        )

    def matches(self, name: str) -> bool:
        if name.startswith("-"):
            return name in self.literals
        if name.lower() in self.literals:
            return True
        parts = _parts(name)
        if " " not in parts:
            return False
        return parts in self.names or (_identifier(name) and f" {parts} " in self.prose)


@dataclass(frozen=True, slots=True)
class _Entry:
    name: str
    label: Block | None
    body: tuple[Block, ...]


def _flag(text: str, asked: _Asked) -> str:
    if declaration := _FLAG.fullmatch(text):
        names = [m[0] for m in re.finditer(_OPTION, declaration[1])]
        return next((name for name in names if asked.matches(name)), names[0])
    return ""


def _inline(block: Block, asked: _Asked) -> str:
    text = block.text.replace(r"\_", "_")
    if block.kind == "table":
        first = cells(text.partition("\n")[0])
        if (
            len(first) == 2
            and text_read(first[0]).strip(" []:").casefold() == "syntax"
            and (match := re.match(r"`(" + _NAME + r")\b", first[1].strip()))
        ):
            return match[1]
    if (
        block.kind != "prose"
        or block.source_word
        or not text.lstrip().startswith(("-", "+", "*", "`"))
    ):
        return ""
    if match := _LABEL.match(text):
        return match[2]
    return _flag(text_read(text).strip("` "), asked) if len(text) < 120 else ""


def _heading(title: str, asked: _Asked) -> str:
    name = _HEADING.sub("", text_read(title)).strip("` ")
    if opt := _flag(name, asked):
        return opt
    return (
        name if re.fullmatch(rf"(?:{_PATH}|[a-zA-Z][\w-]*(?: [a-zA-Z][\w-]*){{0,5}})", name) else ""
    )


def _entries(page: tuple[Block, ...], asked: _Asked) -> Iterator[_Entry]:
    common = set(page[0].path).intersection(page[-1].path) if page else set()
    for path, it in groupby(page, key=lambda b: b.path):
        group = tuple(it)
        # Only its own heading can name the entry. A heading spanning the entire
        # page names the manual, even when its title is also a command.
        heading = _heading(path[-1].title, asked) if path and path[-1] not in common else ""
        named = (
            heading
            and asked.matches(heading)
            and (_identifier(heading) or _parts(heading) in asked.names)
            and _declared(heading, path[-1].title)
            # A method signature opens an API entry. Its parameters and return
            # type need the method reader, which preserves the complete declaration.
            and not re.search(rf"\b{re.escape(heading)}\s*\(", text_read(group[0].text))
        )
        start = 0
        label = None
        name = heading if named else ""
        for end, block in enumerate(group):
            marker = _inline(block, asked)
            if not marker:
                continue
            # A syntax table under the same heading supplies its metadata.
            if label is None and marker.lower() == name.lower() and end == start:
                continue
            if name:
                yield _Entry(name, label, group[start:end])
            name = (
                marker
                if asked.matches(marker) and _identifier(marker) and _declared(marker, block.text)
                else ""
            )
            label = block
            start = end + 1
        if name:
            yield _Entry(name, label, group[start:])


def _passage(entry: _Entry, match: Callable[[str], Hit], query: str) -> tuple[Block, ...]:
    # Some manuals open every directive with a table of links to the same metadata
    # fields. Keep it when the question asks for one of its fields.
    body = [b for b in entry.body if b.kind == "prose" and b.text]
    label = entry.label
    if entry.body and entry.body[0].kind == "table":
        table = entry.body[0]
        fields = [cells(line)[0] for line in table.text.splitlines() if cells(line)]
        if any(match(text_read(field)).terms for field in fields):
            label = table
    short_codes = set(re.findall(r"\b[A-Z]\b", query))

    def terms(block: Block) -> frozenset[str]:
        codes = (c for c in short_codes if f"`{c}`" in block.text)
        return match(block.text).terms.union(codes) - match(entry.name).terms

    # The label itself can hold the entire explanation in a bold list item.
    if not body:
        return (label,) if label and label.kind == "prose" else ()
    if sum(len(b.text) for b in body) <= 520:
        picked = tuple(body)
    else:
        best = max(range(len(body)), key=lambda i: len(terms(body[i])))
        winner = body[best]
        selected = {best}
        # A second question about the same option can be answered several
        # paragraphs later. Preserve its own best paragraph when the first
        # passage has none of that clause's content words.
        clauses = re.split(r"\band\s+(?=what|which|where|when|why|how|whether)", query, flags=re.I)
        if len(clauses) == 2:
            for clause in clauses:
                wanted = match(clause).terms - match(entry.name).terms
                if wanted and not (wanted & terms(winner)):
                    index = max(range(len(body)), key=lambda i: len(wanted & terms(body[i])))
                    if wanted & terms(body[index]):
                        selected.add(index)
        picked = tuple(
            b
            for i, b in enumerate(body)
            if i in selected
            or (b.source and b.source == winner.source and abs(i - best) <= 1)
            or (i == best + 1 and len(b.text) <= 120 and terms(b))
        )
    return (label, *picked) if label else picked


def _spelling(entry: _Entry, asked: _Asked, unique: bool, page: tuple[Block, ...]) -> str:
    """Resolve the question spelling that a declaration earns, including its owner."""
    name = _parts(entry.name)
    if (entry.name if entry.name.startswith("-") else entry.name.lower()) in asked.literals:
        return entry.name
    for term in asked.spellings:
        owner, _, leaf = term.lstrip(".").rpartition(".")
        if _parts(leaf) != name:
            continue
        if not owner:
            return term
        block = entry.label or next(iter(entry.body), None)
        if block is None:
            continue
        parents = [_parts(text_read(h.title).strip("`.")) for h in block.path]
        if parents and parents[-1] == name:
            parents.pop()
        wanted = [_parts(part) for part in owner.split(".")]
        if parents[-len(wanted) :] == wanted:
            return term
        # A flat manual may print the full path in examples and the leaf as the
        # heading. It identifies that entry only if the leaf has no other owner.
        if len(parents) <= 1 and unique:
            pattern = re.compile(
                rf"(?<![\w.-])\.?((?:[a-z][\w-]*\.)+){re.escape(leaf)}(?!\w|[.-]\w)", re.I
            )
            owners = {
                m[1][:-1].casefold() for b in page for m in pattern.finditer(text_read(b.text))
            }
            if owners == {owner.casefold()}:
                return term
    # The reverse spelling, a prose question about spool pressure and a heading
    # `spool_pressure`, supplies all its separate words as evidence.
    return name if f" {name} " in asked.prose else ""


def setting_passage(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    """Prefer a manual's definition over references to the same option in other entries."""
    asked = _Asked.read(query)
    entries = list(_entries(page, asked))
    if not entries:
        return ()
    # "spool_load" may be printed as "Spool Load". If the manual defines both
    # forms separately, the definition spelled exactly as asked takes precedence.
    counts = Counter(_parts(e.name) for e in entries)
    literal = {_parts(e.name) for e in entries if e.name.lower() in asked.literals}
    match = _matcher(query, focused=True)
    answers: dict[str, list[tuple[frozenset[str], tuple[Block, ...]]]] = {}
    for entry in entries:
        if _parts(entry.name) in literal and entry.name.lower() not in asked.literals:
            continue
        spelling = _spelling(entry, asked, counts[_parts(entry.name)] == 1, page)
        if not spelling or not (excerpt := _passage(entry, match, query)):
            continue
        named = match(spelling).terms
        found = named.union(*(match(b.text).terms for b in excerpt))
        answers.setdefault(spelling.lower().lstrip("."), []).append((found, excerpt))
    if not answers or len(answers) > 3:
        return ()
    requested = match(query).terms
    winners = []
    for same_name in answers.values():
        size = max(len(terms) for terms, _ in same_name)
        best = [(terms, blocks) for terms, blocks in same_name if len(terms) == size]
        if len(best) != 1:
            return ()  # The same name under two owners needs other evidence.
        winners.extend(best)
    # A comparison may have an explicit cross-reference explaining both names.
    # Otherwise each definition is needed for what it says about its own option.
    winners.sort(key=lambda item: len(item[0]), reverse=True)
    found, excerpt = winners[0]
    if requested - found and len(found) <= 1:
        return ()
    if len(winners) > 1 and not set(answers) <= found:
        excerpt = tuple(sorted({b for _, group in winners for b in group}, key=lambda b: b.start))
    # An option can be an ingredient of a procedure. Its own definition should
    # yield when a paragraph elsewhere names it and covers two additional terms.
    # The declaration itself is evidence that an incidental mention lacks.
    covered = found.union(*(match(h.title).terms for b in excerpt for h in b.path))
    identifiers = set(answers) & requested
    if requested - covered and identifiers:
        for block in page:
            if block.kind == "prose":
                hits = match(block.text).terms
                if identifiers <= hits and len(hits) >= len(covered) + 2:
                    return ()
    visible = opening(excerpt, limit)
    # A tight ceiling that fits only the option's name cannot deliver its answer.
    only_label = len(visible) == 1 < len(excerpt) and _flag(
        text_read(visible[0].text).strip("` "), asked
    )
    return () if only_label else visible
