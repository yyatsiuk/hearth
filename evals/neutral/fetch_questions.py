# /// script
# requires-python = ">=3.12"
# dependencies = ["pyarrow==22.0.0"]
# ///
"""Rebuild the frozen questions privately from the publishers' raw downloads."""

import argparse
import csv
import hashlib
import io
import json
import subprocess
import sys
from collections.abc import Iterable
from importlib import import_module
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.neutral.sample import (
    FROZEN_SHA256,
    SETS,
    Question,
    Sample,
    Source,
    default_directory,
    external,
    load_sample,
    question_id,
    write_private,
)

URLS = {
    "simpleqa": "https://openaipublic.blob.core.windows.net/simple-evals/simple_qa_test_set.csv",
    "sealqa": "https://huggingface.co/datasets/vtllms/sealqa/resolve/"
    "0e75db526ad93dd039714897b7631afc03510e30/seal-hard.parquet",
    "frames": "https://huggingface.co/datasets/google/frames-benchmark/resolve/"
    "58d9fb6330f3ab1316d1eca12e5e8ef23dcc22ef/test.tsv",
}


def publisher_rows(dataset: str, url: str) -> Iterable[Source]:
    # Fetch only the HTTPS raw file; curl uses the platform's trusted certificate store.
    raw = subprocess.check_output(  # noqa: S603
        [  # noqa: S607
            "curl",
            "--disable",
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-time",
            "120",
            "--",
            url,
        ]
    )
    if dataset == "sealqa":
        parquet = import_module("pyarrow.parquet")

        table = parquet.read_table(
            io.BytesIO(raw), columns=["question", "answer", "freshness", "effective_year"]
        )
        return [
            Source(
                question=r["question"],
                gold=r["answer"],
                freshness=r["freshness"],
                effective_year=r["effective_year"],
            )
            for r in table.to_pylist()
        ]
    delimiter, question, answer = (
        (",", "problem", "answer") if dataset == "simpleqa" else ("\t", "Prompt", "Answer")
    )
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), delimiter=delimiter)
    if not {question, answer}.issubset(rows.fieldnames or []):
        raise ValueError(f"{dataset}: publisher columns changed")
    return [Source(question=r[question], gold=r[answer]) for r in rows]


def match_rows(dataset: str, sample: list[Sample], rows: Iterable[Source]) -> list[Question]:
    wanted = {s.id: s for s in sample if s.dataset == dataset}
    found: dict[str, Question] = {}
    for row in rows:
        question, gold = row["question"], row["gold"]
        if not isinstance(question, str) or not isinstance(gold, str):
            raise ValueError(f"{dataset}: publisher row has a missing question or answer")
        identifier = question_id(dataset, question)
        if identifier in wanted:
            if identifier in found:
                raise ValueError(f"{dataset}: duplicate publisher id {identifier}")
            found[identifier] = Question(
                set=dataset, **row, id=identifier, core=wanted[identifier].core
            )
    if missing := wanted.keys() - found.keys():
        raise ValueError(
            f"{dataset}: publisher file changed; missing ids: {', '.join(sorted(missing))}"
        )
    return [found[key] for key in wanted]


def write_questions(path: Path, questions: list[Question], expected: str | None = None) -> str:
    data = "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in questions).encode()
    digest = hashlib.sha256(data).hexdigest()
    if expected and digest != expected:
        raise ValueError(
            f"publisher content or sample order changed: expected {expected}, got {digest}"
        )
    write_private(path, data)
    return digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=default_directory(),
        help="external directory or .jsonl file (default $HEARTH_EVALS_DIR/neutral)",
    )
    for dataset, url in URLS.items():
        parser.add_argument(f"--{dataset}-url", default=url, help=f"{dataset} raw HTTPS file")
    args = parser.parse_args()
    if args.out is None:
        parser.error("set HEARTH_EVALS_DIR or pass --out outside the repository")
    try:
        path = external(args.out)
        if path.suffix != ".jsonl":
            path = external(path / "questions.jsonl")
        sample = load_sample()
        matched: dict[str, Question] = {}
        for dataset in SETS:
            rows = publisher_rows(dataset, getattr(args, f"{dataset}_url"))
            questions = match_rows(dataset, sample, rows)
            matched.update((q["id"], q) for q in questions)
            print(f"{dataset}: {len(questions)}")
        digest = write_questions(path, [matched[s.id] for s in sample], FROZEN_SHA256)
    except ImportError:
        parser.exit(
            1, "SealQA uses Parquet. Run uv run --script evals/neutral/fetch_questions.py\n"
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"reconstruction failed: {exc}\n")
    print(f"total: {len(matched)}, core: {sum(s.core for s in sample)}, sha256: {digest}")


if __name__ == "__main__":
    main()
