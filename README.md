# Dornkirk

Tournament management software with an AI-first interface.

Dornkirk is an independent reimplementation of tournament management workflows. It is
starting with WESPA tournaments: a deterministic tournament engine, a separate pairing
module, and eventually a natural-language TUI backed by an LLM.

## Status

The headless foundation is in place. A client can:

- create a tournament file and configure its ruleset, format, divisions, and roster
- audit every successful change with actor, source, timestamp, and state version
- start and complete a tournament while enforcing setup-only changes
- close, copy, and reopen the SQLite tournament file without losing state or history

Automatic pairings, rounds and results, reports, the TUI, and the LLM interface are not
implemented yet. See [docs/architecture.md](docs/architecture.md) for the module
boundaries.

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

## Headless usage

Tournament files are SQLite databases with a `.db` extension. Creation refuses to
overwrite an existing file.

```python
from pathlib import Path

from dornkirk.application import (
    Actor,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.domain import PlayerDetails, RulesetRef
from dornkirk.storage import SqliteTournamentRepository

path = Path("/tmp/dornkirk-example.db")
human = RequestContext(
    Actor("director", "Tournament Director"), ChangeSource.HUMAN
)

with SqliteTournamentRepository.create_file(path) as repository:
    service = TournamentService(repository)
    tournament = service.create_tournament(
        name="Club Championship",
        ruleset=RulesetRef("wespa", "2026.1"),
        planned_rounds=6,
        context=human,
    )
    tournament = service.add_division("Open", context=human)
    division_id = tournament.divisions[0].id
    service.add_player(
        division_id, PlayerDetails("Alice Example"), context=human
    )
    service.add_player(
        division_id, PlayerDetails("Bob Example"), context=human
    )
    started = service.start_tournament(context=human)
    print(started.status, len(service.audit_history()))

with SqliteTournamentRepository.open(path) as repository:
    service = TournamentService(repository)
    print(service.get_tournament().state_version)
```

A complete runnable version is in
[examples/headless_setup.py](examples/headless_setup.py):

```sh
uv run python examples/headless_setup.py /tmp/dornkirk-example.db
```

The example and the end-to-end E1 workflow are exercised by the test suite.

## Architecture

The design boundaries and dependency rules are described in
[docs/architecture.md](docs/architecture.md).

## License

Dornkirk is licensed under the GNU General Public License v3.0 only. See
[LICENSE](LICENSE).
