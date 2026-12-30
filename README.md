# Dornkirk

Tournament management software with an AI-first interface.

Dornkirk is an independent reimplementation of tournament management workflows. It is
starting with WESPA tournaments: a deterministic tournament engine, a separate pairing
module, and eventually a natural-language TUI backed by an LLM.

The project is at the foundation stage. No tournament functionality is available yet.

## Development

Requirements:

- Python 3.13 or newer
- [uv](https://docs.astral.sh/uv/)

Set up the environment and run the checks:

```sh
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy .
```

To apply formatting and safe lint fixes:

```sh
uv run ruff format .
uv run ruff check --fix .
```

## Architecture

The design boundaries and dependency rules are described in
[docs/architecture.md](docs/architecture.md).

## License

Dornkirk is licensed under the GNU General Public License v3.0 only. See
[LICENSE](LICENSE).
