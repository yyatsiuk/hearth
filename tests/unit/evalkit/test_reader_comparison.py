import io
import json
from pathlib import Path

import pytest
from evals.tools.compare_readers import observe, read_scores, report, write_scores

from hearth.evalkit.cases import Case


def sample(name: str) -> Case:
    return Case(
        id=f"docs-{name}",
        category="docs",
        url=f"https://example.org/{name}",
        expect="ok",
        needles=("known passage",),
    )


def test_comparison_keeps_recorded_errors_and_shares_denominators(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    good, gap, failure = (sample(n) for n in ("good", "gap", "failure"))
    for case in (good, gap, failure):
        (first / f"{case.id}.md").write_text("known passage", encoding="utf-8")
        (first / f"{case.id}.json").write_text('{"status":"ok","ms":12}', encoding="utf-8")
    (second / f"{good.id}.md").write_text("known passage", encoding="utf-8")
    (second / f"{good.id}.json").write_text('{"status":"ok"}', encoding="utf-8")
    (second / f"{failure.id}.json").write_text(
        '{"status":"error","error":"timeout","ms":1000}', encoding="utf-8"
    )
    cases = (good, gap, failure)
    records = [observe(c, d.name, d) for d in (first, second) for c in cases]
    stream = io.StringIO()
    write_scores(stream, records)
    stream.seek(0)
    output = report(cases, read_scores(stream), set())
    assert "3 eligible cases, 2 shared attempts" in output
    assert "| second | 1/2 | 1/2 | 1/2 | 50.0% (2) | — | — |" in output
    assert "| second | 1 | 1 | 1 to 2 / 3 |" in output
    assert "| second | 1 | 1 | 1000 | 1000 | 0 | — |" in output
    assert "| first | 1 | 0 | 12 | 12 | 0 | — |" in output
    assert "1 shared attempts" in report(cases, records, {failure.id})
    with pytest.raises(ValueError, match="changed case"):
        report((good.model_copy(update={"needles": ("new gold",)}), gap, failure), records, set())


@pytest.mark.parametrize(
    "metadata", [None, {}, {"status": "ok"}, {"status": "ok", "url": "https://example.org/wrong"}]
)
def test_comparison_rejects_incomplete_or_mismatched_success(
    tmp_path: Path, metadata: dict[str, str] | None
) -> None:
    case = sample("good")
    if metadata is not None:
        (tmp_path / f"{case.id}.json").write_text(json.dumps(metadata), encoding="utf-8")
    if metadata is None or "url" in metadata:
        (tmp_path / f"{case.id}.md").write_text("known passage", encoding="utf-8")
    with pytest.raises(ValueError):
        observe(case, "Reader", tmp_path)


def test_renamed_capture_requires_matching_recorded_url(tmp_path: Path) -> None:
    case = sample("renamed")
    (tmp_path / f"{case.id}.md").write_text("known passage", encoding="utf-8")
    path = tmp_path / f"{case.id}.json"
    path.write_text(json.dumps({"id": "docs-old", "status": "ok"}), encoding="utf-8")
    with pytest.raises(ValueError, match="identity"):
        observe(case, "Reader", tmp_path)
    path.write_text(
        json.dumps({"id": "docs-old", "url": case.url, "status": "ok"}), encoding="utf-8"
    )
    assert observe(case, "Reader", tmp_path).full_pass


def test_refusal_label_and_subtype_are_scored_separately(tmp_path: Path) -> None:
    good = sample("good")
    refused = Case(
        id="protected-example",
        category="protected",
        url="https://example.org/refused",
        expect="blocked",
        block_kind="cloudflare_challenge",
    )
    (tmp_path / f"{good.id}.md").write_text("known passage", encoding="utf-8")
    (tmp_path / f"{good.id}.json").write_text('{"status":"ok"}', encoding="utf-8")
    path = tmp_path / f"{refused.id}.json"
    path.write_text(
        '{"status":"blocked","error":"refused","block_kind":"cloudflare_challenge"}',
        encoding="utf-8",
    )
    first = [observe(case, "A", tmp_path) for case in (good, refused)]
    path.write_text('{"status":"blocked","error":"refused"}', encoding="utf-8")
    second = [observe(case, "B", tmp_path) for case in (good, refused)]
    assert second[-1].full_pass is None
    output = report((good, refused), first + second, set())
    assert "| A | 1/1 | 1/1 | 0/1 | 1/1 |" in output
    assert "| B | 1/1 | 0/1 | 0/1 | 0/1 |" in output
