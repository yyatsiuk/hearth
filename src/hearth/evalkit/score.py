"""Pure, shared scorer for hearth and independently captured baselines."""

import re
from urllib.parse import urldefrag, urlsplit, urlunsplit

from hearth.evalkit.cases import Case
from hearth.evalkit.normalization import _matching, normalise, squash
from hearth.models import BrowserTimings, Frozen, Status


class CaseScore(Frozen):
    id: str
    category: str
    fingerprint: str
    expect: Status
    status: Status
    block_kind: str | None = None
    status_ok: bool
    recall: float
    spacing: float = 1
    noise: float
    structure: float
    words: int
    ms: int
    ms_defined: bool = True
    timings: BrowserTimings = BrowserTimings()
    missing_needles: tuple[str, ...] = ()
    present_anti_needles: tuple[str, ...] = ()
    failed_structure: tuple[str, ...] = ()
    error: str | None = None
    recall_defined: bool = True
    spacing_defined: bool = True
    noise_defined: bool = True
    structure_defined: bool = True

    @property
    def returned(self) -> bool:
        return self.words > 0

    @property
    def passed(self) -> bool:
        return (
            self.error is None
            and self.status_ok
            and self.recall == 1
            and self.noise == 0
            and self.structure == 1
        )


normalize = normalise


def _link_key(url: str) -> str:
    # An empty HTTP path and '/' name the same resource; paths and queries stay distinct.
    # Decode only unreserved characters and Markdown-escaped parentheses, never URL separators.
    def decode(match: re.Match[str]) -> str:
        char = chr(int(match[0][1:], 16))
        return char if char.isascii() and (char.isalnum() or char in "-._~()") else match[0].upper()

    parts = urlsplit(re.sub(r"%[0-9a-fA-F]{2}", decode, url))
    return urlunsplit(parts._replace(path=parts.path or "/"))


def _link_targets(markdown: str) -> set[str]:
    links: set[str] = set()
    for match in re.finditer(r"\]\(", markdown):
        end = _matching(markdown, match.end() - 1, "(", ")")
        if end != -1:
            target = markdown[match.end() : end].strip().split(maxsplit=1)
            if target:
                links.add(_link_key(target[0].strip("<>")))
    return links


def structure_checks(case: Case, markdown: str) -> tuple[bool, ...]:
    in_fence = ""
    prose: list[str] = []
    code_blocks = 0
    for original in markdown.splitlines():
        # Quotes can contain real headings, tables and fences (ruanyifeng-restful).
        line = re.sub(r"^(?:\s*> ?)+", "", original)
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if match:
            if not in_fence:
                in_fence = match[1]
                code_blocks += 1
            elif match[1].startswith(in_fence):
                in_fence = ""
        elif not in_fence:
            prose.append(line)
    text = "\n".join(prose)
    values = {
        "headings": len(re.findall(r"^#{1,6}\s+\S", text, re.M)),
        "code_blocks": code_blocks,
        "tables": len(re.findall(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*\|?\s*$", text, re.M)),
    }
    checks = [
        values[name] >= threshold
        for name in values
        if (threshold := getattr(case.structure, "min_" + name)) > 0
    ]
    links = _link_targets(text)
    for url in case.structure.links:
        expected = _link_key(url)
        # A link to a section still preserves a requested document link; explicit sections matter.
        candidates = links if "#" in expected else {urldefrag(link)[0] for link in links}
        checks.append(expected in candidates)
    return tuple(checks)


def score(  # noqa: PLR0913 - metrics from independently recorded output metadata
    case: Case,
    markdown: str,
    *,
    status: Status = "ok",
    block_kind: str | None = None,
    ms: int = 0,
    ms_defined: bool = True,
    error: str | None = None,
    timings: BrowserTimings | None = None,
) -> CaseScore:
    text = normalise(markdown)
    compact = text.replace(" ", "")  # normalise has collapsed every whitespace run to a space.
    missing = tuple(n for n in case.needles if squash(n) not in compact)
    found = tuple(n for n in case.needles if n not in missing)
    spacing = sum(normalise(n) in text for n in found) / len(found) if found else 0
    noise = tuple(n for n in case.anti_needles if squash(n) in compact)
    checks = structure_checks(case, markdown)
    return CaseScore(
        id=case.id,
        category=case.category,
        fingerprint=case.fingerprint,
        expect=case.expect,
        status=status,
        block_kind=block_kind,
        status_ok=status == case.expect and (not case.block_kind or block_kind == case.block_kind),
        recall=1 - len(missing) / len(case.needles) if case.needles else 1,
        spacing=spacing if case.needles else 1,
        noise=len(noise) / len(case.anti_needles) if case.anti_needles else 0,
        structure=sum(checks) / len(checks) if checks else 1,
        words=len(markdown.split()),
        ms=ms,
        ms_defined=ms_defined,
        timings=timings or BrowserTimings(),
        missing_needles=missing,
        present_anti_needles=noise,
        failed_structure=tuple(str(i) for i, passed in enumerate(checks) if not passed),
        error=error,
        recall_defined=bool(case.needles),
        spacing_defined=bool(found),
        noise_defined=bool(case.anti_needles),
        structure_defined=bool(checks),
    )
