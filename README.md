# Dornkirk

Tournament management software with an AI-first interface.

Dornkirk is an independent reimplementation of tournament management workflows. It is
starting with WESPA tournaments: a deterministic tournament engine, a separate pairing
module, and eventually a natural-language TUI backed by an LLM.

## Status

The headless E1-E3 engine is implemented for `RulesetRef("wespa", "0.1")`. Through the
public application API and a single SQLite tournament file, a client can:

- create a tournament, configure its ruleset, format, divisions, roster, and default
  bye/forfeit spreads during setup, then start it with locked setup configuration;
- plan manual rounds in multiple independent divisions: draft boards with explicit board
  order and optional first-player orientation, standalone byes/forfeits, and whole-board
  or granular draft edits;
- generate draft pairings for existing draft rounds through the uniform `pair_round`
  operation using manual, seeded-random (explicit seed required), or round-robin
  strategies, with application-facing manual boards using domain `PlayerId` values,
  deterministic odd-field byes using the tournament default bye spread, structured
  failure diagnostics that preserve plan/version/audit state, and immutable pairing
  provenance containing the ruleset, strategy identifier/version, seed, and canonical
  request snapshot built from `wespa 0.1` standings and started-round history only;
- start rounds (freezing the active roster as participants), record actual game scores
  including negative scores and draws, record no-shows as board bye/forfeit pairs with
  default or overridden spreads, and rely on derived `draft`/`in_progress`/`completed`
  round statuses;
- perform event-day workflows: correct completed games and non-game spreads while the
  tournament is in progress, explicitly repair started/completed rounds, record make-up
  games after later rounds exist, convert a recorded game to a bye/forfeit for
  disqualification, withdraw or reinstate players, and protect completed-game pairings
  with `CompletedGameLockedError`;
- compute live per-division standings with separately tracked wins/draws/losses/byes/
  forfeits, exact half-point arithmetic, signed spread, display fallback ordering, and
  standard competition ranking (for example `1, 2, 2, 4`);
- guard tournament completion until every planned round in every division is completed,
  lock mutations while completed, and explicitly reopen a completed tournament for
  corrections and re-completion;
- audit every successful mutation with actor, source, timestamp, operation details, and
  monotonic state version, including pairing strategy/ruleset/seed metadata and a
  SHA-256 digest of the canonical pairing input snapshot, while rejected operations leave
  state, version, and audit history unchanged;
- drive the same application surface through the typed operation/query registry and
  deterministic JSON schemas, with confirmation-policy metadata (`NONE` or `CONFIRM`),
  human-reference resolution helpers that distinguish not-found from ambiguous
  references, and side-effect-free mutation previews/plans from `OperationDispatcher`;
- create, preview, confirm, and execute single-operation proposals through
  `ProposalClient`: routine `NONE` proposals execute without a handler, deliberate
  `CONFIRM` proposals require an explicit handler, and reusable auto-confirming/denying
  handlers let non-LLM clients and a future automated runner share the same contract;
- enforce exact preview execution, stale-proposal rejection without writes or clock
  reads, and at-most-once session idempotency (repeated confirmation returns the original
  result/version with `already_executed=True`), while proposal-executed audit entries
  record bound actor/source and structured `proposal_id` details;
- close, copy, and reopen the SQLite tournament file without losing tournament state,
  pairing provenance, standings inputs, or audit history.

Remaining limitations:

- The WESPA Swiss pairing algorithm is not implemented. `pair_round` provides only the
  baseline manual, seeded-random, and round-robin strategies, and rounds must be created
  explicitly before pairing; Dornkirk never re-pairs automatically after withdrawals,
  corrections, repairs, or other event-day changes.
- Reports, simulation tools, the TUI, and the LLM/assistant interface are not implemented.
  The auto-confirm confirmation handler is the runner-facing mechanism for future
  automated execution, but the E4 simulation runner itself is not implemented.
- Ratings are not calculated, persisted as results, or submitted to WESPA; roster ratings
  are informational only. Prize rankings are not implemented, and standings are derived
  on demand rather than stored.
- `wespa 0.1` is the only registered scoring/standings profile. Other ruleset references
  may be stored on a tournament during setup but cannot produce standings.
- A tournament file is managed by one repository/service writer at a time.

See [tournament_rules.md](tournament_rules.md) for the authoritative `wespa 0.1` rules
profile and [docs/architecture.md](docs/architecture.md) for the module boundaries.

## Development

Requirements:

- Python 3.13 or newer
- [uv](https://docs.astral.sh/uv/)

Set up the environment and run the checks:

```sh
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest
uv build
```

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
```

Generated `*.db` tournament files are ignored and must not be committed.

## Headless usage

Tournament files are SQLite databases with a `.db` extension and schema version 3.
Creation refuses to overwrite an existing file. This example uses `wespa 0.1`, pairs a
draft round through `pair_round` with one manual board, records a result, and reads
standings:

```python
from pathlib import Path

from dornkirk.application import (
    Actor,
    ChangeSource,
    RequestContext,
    TournamentService,
)
from dornkirk.application import MANUAL_STRATEGY, ManualBoard, ManualOptions
from dornkirk.domain import PlayerDetails, RulesetRef
from dornkirk.storage import SqliteTournamentRepository

path = Path("/tmp/dornkirk-example.db")
human = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)

with SqliteTournamentRepository.create_file(path) as repository:
    service = TournamentService(repository)
    tournament = service.create_tournament(
        name="Club Championship",
        ruleset=RulesetRef("wespa", "0.1"),
        planned_rounds=1,
        context=human,
    )
    division_id = service.add_division("Open", context=human).divisions[0].id
    tournament = service.add_player(division_id, PlayerDetails("Alice Example"), context=human)
    alice = tournament.divisions[0].players[0].id
    tournament = service.add_player(division_id, PlayerDetails("Bob Example"), context=human)
    bob = tournament.divisions[0].players[1].id
    service.start_tournament(context=human)
    service.create_round(division_id, context=human)
    service.pair_round(
        division_id,
        1,
        strategy=MANUAL_STRATEGY,
        options=ManualOptions(boards=(ManualBoard((alice, bob), alice),)),
        context=human,
    )
    service.start_round(division_id, 1, context=human)
    service.record_game_result(division_id, 1, 1, 410, 350, context=human)
    standings = service.get_division_standings(division_id)
    print(standings.rows[0].rank, standings.rows[0].player_name, standings.rows[0].points)

with SqliteTournamentRepository.open(path) as repository:
    service = TournamentService(repository)
    print(service.get_tournament().state_version, len(service.audit_history()))
```

`pair_round` accepts the same typed call path for every baseline strategy:

- `MANUAL_STRATEGY` with `ManualOptions(boards=(ManualBoard(players, first_player_id), ...),
  byes=(...))`, using domain `PlayerId` values;
- `SEEDED_RANDOM_STRATEGY` with `SeededRandomOptions()` and an explicit integer `seed`;
- `ROUND_ROBIN_STRATEGY` with `RoundRobinOptions()`.

Each strategy uses the same `StrategyRef` constants and options types exported from
`dornkirk.application`. Requests project the division roster (including withdrawn players
as ineligible), `wespa 0.1` standings, and neutral opponent/bye/forfeit/orientation
history from started rounds only; draft rounds, including the target round, are excluded.
Accepted draws persist the validated plan and `PairingProvenance` (ruleset, strategy
identifier/version, optional seed, canonical input snapshot) in one version increment and
audit entry (`round.pair`). Generated byes become standalone byes using the tournament's
`default_bye_spread`, and ineligible or unpaired players are not added. Manual draft edits
clear provenance; lifecycle and result/event-day operations preserve it.

Pairing failures, invalid options or seeds, unsupported strategies, and invalid strategy
results raise `PairingError` with structured `diagnostics` (stable `DiagnosticCode`, message,
and context) for later explanation. Failed attempts write no plan, save, version increment,
audit entry, or provenance. WESPA Swiss pairing remains unimplemented.

### Registry, previews, and proposals

The application package registers every current public operation and query (40 entries:
35 mutations and 5 queries) with frozen typed input contracts, deterministic
JSON-compatible schemas, preconditions/error shapes, and a central confirmation policy.
Queries and routine mutations use `ConfirmationPolicy.NONE`; deliberate operations
(`remove_player`, `start_tournament`, `start_round`, `withdraw_player`, `repair_round`,
`convert_game_to_bye_forfeit`, `complete_tournament`, `reopen_tournament`) require
`ConfirmationPolicy.CONFIRM`. Reference helpers `resolve_division`/`resolve_player`
return canonical IDs and raise distinct `ReferenceNotFoundError` and
`AmbiguousReferenceError` values with structured context.

`OperationDispatcher.preview(operation, input)` plans a registered mutation purely and
returns an immutable `MutationPlan` (target snapshot, base state/version, structured
change details, policy) without writing, auditing, incrementing versions, or reading the
clock. `OperationDispatcher.apply(plan, context)` commits that exact plan only if the
repository still matches its base state, reusing previewed IDs; `query(...)` dispatches
read-only queries with no persistent side effects.

`ProposalClient` builds a session-scoped proposal lifecycle on top of that dispatcher:

```python
from pathlib import Path
from dornkirk.application import (
    Actor,
    AddDivisionInput,
    AddPlayerInput,
    AutoConfirmHandler,
    ChangeSource,
    CreateTournamentInput,
    DenyConfirmationHandler,
    ProposalClient,
    RequestContext,
    StartTournamentInput,
    TournamentService,
)
from dornkirk.domain import PlayerDetails, RulesetRef
from dornkirk.storage import SqliteTournamentRepository

human = RequestContext(Actor("director", "Tournament Director"), ChangeSource.HUMAN)
with SqliteTournamentRepository.create_file(Path("/tmp/dornkirk-proposals.db")) as repo:
    client = ProposalClient(TournamentService(repo))
    created = client.create_proposal(
        "create_tournament",
        CreateTournamentInput(
            name="Club Championship",
            ruleset=RulesetRef("wespa", "0.1"),
            planned_rounds=1,
        ),
        context=human,
    )
    preview = client.preview(created.proposal_id)  # no writes or clock reads
    routine = client.execute(created.proposal_id)  # policy NONE: no handler needed
    division = client.execute(
        client.create_proposal("add_division", AddDivisionInput("Open"), context=human).proposal_id
    )
    client.execute(
        client.create_proposal(
            "add_player",
            AddPlayerInput(
                division_id=division.tournament.divisions[0].id,
                details=PlayerDetails("Alice Example"),
            ),
            context=human,
        ).proposal_id
    )
    deliberate = client.create_proposal("start_tournament", StartTournamentInput(), context=human)
    # Denial raises ConfirmationDeniedError and writes nothing:
    # client.execute(deliberate.proposal_id, handler=DenyConfirmationHandler())
    result = client.execute(deliberate.proposal_id, handler=AutoConfirmHandler())
    repeat = client.confirm(deliberate.proposal_id, handler=AutoConfirmHandler())
    assert repeat.already_executed and repeat.state_version == result.state_version
```

`create_proposal(operation, arguments, *, context)` binds a stable proposal identity
(injectable `proposal_id_factory`, UUID4 strings by default), actor/source context,
typed arguments, registry policy, base state, and the E6.2 plan/preview. Inspect the
structured `ProposalPreview` with `preview(proposal_id)`. `execute(proposal_id, *,
handler=None)` and its `confirm` synonym enforce the registry policy centrally:

- `NONE` proposals execute without invoking a handler, even if one is supplied.
- `CONFIRM` proposals require an approving `ConfirmationHandler`; a missing handler
  raises `ConfirmationRequiredError` and denial raises `ConfirmationDeniedError`, both
  leaving state, version, audit history, and clock untouched. A denied proposal remains
  unexecuted and can be approved later if state is still valid.
- `AutoConfirmHandler` (alias `AlwaysConfirmHandler`) approves previews and is the
  runner-facing mechanism for automated clients using `ChangeSource.AUTOMATED`;
  `DenyConfirmationHandler` always denies. Tests and interactive clients can implement
  the protocol directly.

Execution applies the exact stored `MutationPlan` (never re-planning or reallocating IDs)
after verifying the repository still matches the proposal's base snapshot/version; any
intervening change raises `StaleProposalError` with base/current context and no writes or
clock reads. An initial `create_tournament` proposal becomes stale if the repository is
no longer empty. Executed proposals are recorded in memory for the session: repeating
`execute`/`confirm` returns a `ProposalExecutionResult` with `already_executed=True` and
the original tournament/version/audit entry, without another mutation, audit entry, or
clock read, and checks idempotency before invoking any handler. Proposals are
session-scoped and require no schema migration; after a restart old proposal IDs are
unknown to the new client, while replaying an old plan against advanced state is still
rejected as stale. Proposal-executed mutations append structured `proposal_id` details
to the existing audit details JSON and record the proposal's bound actor/source; direct
`TournamentService` calls remain unchanged and carry no proposal id. Failed operations
stay distinct: `UnknownOperationError`, `InvalidOperationInputError`,
`AmbiguousReferenceError`/`ReferenceNotFoundError`, `UnknownProposalError`,
`StaleProposalError`, `ConfirmationRequiredError`/`ConfirmationDeniedError`, domain
errors, and `PairingError` diagnostics are not flattened into generic strings.

No schema migration is needed for E6 proposals: the SQLite schema remains version 3 and
proposal identity lives in the existing audit details column.

Runnable examples:

- [examples/headless_setup.py](examples/headless_setup.py) creates and starts a small
  tournament.
- [examples/headless_tournament.py](examples/headless_tournament.py) plays a complete
  two-round tournament with `wespa 0.1`, prints standings, and persists the audit history.
- [examples/pairing.py](examples/pairing.py) pairs three rounds with manual, seeded-random,
  and round-robin strategies, prints boards/byes, and persists provenance and audit history.

```sh
uv run python examples/headless_setup.py /tmp/dornkirk-setup.db
uv run python examples/headless_tournament.py /tmp/dornkirk-tournament.db
uv run python examples/pairing.py /tmp/dornkirk-pairing.db
```

### Tournament files and schema

Each file stores one tournament, its divisions, roster, rounds, participants, boards,
outcomes, audit entries, and migration history. Schema version 2 adds default bye/forfeit
spreads (defaults `100` and `-100`), player `active`/`withdrawn` status, and the rounds,
participants, boards, outcomes, and standalone-outcome tables with foreign-key, check, and
trigger invariants. Schema version 3 adds optional immutable pairing provenance on rounds
(ruleset identifier/version, strategy identifier/version, nullable integer seed, and exact
canonical input snapshot) guarded by an all-or-none check constraint. `pair_round` writes
provenance together with the draft plan; replacing the draft with another `pair_round`
replaces it, direct manual draft edits clear it, and lifecycle/result/event-day operations
preserve it. Opening a schema version 1 or 2 file upgrades it transactionally to version 3
without losing state or audit history; existing rounds have no pairing provenance. Opening
a file from a newer unsupported schema
is refused. The database uses rollback (`DELETE`) journal mode and foreign keys, so a
cleanly closed tournament is one portable file that can be copied and reopened; failed
writes roll back both state and audit entry, and saves against a stale state version are
refused.

The examples and the end-to-end E1 setup, E2 tournament, E3 pairing, and E6
proposal/confirmation workflows are exercised by the test suite, including persisted
acceptance scenarios using real SQLite files.

## Architecture

The design boundaries and dependency rules are described in
[docs/architecture.md](docs/architecture.md).

## License

Dornkirk is licensed under the GNU General Public License v3.0 only. See
[LICENSE](LICENSE).
