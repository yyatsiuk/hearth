# Contributing

**hearth is closed to contributions for now.** Pull requests opened here won't be reviewed or
merged. You're welcome to fork hearth and change it however you like under the
[Apache-2.0 licence](LICENSE). The rest of this guide is for working on your own fork.

Everyone taking part in this project follows the [Code of Conduct](CODE_OF_CONDUCT.md).

Read [docs/DESIGN.md](docs/DESIGN.md) before changing behaviour: it says what is in scope,
what is out, and the evidence for each choice. [AGENTS.md](AGENTS.md) holds the rules every
change follows, whether a person or a coding agent writes it. The most important ones:

- Bot protection (AGENTS.md rule 1): hearth reads pages behind bot protection the way
  other open-source readers do. A blocked page is classified and reported, never returned
  as content.
- Tests and evals never fetch a page that needs a login, and never send more than two
  concurrent requests to one host. hearth's own signed-in features (`hearth unlock`, the
  connected browser) are tested against local fixtures.
- No keys, tokens, cookies or personal data in code, tests, fixtures or commits.

## Set up

```bash
uv sync --frozen
```

## Checks

One script runs the gates a pull request must pass (ruff check, ruff format, mypy and the
unit tests, which need no browser and no network). Run it before you push; the local run is
the gate. The workflow in `.github/workflows/ci.yml` runs the same script on pushes to `main` and on pull
requests, on macOS with Python 3.13 (the version in `.python-version`). Python 3.12 is supported and
is not tested in CI; the browser suite (`pytest -m browser`) runs locally only.

The tests that read scanned PDF pages use macOS text recognition, a system service: when it does
not answer within 120 s they skip with that reason (`pytest -rs` shows it) instead of failing, and
`hearth doctor` shows its state.

```bash
./scripts/check.sh            # all gates, including fast and slow unit tests in parallel
./scripts/check.sh --fix      # let ruff fix what it can first
```

For a shorter development loop, omit cases marked `slow`. A file or keyword selection runs
serially by default. Parallel runs use up to eight workers. On a busy machine,
set `PYTEST_XDIST_AUTO_NUM_WORKERS=2` to use two with `-n auto` or the full gate.

```bash
uv run pytest -q -n auto -m "not slow" tests/unit
uv run pytest -q tests/unit/engine -k detect
```

The browser suite drives Chrome against a local fixture server.
Connected-browser tests open real Google Chrome for Testing windows. Closing one fails the test.

```bash
uv run pytest -q -m browser tests/browser
```

Product checks start the real daemon in temporary `HEARTH_HOME` directories and exercise
the CLI and MCP end to end. They are manual, not part of CI:

```bash
uv run python -m tests.support.check_product --local   # no live web, no paid calls
uv run python -m tests.support.check_service           # daemon lifecycle, socket, MCP stdio
uv run python -m tests.support.search_product          # needs the SearXNG container
```

Coverage is reported, not gated. Test the logic that can be wrong in interesting ways
(distillation, block detection, policy, URL handling, output budgets, parsers); core logic
at roughly 60–80% is the target.

## Evals

Extraction quality is measured, not argued. Cases live in `evals/cases/*.yaml`: a URL,
verbatim strings that must appear, boilerplate that must not, and structure checks.
The snapshots are stored locally. If you have none, capture the pages once before scoring them offline.

```bash
uv run hearth eval capture            # store a snapshot of every case (~/.hearth/evals)
uv run hearth eval run --offline      # score extraction from the snapshots, in seconds
uv run hearth eval check              # short verdict against the accepted run; exit 1 on a regression
uv run hearth eval run --live         # the whole ladder against the live web
uv run hearth eval compare RUN_A RUN_B   # two runs side by side: run directories or evals/accepted.json
uv run python evals/tools/search_eval.py --backend hearth   # 48 known-item searches
```

`evals/accepted.json` is the ratchet: a change is accepted only if no category's recall
drops by more than two points and no passing case starts failing. `hearth eval baseline`
spends Firecrawl credits and is run by the maintainer only.

## License

hearth is licensed under [Apache-2.0](LICENSE), and contributions are accepted under the
same license. New runtime dependencies must pass the license allowlist in
`tests/unit/test_repo_rules.py`. Its MPL-2.0 exception is specific to unmodified certifi.
Keep GPL, AGPL and LGPL packages out of hearth and its tests.

## Pull requests

Branch from `main` as `feat/<topic>` or `fix/<topic>` and use conventional commits
(`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`). The pull request says what
changed, how it was verified (commands and results, eval numbers where relevant), and any
deviation from the design with its evidence. Commit messages and pull request descriptions
carry no tool or AI attribution lines.

Coding agents: [AGENTS.md](AGENTS.md) has the code map, step-by-step recipes for common
changes and the traps already hit in this repository. `CLAUDE.md` imports it for Claude
Code, and `.claude/settings.json` pre-approves the read-only gate commands and denies the
ones that spend credits or rewrite history.
