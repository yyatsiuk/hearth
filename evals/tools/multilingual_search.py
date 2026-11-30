"""Multilingual search check: are the first six results about the question, in any script?

    HEARTH_HOME=$(mktemp -d) uv run python evals/tools/multilingual_search.py \
        [--hearth PATH] [--only ID] [--lang] [--save FILE]

Each case in evals/search/multilingual.yaml is one generic question with two or three forms
of its subject. A result is on-topic when its title, snippet or address (decoded) contains
one of them, ignoring case and accents. Per query this prints how many of the first six
results are on-topic, the engine that listed each off-topic one, and the engines that were
not ok. It runs live through `hearth search --json` (one search per case, 3 s apart, the
daemon of the HEARTH_HOME it runs under, stopped at the end) and is not a unit test.
`--lang` also passes each case's language code to `hearth search --lang`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

FIRST = 6
SPACING_S = 3.0


def fold(text: str) -> str:
    """Case and accents removed, so "Crème" and "creme" compare equal."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def address(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        host = host.encode("ascii").decode("idna")
    except UnicodeError:
        pass
    return f"{host} {unquote(parts.path)} {unquote(parts.query)}"


def on_topic(result: dict[str, Any], words: list[str]) -> bool:
    text = fold(f"{result.get('title', '')} {result.get('snippet', '')} {address(result['url'])}")
    return any(fold(word) in text for word in words)


def search(hearth: str, case: dict[str, Any], with_lang: bool) -> dict[str, Any]:
    command = [hearth, "search", case["query"], "-n", str(FIRST), "--json"]
    if with_lang:
        command += ["--lang", case["lang"]]
    out = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    if not out.stdout.strip():
        return {"results": [], "engines": [], "warnings": [out.stderr.strip()[-300:]]}
    response: dict[str, Any] = json.loads(out.stdout)
    return response


def report(case: dict[str, Any], response: dict[str, Any]) -> tuple[int, int]:
    results = response.get("results", [])[:FIRST]
    off = [
        f"#{place} {'+'.join(result.get('engines', [])) or '?'}"
        for place, result in enumerate(results, 1)
        if not on_topic(result, case["words"])
    ]
    hits = len(results) - len(off)
    unhealthy = [
        f"{engine['name']}: {'' if engine.get('ok') else 'failed, '}{engine.get('reason') or ''}"
        for engine in response.get("engines", [])
        if not engine.get("ok") or engine.get("reason")
    ]
    print(
        f"{case['id']:18s} {case['lang']:3s} {hits}/{len(results)} on-topic"
        f" | off-topic: {', '.join(off) or '-'}"
        f" | engines: {'; '.join(unhealthy) or 'all ok'}",
        flush=True,
    )
    return hits, len(results)


def main() -> int:
    parser = argparse.ArgumentParser(description="Multilingual search check.")
    parser.add_argument("--hearth", default="hearth", help="the hearth command to run")
    parser.add_argument(
        "--cases", type=Path, default=Path(__file__).parents[1] / "search" / "multilingual.yaml"
    )
    parser.add_argument("--only", action="append", help="case id (repeatable)")
    parser.add_argument("--lang", action="store_true", help="pass each case's language code")
    parser.add_argument("--save", type=Path, help="write every response here as JSON")
    args = parser.parse_args()

    cases = yaml.safe_load(args.cases.read_text(encoding="utf-8"))
    cases = [c for c in cases if not args.only or c["id"] in args.only]
    saved: dict[str, Any] = {}
    hits = shown = 0
    try:
        for index, case in enumerate(cases):
            if index:
                time.sleep(SPACING_S)
            response = search(args.hearth, case, args.lang)
            saved[case["id"]] = response
            got, of = report(case, response)
            hits, shown = hits + got, shown + of
    finally:
        subprocess.run([args.hearth, "daemon", "stop"], capture_output=True, check=False)
        if args.save:
            args.save.write_text(json.dumps(saved, ensure_ascii=False, indent=1), "utf-8")
    print(f"\n{hits} of {shown} results on-topic in the first {FIRST} of {len(cases)} queries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
