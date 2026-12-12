from evals.capability import isolation


def test_bench_runs_the_pinned_codex_release_not_the_updater_link() -> None:
    # 2026-12-12: ~/.local/bin/codex moved to 0.177.3; its new trace format broke the Codex arms.
    assert isolation.CODEX.parts[-3:] == (isolation.CODEX_RELEASE, "bin", "codex")
    assert isolation.CODEX_RELEASE.startswith("0.170.0-")
    assert ".local" not in isolation.CODEX.parts
