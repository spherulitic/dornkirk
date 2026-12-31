# Development

This document covers local development, testing, formatting, and running the examples. For director-facing usage see [README.md](../README.md); for the technical reference see [reference.md](reference.md); for architecture see [architecture.md](architecture.md).

Requirements:

- Python 3.13 or newer
- [uv](https://docs.astral.sh/uv/)

Set up the environment and run the checks:

```sh
uv sync --locked          # dev/test group includes Textual for TUI interaction tests
# or for only the optional TUI runtime extra in an application environment:
uv sync --extra tui
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest
uv build
```

Textual is an optional extra (`dornkirk[tui]`) and is also included in the `dev`
dependency group for tests/CI; mandatory runtime dependencies remain empty.

To apply formatting and safe lint fixes:

```sh
uv run ruff format .
uv run ruff check --fix .
```

Run the runnable examples against fresh temporary paths:

```sh
uv run python examples/headless_setup.py /tmp/dornkirk-setup.db
uv run python examples/headless_tournament.py /tmp/dornkirk-tournament.db
uv run python examples/pairing.py /tmp/dornkirk-pairing.db
uv run python examples/e5_pairing.py /tmp/dornkirk-e5-pairing.db
```

Run the E4 example plan and scenario through the headless CLI:

```sh
rm -rf /tmp/dornkirk-e4
mkdir -p /tmp/dornkirk-e4
uv run python -m dornkirk.cli prepare examples/lab_plan.toml \
  --database /tmp/dornkirk-e4/real-tournament.db
uv run python -m dornkirk.cli run examples/lab_plan.toml examples/lab_scenario.toml \
  --output /tmp/dornkirk-e4/run
uv run python -m dornkirk.cli batch examples/lab_plan.toml examples/lab_scenario.toml \
  --seeds 1-3 --output /tmp/dornkirk-e4/batch
```

Run the E5 example plan (Quartile block, Swiss as-of, KOTH/QOTH options/seeds) through
the same CLI after executing the direct pairing example:

```sh
uv run python examples/e5_pairing.py /tmp/dornkirk-e5-pairing.db
uv run python -m dornkirk.cli prepare examples/e5_plan.toml \
  --database /tmp/dornkirk-e5-prepared.db
uv run python -m dornkirk.cli run examples/e5_plan.toml examples/e5_scenario.toml \
  --output /tmp/dornkirk-e5-run
```

## CI and contributing

- CI runs the full format, lint, strict type-check, pytest, and build gates on Python 3.13 and 3.14.
- Keep `uv sync --locked --extra tui` valid when dependencies or the optional TUI extra change.
- The default test suite is offline and deterministic; live provider tests are explicit opt-in and never run in CI.
- Keep generated `*.db` tournament files and artifact output directories out of commits.
