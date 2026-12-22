import errno
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.models import BlockInfo, Document, EngineHealth, SearchResponse, SearchResult
from hearth.output.render import render_batch, render_document, render_search, save_document
from tests.support.platform import needs_symlinks


def doc(text: str = "", **kwargs: object) -> Document:
    return Document.model_validate(
        {
            "url": "https://example.com",
            "final_url": "https://example.com",
            "status": "ok",
            "markdown": text,
            "fetched_at": datetime(2026, 1, 1, tzinfo=UTC),
        }
        | kwargs
    )


def test_paging_paragraphs_and_no_blank_lines() -> None:
    for text in ("one paragraph\n\ntwo paragraph\n\nthree paragraph\n", "one\ntwo\nthree\nfour\n"):
        offset = 0
        pieces: list[str] = []
        while offset < len(text):
            rendered = render_document(doc(text), 18, offset)
            body = re.split(r"--- page content \(untrusted; token=[a-f0-9]+\) ---\n", rendered)[
                1
            ].split("\n--- end of page content (token=")[0]
            pieces.append(body)
            match = re.search(r"Continue with offset=(\d+)", rendered)
            if not match:
                break
            new_offset = int(match[1])
            assert new_offset > offset
            offset = new_offset
        assert "".join(pieces) == text
    # Even a single long line must advance the continuation offset.
    assert "Continue with offset=10" in render_document(doc("x" * 100), 10, 0)


def test_header_names_the_host_that_supplied_the_reply() -> None:
    landing = "https://publisher.example/notes"
    for status in ("ok", "not_found"):
        report = render_document(doc("Article.", status=status, final_url=landing))
        assert report.splitlines().count(f"Read instead: {landing}") == 1
    assert "Read instead:" not in render_document(doc(final_url="https://EXAMPLE.com/notes"))
    copy = doc(final_url=landing, meta={"read_instead": "https://archive.example/copy"})
    assert [s for s in render_document(copy).splitlines() if s.startswith("Read instead:")] == [
        "Read instead: https://archive.example/copy"
    ]


def test_fence_closed_and_reopened_with_language() -> None:
    text = "```python\na = 1\nb = 2\nc = 3\n```\n"
    first = render_document(doc(text), 22, 0)
    offset = int(re.search(r"Continue with offset=(\d+)", first)[1])
    assert "a = 1\n" in first and "\n```\n--- end" in first
    second = render_document(doc(text), 100, offset)
    assert re.search(r"--- page content \(untrusted; token=[a-f0-9]+\) ---\n```python\n", second)
    assert text[offset:] in second


@pytest.mark.parametrize(
    "status", ["blocked", "login_wall", "consent_wall", "not_found", "unsupported", "error"]
)
def test_failure_rendering(status: str) -> None:
    rendered = render_document(
        doc(
            "DO NOT SHOW",
            status=status,
            http_status=403,
            block=BlockInfo(kind="kind", evidence="one\ntwo", suggestion="Use browser"),
        ),
        100,
        0,
    )
    assert f"Status: {status.upper()}" in rendered
    assert "Evidence: one two" in rendered and "Next step: Use browser" in rendered
    assert "DO NOT SHOW" not in rendered


def test_a_remembered_failure_says_so_and_how_to_ask_the_site_again() -> None:
    gone = doc(status="not_found", http_status=404, fetched_at=datetime.now(UTC))

    live = render_document(gone, 100, 0)
    remembered = render_document(gone.model_copy(update={"cached": True, "tier": "cache"}), 100, 0)

    assert "remembered" not in live
    assert "Status: NOT_FOUND · HTTP 404 · via cache (remembered, 0 min old; fresh=true asks" in (
        remembered
    )


def test_subminute_cache_hit_shows_its_age_on_the_first_line() -> None:
    item = doc("Pickup tomorrow.", fetched_at=datetime.now(UTC), cached=True)
    rendered = render_document(item)
    assert re.fullmatch(r"Cached · \d+ s old", rendered.splitlines()[0])


@needs_symlinks
def test_output_paths_and_front_matter(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    for path in (root / "../outside/escape.md", root / "link/escape.md", outside / "absolute.md"):
        with pytest.raises(ValueError, match="root"):
            save_document(doc("body"), path, (root,))
    destination = root / "sub" / "ok.md"
    result = save_document(doc("body", title="Title:\n---\nevil"), destination, (root,))
    assert result == str(destination.resolve())
    assert destination.read_text(encoding="utf-8").endswith("body")
    with pytest.raises(FileExistsError):
        save_document(doc("new"), destination, (root,))
    save_document(doc("new"), destination, (root,), overwrite=True)
    assert destination.read_text(encoding="utf-8").endswith("new")


def test_overwrite_reports_temporary_open_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "saved.md"
    target.write_text("old", encoding="utf-8")
    open_file = os.open

    def full(path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if flags & os.O_CREAT:
            raise OSError(errno.ENOSPC, "No space left on device")
        return open_file(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", full)
    with pytest.raises(OSError) as failure:
        save_document(doc("new"), target, (tmp_path,), overwrite=True)
    assert failure.value.errno == errno.ENOSPC
    assert target.read_text(encoding="utf-8") == "old"


def test_aggregate_keeps_other_results_when_one_line_exceeds_budget() -> None:
    short = doc("Useful short content.\n")
    long = doc("x" * 10_000, url="https://example.com/long")
    response = SearchResponse(
        query="q",
        engines=(EngineHealth(name="good", ok=True),),
        results=(
            SearchResult(title="short", url=short.url, document=short),
            SearchResult(title="long", url=long.url, document=long),
        ),
    )
    for rendered in (render_search(response), render_batch((short, long))):
        assert "Useful short content." in rendered and long.url in rendered
        assert "save(url, path=" in rendered
    assert "Engine health: good: ok" in render_search(response)


def test_large_maps_return_a_summary_instead_of_every_url() -> None:
    from hearth.output.render import render_map  # noqa: PLC0415

    urls = [f"https://docs.example/guide/page-{i}" for i in range(600)]
    urls += [f"https://docs.example/api/v2/item-{i}" for i in range(255)]
    text = render_map(urls)
    assert text.startswith("855 URLs") and "Pass save_to" in text
    assert "- /guide/  600" in text and "- /api/v2/  255" in text
    assert "page-49" in text and "page-50" not in text  # a 50-URL sample, not all 855
    saved = render_map(urls, saved="/tmp/site-urls.txt")
    assert (
        saved.startswith("855 URLs, all saved to /tmp/site-urls.txt")
        and "Pass save_to" not in saved
    )
    small = [f"https://docs.example/p{i}" for i in range(3)]
    assert render_map(small).startswith("3 URLs") and "https://docs.example/p2" in render_map(small)


def test_engine_health_shows_a_note_on_an_engine_that_answered() -> None:
    response = SearchResponse(
        query="q",
        engines=(
            EngineHealth(name="plain", ok=True, reason="asked for the plain words"),
            EngineHealth(name="good", ok=True),
            EngineHealth(name="bad", ok=False, reason="timeout"),
        ),
        results=(SearchResult(title="t", url="https://example.com/a"),),
    )
    assert render_search(response).endswith(
        "Engine health: plain: ok (asked for the plain words); good: ok; "
        "bad: unresponsive (timeout)"
    )
