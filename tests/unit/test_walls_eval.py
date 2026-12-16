"""Wall experiments must not manufacture gains from retries, cache hits, or missing reads."""

import asyncio
import importlib
import json
import os
import shlex
import sys
import time
from itertools import pairwise
from pathlib import Path

import pytest

from hearth.config import Settings
from hearth.engine.ladder import outcomes
from hearth.policy.gate import PolicyGate
from tests.support.platform import needs_fcntl, posix_modes, posix_processes

# evals/walls is a maintainer's benchmark tool that locks with fcntl and kills process groups;
# it runs on macOS and Linux only, and nothing here reaches product code in src/.
pytestmark = [needs_fcntl, posix_processes]


def test_wall_reader_makes_one_attempt_and_keeps_missing_answers(tmp_path: Path) -> None:
    runner = importlib.import_module("evals.walls.run")
    counter = tmp_path / "attempts"
    script = (
        "from pathlib import Path; import sys; "
        "p=Path(sys.argv[1]); p.write_text(p.read_text()+'x' if p.exists() else 'x'); "
        "sys.exit(1)"
    )
    command = shlex.join([sys.executable, "-c", script, str(counter), "{url}"])
    result = runner.read(command, "https://example.org/page", timeout=5)
    assert counter.read_text(encoding="utf-8") == "x"
    assert result["status"] == "no_answer"


def test_reader_substitutes_url_as_one_argument_without_a_shell(tmp_path: Path) -> None:
    runner = importlib.import_module("evals.walls.run")
    marker = tmp_path / "must-not-exist"
    url = f"https://example.org/?x=$(touch {marker})&y='quoted'"
    script = "import json,sys; print(json.dumps({'status':'ok','markdown':sys.argv[1]}))"
    command = shlex.join([sys.executable, "-c", script, "{url}"])
    result = runner.read(command, url, timeout=5)
    assert result["markdown"] == url
    assert not marker.exists()


def test_baseline_command_forces_fresh_local_read() -> None:
    runner = importlib.import_module("evals.walls.run")
    argv = shlex.split(runner.hearth_command("/an install/bin/hearth"))
    assert argv[0] == "/an install/bin/hearth"
    assert {"--fresh", "--no-fallback", "--no-browser-recovery", "--json"}.issubset(argv)


def test_paired_comparison_does_not_treat_no_answer_as_a_loss() -> None:
    scorer = importlib.import_module("evals.walls.score")
    case = {"id": "one", "group": "wall", "quotes": ["The original paper has actual text"]}
    readable = {
        "status": "ok",
        "markdown": "The original paper has actual text. " * 30,
    }
    result = scorer.paired([case], {"one": {"status": "no_answer"}}, {"one": readable}, "wall")
    assert result == {"paired": 0, "before": 0, "after": 0, "gains": 0, "losses": 0}


def test_an_empty_success_is_not_a_correct_refusal() -> None:
    scorer = importlib.import_module("evals.walls.score")
    case = {"id": "gone", "group": "refusal"}
    assert scorer.judge(case, {"status": "ok", "markdown": ""}) == "false page"
    assert scorer.judge(case, {"status": "not_found", "markdown": ""}) == "correct"


def test_challenge_shell_is_never_recovered_even_when_it_contains_a_quote() -> None:
    scorer = importlib.import_module("evals.walls.score")
    case = {"id": "wall", "group": "wall", "quotes": ["Verify you are human"]}
    result = {"status": "ok", "markdown": "Verify you are human. " * 40}
    assert scorer.judge(case, result) == "shell"


def test_selection_caps_each_host_and_excludes_its_subdomains(tmp_path: Path) -> None:
    runner = importlib.import_module("evals.walls.run")
    cases = [
        {
            "id": str(i),
            "host": "docs.example.org" if i < 8 else "other.example.com",
            "url": f"https://example.org/{i}",
            "group": "wall",
            "source": "public",
            "protection": "cloudflare_challenge",
        }
        for i in range(12)
    ]
    source = tmp_path / "cases.jsonl"
    source.write_text("\n".join(json.dumps(case) for case in cases), encoding="utf-8")
    selected = runner.select_cases(
        source, split="all", max_per_host=3, exclude_hosts=("example.org",)
    )
    assert len(selected) == 3
    assert {case["host"] for case in selected} == {"other.example.com"}
    assert selected == runner.select_cases(
        source, split="all", max_per_host=3, exclude_hosts=("example.org",)
    )


def _command(script: str, *arguments: str) -> str:
    return shlex.join([sys.executable, "-c", script, *arguments, "{url}"])


@pytest.mark.parametrize(
    "output",
    [
        "{}",
        "[]",
        '{"status": 12}',
        '{"status":"ok","markdown":[]}',
        "{broken",
        "Hearth could not complete this request: daemon unavailable",
        "URL: https://example-forum.com/\nStatus: BLOCKED (http_429)",
    ],
)
def test_invalid_json_is_not_page_text(output: str) -> None:
    reader = importlib.import_module("evals.walls.reader")
    result = reader.read(
        _command("import sys; print(sys.argv[1])", output), "https://example.org", 5
    )
    assert result["status"] == "no_answer"


def test_json_failure_survives_nonzero_exit_and_keeps_metadata() -> None:
    reader = importlib.import_module("evals.walls.reader")
    doc = {
        "status": "blocked",
        "tier": "browser",
        "http_status": 429,
        "meta": {"probe_retry_after": "45", "unrelated": "private"},
        "diagnostics": {"warnings": ["challenge"]},
        "block": {"kind": "cloudflare_challenge"},
    }
    result = reader.read(
        _command("import sys; print(sys.argv[1]); sys.exit(1)", json.dumps(doc)),
        "https://example.org",
        5,
    )
    assert result["status"] == "blocked"
    assert result["tier"] == "browser"
    assert result["http_status"] == 429
    assert result["retry_after"] == "45"
    assert "meta" not in result
    assert result["warnings"] == ["challenge"]
    assert result["kind"] == "cloudflare_challenge"
    assert result["ms"] >= 0


def test_cached_success_is_excluded_even_from_imported_results() -> None:
    reader = importlib.import_module("evals.walls.reader")
    scorer = importlib.import_module("evals.walls.score")
    doc = {"status": "ok", "markdown": "Actual paper text " * 100, "cached": True, "tier": "cache"}
    result = reader.read(
        _command("import sys; print(sys.argv[1])", json.dumps(doc)), "https://example.org", 5
    )
    assert result["status"] == "no_answer"
    assert result["reason"] == "cached_result"
    assert scorer.judge({"group": "wall"}, doc) == "not run"


@pytest.mark.parametrize("argument", ["--url={url}", "prefix{url}"])
def test_embedded_url_placeholders_are_rejected(argument: str) -> None:
    reader = importlib.import_module("evals.walls.reader")
    with pytest.raises(ValueError, match="standalone"):
        reader.read(shlex.join([sys.executable, argument]), "https://example.org", 5)


def test_output_and_diagnostics_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = importlib.import_module("evals.walls.reader")
    monkeypatch.setattr(reader, "MAX_OUTPUT_BYTES", 1024)
    monkeypatch.setattr(reader, "MAX_STDERR_BYTES", 80)
    result = reader.read(_command("print('a' * 1000000)"), "https://example.org", 5)
    assert result["status"] == "no_answer"
    assert result["reason"] == "output_limit"
    result = reader.read(
        _command(
            "import json,sys; print('a' * 10000, file=sys.stderr); "
            "print(json.dumps({'status':'ok','markdown':'page'}))"
        ),
        "https://example.org",
        5,
    )
    assert result["status"] == "ok"
    assert len(result["stderr"]) <= 80


@pytest.mark.slow
@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_and_cancellation_kill_owned_helpers(tmp_path: Path, cancel: bool) -> None:
    reader = importlib.import_module("evals.walls.reader")
    ready, leaked = tmp_path / "ready", tmp_path / "leaked"
    helper = "import sys,time; from pathlib import Path; time.sleep(.8); Path(sys.argv[1]).touch()"
    script = (
        "import subprocess,sys,time; from pathlib import Path; "
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[3]]); "
        "Path(sys.argv[2]).touch(); time.sleep(30)"
    )
    task = asyncio.create_task(
        reader.read_async(
            _command(script, helper, str(ready), str(leaked)),
            "https://example.org",
            5 if cancel else 0.3,
        )
    )
    async with asyncio.timeout(4):
        while not ready.exists():  # noqa: ASYNC110 - child signals readiness with a local file
            await asyncio.sleep(0.01)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await task)["status"] == "timeout"
    await asyncio.sleep(0.9)
    assert not leaked.exists()


def test_control_uses_baseline_needles_and_paired_changes_are_exact() -> None:
    scorer = importlib.import_module("evals.walls.score")
    control = {
        "id": "control",
        "group": "control",
        "quotes": ["irrelevant engine quote"],
        "needles": [
            "First original sentence here",
            "Second original sentence here",
            "Third sentence here",
        ],
    }
    assert (
        scorer.judge(
            control,
            {
                "status": "ok",
                "markdown": "First original sentence here. Second original sentence here.",
            },
        )
        == "kept"
    )
    cases = [{"id": str(i), "group": "refusal"} for i in range(4)]
    before = {
        "0": {"status": "ok", "markdown": ""},
        "1": {"status": "error"},
        "2": {"status": "no_answer"},
    }
    after = {
        "0": {"status": "error"},
        "1": {"status": "ok", "markdown": ""},
        "2": {"status": "error"},
        "3": {"status": "error"},
    }
    assert scorer.paired(cases, before, after, "refusal") == {
        "paired": 2,
        "before": 1,
        "after": 1,
        "gains": 1,
        "losses": 1,
    }
    assert scorer.judge(cases[0], {"status": "timeout"}) == "timeout"
    assert scorer.sign_test(5, 0) == 0.0625
    assert scorer.sign_test(0, 0) == 1


def _write_cases(path: Path, hosts: list[str]) -> None:
    path.write_text(
        "\n".join(
            json.dumps(
                {
                    "id": str(i),
                    "host": host,
                    "url": f"https://{host}/{i}",
                    "group": "wall",
                    "source": "public",
                    "protection": "cloudflare_challenge",
                    "quotes": ["The original paper has actual text"],
                }
            )
            for i, host in enumerate(hosts)
        ),
        encoding="utf-8",
    )


def _gate() -> PolicyGate:
    async def resolve(host: str) -> tuple[str, ...]:
        return ("8.8.8.8",)  # A synthetic DNS answer; tests never open a network connection.

    return PolicyGate(
        Settings(policy_defaults={"default_min_interval_s": 0, "default_jitter_s": 0}),
        resolver=resolve,
    )


@posix_modes
async def test_interleaving_resume_spacing_permissions_and_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = importlib.import_module("evals.walls.run")
    source, output = tmp_path / "cases.jsonl", tmp_path / "run"
    _write_cases(source, ["example.org"] * 3 + ["deny.example.org", "no-retry.example.org"])
    gate = _gate()
    policy = gate.settings._policy_paths[0]
    policy.write_text(
        '[[policy]]\nhost="deny.example.org"\ndeny=true\n'
        '[[policy]]\nhost="no-retry.example.org"\nretry_on_block=false\n',
        encoding="utf-8",
    )
    args = runner.parser().parse_args(
        [
            "--cases",
            str(source),
            "--out-dir",
            str(output),
            "--split",
            "all",
            "--gap",
            "0.04",
            "--reader",
            "a=reader-a {url}",
            "--reader",
            "b=reader-b {url}",
        ]
    )
    starts = []

    async def fake_read(command: str, url: str, deadline_s: float) -> dict:
        starts.append((url, command.split(maxsplit=1)[0], time.monotonic()))
        return {"status": "blocked", "markdown": "", "ms": 1}

    monkeypatch.setattr(runner, "read_async", fake_read)
    await runner.run_experiment(args, gate)
    assert len(starts) == 6
    assert all(b[2] - a[2] >= 0.035 for a, b in pairwise(starts))
    for first, second in zip(starts[::2], starts[1::2], strict=True):
        assert first[0] == second[0]
        assert first[1] != second[1]
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["selected_case_ids"]) == {"0", "1", "2"}
    assert {r["source"] for r in manifest["provenance"]} == {"public"}
    for name in ("manifest.json", "results.a.jsonl", "results.b.jsonl"):
        assert (output / name).stat().st_mode & 0o777 == 0o600
    # Model two never-attempted rows by retaining only the first result AND intent.
    # An intent without its result is tested separately and must never dispatch again.
    for name in ("results.b.jsonl", "attempts.b.jsonl"):
        path = output / name
        path.write_text(path.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    starts.clear()
    resume_at = time.monotonic()
    await runner.run_experiment(args, gate)
    assert len(starts) == 2
    assert starts[0][2] - resume_at >= 0.035
    assert starts[1][2] - starts[0][2] >= 0.035
    assert (
        json.loads((output / "manifest.json").read_text(encoding="utf-8"))["started_at"]
        == manifest["started_at"]
    )
    args.seed = 2
    with pytest.raises(ValueError, match="configuration"):
        await runner.run_experiment(args, gate)


@pytest.mark.parametrize(
    "signal",
    [{"http_status": 429}, {"http_status": 503, "retry_after": "60"}, {"kind": "rate_limited"}],
)
async def test_rate_limit_stops_only_its_host_across_readers_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signal: dict[str, object]
) -> None:
    runner = importlib.import_module("evals.walls.run")
    source, output = tmp_path / "cases.jsonl", tmp_path / "run"
    _write_cases(source, ["example-forum.com"] * 2 + ["other.example.org"])
    args = runner.parser().parse_args(
        [
            "--cases",
            str(source),
            "--out-dir",
            str(output),
            "--split",
            "all",
            "--gap",
            "0",
            "--reader",
            "a=reader-a {url}",
            "--reader",
            "b=reader-b {url}",
        ]
    )
    calls = []

    async def fake_read(command: str, url: str, deadline_s: float) -> dict:
        calls.append(url)
        if "example-forum.com" in url:
            return {"status": "blocked", "markdown": "", **signal}
        return {"status": "ok", "markdown": "Synthetic control"}

    monkeypatch.setattr(runner, "read_async", fake_read)
    gate = _gate()
    await runner.run_experiment(args, gate)
    assert len([url for url in calls if "example-forum.com" in url]) == 1
    assert calls.count("https://other.example.org/2") == 2
    calls.clear()
    await runner.run_experiment(args, gate)
    assert calls == []


@pytest.mark.parametrize("limit", [1, 2])
async def test_active_read_limit_leaves_slots_free_during_host_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    runner = importlib.import_module("evals.walls.run")
    source = tmp_path / "cases.jsonl"
    hosts = [f"host-{i}.example.org" for i in range(4)]
    _write_cases(source, hosts)
    args = runner.parser().parse_args(
        [
            "--cases",
            str(source),
            "--out-dir",
            str(tmp_path / "run"),
            "--hosts",
            "4",
            "--split",
            "all",
            "--gap",
            "120",
            "--reader",
            "a=read {url}",
            "--reader",
            "b=read {url}",
            *(["--attempt-concurrency", "1"] if limit == 1 else []),
        ]
    )
    assert args.attempt_concurrency == limit
    starts: asyncio.Queue[str] = asyncio.Queue()
    finish = asyncio.Semaphore(0)

    async def fake_read(command: str, url: str, deadline_s: float) -> dict:
        starts.put_nowait(url)
        await finish.acquire()
        return {"status": "ok", "markdown": "Synthetic article."}

    monkeypatch.setattr(runner, "read_async", fake_read)
    run = asyncio.create_task(runner.run_experiment(args, _gate()))
    try:
        async with asyncio.timeout(3):
            first_requests = [await starts.get() for _ in range(limit)]
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(starts.get(), timeout=0.05)
            for _ in range(len(hosts) - limit):
                finish.release()
                first_requests.append(await starts.get())
            assert len(set(first_requests)) == len(hosts)
    finally:
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run


def test_selection_is_stable_after_source_reordering_and_preserves_split(tmp_path: Path) -> None:
    data = importlib.import_module("evals.walls.data")
    path = tmp_path / "cases.jsonl"
    _write_cases(path, ["example.org"] * 10 + ["example.com"] * 10)
    selected = data.select_cases(path, split="all")
    path.write_text(
        "\n".join(reversed(path.read_text(encoding="utf-8").splitlines())), encoding="utf-8"
    )
    assert data.select_cases(path, split="all") == selected
    assert len(selected) == 10
    dev = data.select_cases(path, split="dev")
    holdout = data.select_cases(path, split="holdout")
    assert not {c["host"] for c in dev} & {c["host"] for c in holdout}
    assert len(dev) + len(holdout) == 10


async def test_policy_change_after_selection_stops_later_reader_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = importlib.import_module("evals.walls.run")
    source, output = tmp_path / "cases.jsonl", tmp_path / "run"
    _write_cases(source, ["example.org"] * 2)
    gate = _gate()
    args = runner.parser().parse_args(
        [
            "--cases",
            str(source),
            "--out-dir",
            str(output),
            "--split",
            "all",
            "--gap",
            "0",
            "--reader",
            "a=reader-a {url}",
        ]
    )
    calls = []

    async def fake_read(command: str, url: str, deadline_s: float) -> dict:
        calls.append(url)
        gate.settings._policy_paths[0].write_text(
            '[[policy]]\nhost="example.org"\nretry_on_block=false\n', encoding="utf-8"
        )
        return {"status": "blocked", "markdown": "", "ms": 1}

    monkeypatch.setattr(runner, "read_async", fake_read)
    await runner.run_experiment(args, gate)
    assert len(calls) == 1
    rows = runner.load(output / "results.a.jsonl")
    assert {row["status"] for row in rows.values()} == {"blocked", "policy_excluded"}


def test_scorer_reports_sample_denominators_and_group_latency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scorer = importlib.import_module("evals.walls.score")
    source, results = tmp_path / "cases.jsonl", tmp_path / "results.jsonl"
    _write_cases(source, ["example.org"] * 10)
    results.write_text(
        json.dumps({"id": "0", "status": "blocked", "ms": 400}) + "\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        sys, "argv", ["score", str(results), "--cases", str(source), "--split", "all"]
    )
    scorer.main()
    report = capsys.readouterr().out
    assert "Selected subset: 1 cases on 1 hosts" in report
    assert "wall: 0/1 recovered; selected 1" in report
    assert "median 0.400s, p90 0.400s" in report
    assert "weak ground truth" in report


async def test_cancellation_during_spawn_still_owns_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = importlib.import_module("evals.walls.reader")
    real_spawn = asyncio.create_subprocess_exec
    created, release = asyncio.Event(), asyncio.Event()
    processes = []

    async def delayed_spawn(*args, **kwargs):
        process = await real_spawn(*args, **kwargs)
        processes.append(process)
        created.set()
        await release.wait()
        return process

    monkeypatch.setattr(reader.asyncio, "create_subprocess_exec", delayed_spawn)
    task = asyncio.create_task(
        reader.read_async(_command("import time; time.sleep(30)"), "https://example.org", 5)
    )
    await asyncio.wait_for(created.wait(), 4)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 4)
    assert processes[0].returncode is not None


@pytest.mark.parametrize(
    ("host", "url_host"),
    [("example.org", "www.example.org"), ("www.example.org", "www.www.example.org")],
)
async def test_admission_accepts_one_www_prefix_without_rewriting_case_host(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    url_host: str,
) -> None:
    runner = importlib.import_module("evals.walls.run")
    case = {"id": "one", "host": host, "url": f"https://{url_host}/page"}
    gate = _gate()
    checked = []
    original_allows = gate.allows

    async def record_policy_url(url: str):
        checked.append(url)
        return await original_allows(url)

    monkeypatch.setattr(gate, "allows", record_policy_url)
    admitted, excluded = await runner.admitted_cases([case], gate)
    assert admitted == [case]
    assert admitted[0]["host"] == host
    assert excluded == []
    assert checked == [case["url"]]
    # A deny against the actual www host still excludes the unprefixed case label.
    gate.settings._policy_paths[0].write_text(
        f'[[policy]]\nhost="{url_host}"\ndeny=true\n', encoding="utf-8"
    )
    assert await runner.admitted_cases([case], gate) == ([], ["one"])


@pytest.mark.parametrize(
    ("host", "url_host"),
    [
        ("example.org", "docs.example.org"),
        ("example.org", "www.docs.example.org"),
        ("example.org", "www.www.example.org"),
        ("www.example.org", "example.org"),
        ("example.org", "example.com"),
    ],
)
async def test_admission_rejects_other_host_aliases(host: str, url_host: str) -> None:
    runner = importlib.import_module("evals.walls.run")
    with pytest.raises(ValueError, match="Case host differs"):
        await runner.admitted_cases(
            [{"id": "one", "host": host, "url": f"https://{url_host}/page"}], _gate()
        )


def test_actual_hearth_timeouts_never_score_as_correct_refusals() -> None:
    reader = importlib.import_module("evals.walls.reader")
    scorer = importlib.import_module("evals.walls.score")
    case = {"id": "gone", "group": "refusal"}
    document = outcomes.error("https://example.org", "timeout")
    result = reader._answer(document.model_dump_json().encode(), 1)
    assert result["status"] == "timeout"
    assert result["reported_status"] == "error"
    for row in (result, document.model_dump(mode="json"), {"status": "error", "kind": "timeout"}):
        assert scorer.judge(case, row) == "timeout"


def test_missing_success_content_is_not_an_answer_or_a_paired_failure() -> None:
    reader = importlib.import_module("evals.walls.reader")
    scorer = importlib.import_module("evals.walls.score")
    case = {"id": "one", "group": "wall", "quotes": ["The original paper has actual text"]}
    missing = {"status": "ok"}
    assert reader._answer(json.dumps(missing).encode(), 0)["status"] == "no_answer"
    assert scorer.judge(case, missing) == "not run"
    readable = {"status": "ok", "markdown": "The original paper has actual text. " * 30}
    assert scorer.paired([case], {"one": missing}, {"one": readable}, "wall")["paired"] == 0
    assert scorer.judge({"group": "refusal"}, {"status": "ok", "markdown": ""}) == "false page"


@posix_modes
@pytest.mark.parametrize("interruption", ["cancel", "crash"])
async def test_interrupted_attempt_is_fsynced_then_resumed_without_redispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interruption: str,
) -> None:
    runner = importlib.import_module("evals.walls.run")
    data = importlib.import_module("evals.walls.data")
    source, output = tmp_path / "cases.jsonl", tmp_path / "run"
    _write_cases(source, ["example.org"])
    args = runner.parser().parse_args(
        [
            "--cases",
            str(source),
            "--out-dir",
            str(output),
            "--split",
            "all",
            "--gap",
            "0",
            "--reader",
            "a=reader-a {url}",
        ]
    )
    entered, never = asyncio.Event(), asyncio.Event()
    calls, synced = [], []
    real_fsync = os.fsync

    def record_fsync(fd: int) -> None:
        real_fsync(fd)
        synced.append(os.fstat(fd).st_ino)

    async def interrupted(command: str, url: str, deadline_s: float) -> dict:
        calls.append(url)
        entered.set()
        await never.wait()
        raise RuntimeError("Synthetic reader crash")

    monkeypatch.setattr(data.os, "fsync", record_fsync)
    monkeypatch.setattr(runner, "read_async", interrupted)
    task = asyncio.create_task(runner.run_experiment(args, _gate()))
    await asyncio.wait_for(entered.wait(), 4)
    journal = output / "attempts.a.jsonl"
    try:
        assert journal.exists()
        assert journal.stat().st_mode & 0o777 == 0o600
        assert journal.stat().st_ino in synced
        assert data.load(journal)["0"]["reader"] == "a"
    finally:
        if interruption == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            never.set()
            with pytest.raises(ExceptionGroup, match="TaskGroup"):
                await task

    async def unexpected(command: str, url: str, deadline_s: float) -> dict:
        calls.append(url)
        return {"status": "blocked", "markdown": ""}

    monkeypatch.setattr(runner, "read_async", unexpected)
    await runner.run_experiment(args, _gate())
    assert len(calls) == 1
    row = data.load(output / "results.a.jsonl")["0"]
    assert row["status"] == "no_answer"
    assert row["reason"] == "interrupted_attempt"


@pytest.mark.parametrize("field", ["url", "quotes", "needles"])
async def test_selected_content_mutation_is_rejected_by_resume_and_scoring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    runner = importlib.import_module("evals.walls.run")
    scorer = importlib.import_module("evals.walls.score")
    source, output = tmp_path / "cases.jsonl", tmp_path / "run"
    _write_cases(source, ["example.org", "example.com"])
    args = runner.parser().parse_args(
        [
            "--cases",
            str(source),
            "--out-dir",
            str(output),
            "--split",
            "all",
            "--gap",
            "0",
            "--reader",
            "a=reader-a {url}",
        ]
    )

    async def fake_read(command: str, url: str, deadline_s: float) -> dict:
        return {"status": "blocked", "markdown": "", "ms": 1}

    monkeypatch.setattr(runner, "read_async", fake_read)
    await runner.run_experiment(args, _gate())
    source.write_text(
        "\n".join(reversed(source.read_text(encoding="utf-8").splitlines())), encoding="utf-8"
    )
    await runner.run_experiment(args, _gate())  # Row ordering must not change identity.
    cases = list(runner.load(source).values())
    cases[0][field] = "https://example.com/replacement" if field == "url" else ["Changed evidence"]
    source.write_text("\n".join(json.dumps(case) for case in cases), encoding="utf-8")
    with pytest.raises(ValueError, match="case content"):
        await runner.run_experiment(args, _gate())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "score",
            str(output / "results.a.jsonl"),
            "--cases",
            str(source),
            "--split",
            "all",
        ],
    )
    with pytest.raises(ValueError, match="case content"):
        scorer.main()


def test_exited_reader_helper_is_killed_without_losing_its_answer() -> None:
    reader = importlib.import_module("evals.walls.reader")
    script = (
        "import subprocess,sys,json; "
        "subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
        "print(json.dumps({'status':'ok','markdown':'page text'}))"
    )
    result = reader.read(_command(script), "https://example.org", timeout=2)
    assert result["status"] == "ok"
    assert result["markdown"] == "page text"
    assert result["ms"] < 1500


def test_legacy_manifest_scoring_requires_explicit_unverified_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scorer = importlib.import_module("evals.walls.score")
    source, results = tmp_path / "cases.jsonl", tmp_path / "results.a.jsonl"
    _write_cases(source, ["example.org"])
    case = json.loads(source.read_text(encoding="utf-8"))
    source.write_text(json.dumps({**case, "group": "refusal"}) + "\n", encoding="utf-8")
    results.write_text(
        json.dumps({"id": "0", "status": "error", "kind": "timeout", "ms": 500}) + "\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.json"
    legacy = {"version": 1, "selected_case_ids": ["0"]}
    manifest.write_text(json.dumps(legacy), encoding="utf-8")
    argv = ["score", str(results), "--cases", str(source), "--split", "all"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(ValueError, match="allow-unverified-legacy"):
        scorer.main()
    monkeypatch.setattr(sys, "argv", [*argv, "--allow-unverified-legacy"])
    scorer.main()
    report = capsys.readouterr().out
    assert "legacy manifest" in report
    assert "refusal: 0/1 correct" in report
    assert "timeout" in report
    assert json.loads(manifest.read_text(encoding="utf-8")) == legacy


def test_unverified_legacy_opt_in_never_bypasses_new_manifest_fingerprints(tmp_path: Path) -> None:
    data = importlib.import_module("evals.walls.data")
    scorer = importlib.import_module("evals.walls.score")
    source = tmp_path / "cases.jsonl"
    _write_cases(source, ["example.org"])
    cases = data.load(source)
    hashes = data.case_hashes(list(cases.values()))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"version": 2, "selected_case_ids": ["0"], "case_hashes": hashes}),
        encoding="utf-8",
    )
    changed = {"0": {**cases["0"], "url": "https://example.org/changed"}}
    with pytest.raises(ValueError, match="case content"):
        scorer._selected_ids(manifest, changed, {}, allow_legacy=True)
    with pytest.raises(ValueError, match="fingerprint"):
        scorer._selected_ids(manifest, cases, {"0": {"status": "blocked", "case_hash": "stale"}})


def test_legacy_run_cannot_be_resumed_or_rewritten(tmp_path: Path) -> None:
    data = importlib.import_module("evals.walls.data")
    path = tmp_path / "manifest.json"
    legacy = {"version": 1, "selected_case_ids": []}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    with pytest.raises(ValueError, match="Legacy runs"):
        data.prepare_manifest(tmp_path, {"version": 2, "selected_case_ids": [], "case_hashes": {}})
    assert json.loads(path.read_text(encoding="utf-8")) == legacy


def test_baseline_command_disables_configured_browser_recovery():
    reader = importlib.import_module("evals.walls.reader")
    argv = reader.command_argv(reader.hearth_command("/example/bin/hearth"), "https://example.org/")
    assert argv[0] == "/example/bin/hearth"
    assert "--no-browser-recovery" in argv
    assert argv[argv.index("--browser") + 1] == "public"
    assert all(not arg.startswith("HEARTH_") for arg in argv)
