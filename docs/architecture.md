# Architecture

This document records the boundaries of Dornkirk and the parts implemented so far. The
repository is built in vertical epics; packages for future areas appear when they have real
behavior.

## Principles

- **The engine is authoritative.** The LLM will interpret requests and explain results.
  It does not calculate scores, standings, ratings, or pairings, and it does not write
  tournament data directly.
- **The engine does not require an LLM.** Domain, application, storage, rules, and future
  simulation tests run without a model provider.
- **A tournament is a local record.** Each tournament is stored in one SQLite database
  file (schema version 3) that can be copied, archived, and inspected independently.
- **Changes are explicit and attributable.** Every successful mutation records who or
  what requested it, which operation ran, and what changed.
- **Rules and draws are reproducible.** The `wespa 0.1` profile is pure and versioned.
  Accepted pairing draws retain their canonical input snapshot, ruleset identity, strategy
  identifier/version, and optional seed as round provenance.

## Package layout

| Area | Status | Responsibility |
|---|---|---|
| `domain` | Implemented | Immutable tournament, division, player, round, board, and outcome models; typed identifiers, errors, roster and lifecycle rules, derived round status, event-day rules, repairs, conversions, withdrawals/re-entry, and completion/reopen. No I/O. |
| `application` | Implemented | Per-tournament setup, round, pairing, result, correction, and event-day operations and queries; attribution and audit records; clock/ID protocols; repository contract with an in-memory implementation; operation/query registry, deterministic schemas, confirmation policy metadata, and human-reference resolution helpers. Uses `rules` to answer standings queries and `pairing` to project, validate, and persist draft pairings. |
| `rules` | Implemented | Pure, versioned scoring profiles and derived division standings. Imports only `domain`; no I/O. Currently registers `wespa 0.1`. |
| `storage` | Implemented | One-file SQLite repository at schema version 3, transactional migrations, audit persistence, constraint enforcement, and optimistic version checks. |
| `pairing` | Implemented | Self-contained pure pairing contracts, shared validation, canonical request serialization, and baseline manual, seeded-random, and round-robin strategies. Imports only the standard library and its own package. |
| `reports` | Planned | Deterministic pairing sheets, standings, and printable or machine-readable artifacts. |
| `simulation` | Planned | Deterministic tournament lab/event simulation built on application operations without a model provider. |
| `assistant` | Planned | LLM provider integration that turns natural language into application queries or proposed operations. |
| `tui` | Planned | The first interactive Textual front end. |

The `pairing` package is self-contained. It uses its own frozen request/result types and
diagnostics and has no dependency on the domain model, rules, storage, application layer,
LLM, or user interface. The application layer translates current tournament state into a
frozen `PairingRequest`, invokes the single `pair` dispatch entry point, independently
validates the accepted `PairingResult` with the shared validator, and translates it back
into domain boards and standalone byes. Baseline manual, seeded-random, and round-robin
strategies are implemented; the WESPA Swiss pairing algorithm is not, and no operation
re-pairs players automatically after withdrawals, corrections, or other event-day changes.

## Dependency direction

```text
tui / assistant (planned)
          |
          v
     application ---> rules ---> domain
       |  |                        ^
       |  +-----------> pairing    |
       |             (self-contained)
       |
       +-----------> storage ------+
```

- `domain` imports no other Dornkirk package.
- `rules` imports only `domain` to derive standings from immutable tournament snapshots
  through registered ruleset profiles.
- `pairing` imports only the standard library and its own package; it has no dependency on
  `domain`, `rules`, `application`, `storage`, storage files, or any front end.
- `application` imports `domain`, `rules` (it calls `calculate_standings` for standings
  queries and pairing request projection), and `pairing` (request/result contracts,
  serialization, dispatch, and validation), and defines the repository protocol it needs.
- `storage` imports `application` and `domain` types to implement that protocol. Domain,
  rules, pairing, and application code never import storage.
- Future front ends and adapters reach tournament state through application operations
  and queries rather than through SQLite.

## Operations, audit, and versions

State changes go through named methods on `TournamentService`. Read-only queries return
the current immutable domain snapshot, ordered audit history, individual rounds, division
rounds, or derived standings; queries never increment versions or write audit entries.

The service covers setup (`create_tournament`, `reconfigure_tournament`, division/player
operations), lifecycle (`start_tournament`, `complete_tournament`, `reopen_tournament`),
round planning and execution (`create_round`, draft board/standalone edits, `pair_round`,
`start_round`),
result entry and corrections (`record_game_result`, `record_no_show`,
`correct_game_result`, `correct_bye_forfeit_spread`,
`correct_standalone_outcome_spread`), event-day operations (`repair_round`,
`record_make_up_game`, `convert_game_to_bye_forfeit`, `withdraw_player`,
`reinstate_player`), and queries (`get_tournament`, `audit_history`, `get_round`,
`get_division_rounds`, `get_division_standings`).

Every mutation receives a `RequestContext` identifying an actor and whether the source is
a human, automated runner, or assistant. A successful mutation:

1. applies one pure domain transition, producing the next immutable tournament snapshot
   with state version incremented by one;
2. creates one `AuditEntry` for that resulting state version, with a UTC timestamp, an
   operation name, and structured details (for example division/round/board identifiers,
   before/after statuses, participant snapshots, board/outcome tokens, withdrawal changes,
   and spread values);
3. asks the repository to save the new state against the version it was loaded from.

The repository commits the tournament state and matching audit entry atomically, or commits
neither. Failed domain operations, including lifecycle, round-state, player-status, and
completed-game-lock failures, produce no audit entry and no version change. Saving against
an outdated version raises `StaleStateError` and writes nothing.

The service uses one repository per opened tournament. It generates opaque UUIDs for new
tournaments, divisions, and players; display numbers remain separate, division-local
labels. When a caller omits a display number on add or move, the service chooses the lowest
free positive number in the target division. Rounds and boards use division-local round
numbers and round-local board numbers, with standalone outcomes keyed by round and player.

### Pairing projection, validation, and provenance

`pair_round(division_id, round_number, strategy, options, *, context, seed=None)` is the
uniform public operation for existing draft rounds in an in-progress tournament. It
refuses setup/completed tournaments, missing divisions or rounds, and started/completed
rounds with existing typed errors, and it never creates a round. Manual, seeded-random, and
round-robin pairings use the same call site. Application-facing `ManualOptions` and
`ManualBoard` use domain `PlayerId` values and are translated to the pairing package's
opaque string IDs at the boundary; `SeededRandomOptions`, `RoundRobinOptions`, `StrategyRef`,
and the `MANUAL_STRATEGY` / `SEEDED_RANDOM_STRATEGY` / `ROUND_ROBIN_STRATEGY` constants are
exported from `dornkirk.application`.

The request projection uses the current immutable tournament snapshot and ruleset identity
and includes:

- division identity and target round number;
- every division player with display number and `eligible=True` only when active
  (`withdrawn` players remain present with `eligible=False`);
- standings from the tournament's registered rules profile (`wespa 0.1` today):
  rank, half-point units, spread, games, wins/draws/losses, and bye/forfeit counts;
- neutral history from started/completed rounds only: prior board opponents and explicit
  first/second-player orientation counts. All draft rounds, including the target round and
  any existing draft plan being replaced, are excluded from standings and history.

The operation invokes the pairing package's `pair` dispatch, then independently validates
the returned result with `validate_pairing` to defend against an invalid strategy result.
An invalid request, unsupported strategy or version, option mismatch, missing/invalid seed,
manual draw failure, or invalid result raises `PairingError` carrying structured
`Diagnostic` records (stable `DiagnosticCode`, message, and context mapping). Nothing is
persisted on failure: the draft plan, state version, provenance, and audit history remain
unchanged.

An accepted draw is translated back to domain `Board` entries in board order with explicit
first-player orientation and to standalone `StandaloneOutcome(kind=bye)` entries using the
tournament's configured `default_bye_spread`; the pairing module does not choose spreads.
Ineligible/unpaired players are not added to the round. The plan and `PairingProvenance`
(ruleset identity, strategy identifier/version, seed when supplied, and the exact canonical
request text from `serialize_request`) are attached atomically by the domain
`set_paired_draft_round` transition, producing one state-version increment and one
`round.pair` audit entry. Audit details include strategy/ruleset identifiers and versions,
the seed value or `None` when absent, and a deterministic SHA-256 digest of the canonical
request snapshot; the snapshot itself lives only on `Round.pairing_provenance`.

A successful `pair_round` replaces any existing draft plan and provenance. Direct manual
draft edits (whole-round replacement or granular board/standalone edits) clear provenance;
starting rounds, recording results/corrections/repairs, withdrawals/reinstatement, and
tournament lifecycle operations preserve it. The process is deterministic and reproducible
for a given snapshot, strategy, options, and seed.

E6.1 adds the typed operation/query registry, deterministic input/result schemas,
confirmation-policy metadata, and reference-resolution helpers on top of these operations.
E6.2 and E6.3 will add previewing and stored proposals for LLM tools and other clients.

## Tournament and round lifecycle

Tournament statuses are:

```text
setup ──► in_progress ──► completed
               ▲              |
               +──── reopen ──+
```

Configuration and roster changes are allowed only during `setup`. Starting requires a
non-empty ruleset reference, a positive planned round count, at least one division, and at
least one player in every division. Setup configuration (including default bye/forfeit
spreads) is locked once the tournament starts and stays locked while completed.

Rounds are division-local, numbered consecutively from 1 up to `planned_rounds`. Their
statuses are derived from stored data rather than persisted:

```text
create_round
     |
     v
   draft (participants = None; editable plan; excluded from standings)
     |
     | start_round (active roster must be covered exactly; snapshot participants)
     v
 started round (participants not None)
     |
     +-- some participant unresolved --> in_progress
     |
     +-- every participant resolved ---> completed
```

A started round with only standalone outcomes or with zero participants is completed
immediately. Completion is implicit when the last unresolved participant receives an
outcome; there is no separate complete-round operation. Starting a later round does not
wait for earlier rounds, so an earlier round may remain in progress while later rounds are
started or completed.

The event-day model is built on immutable snapshots and explicit operations:

- **Draft editing** replaces whole plans or edits boards, orientation, and standalone
  outcomes; board outcomes are forbidden in drafts. Drafts may also be generated through
  explicit `pair_round` calls with recorded provenance; manual draft edits clear that
  provenance. No operation automatically re-pairs players after withdrawals, corrections,
  or other event-day changes.
- **Pairing immutability** starts when a round is started. Draft editing is refused, and
  only result entry, corrections, explicit repair, make-up replacement, disqualification
  conversion, and withdrawal/reinstatement can change round data.
- **Corrections** change actual game scores or non-game spreads in started/completed
  rounds while the tournament is in progress, preserving board identity and orientation.
- **Explicit repair** replaces a started/completed round's non-game arrangement, can expand
  the participant snapshot with active players, and can leave participants unpaired.
  Recorded actual games are locked: removing or changing a completed game's board
  identity, players, orientation, or outcome raises `CompletedGameLockedError`; repair
  cannot introduce a new game result.
- **Make-up replacement** replaces a board-level bye/forfeit pair with an actual game
  between the same players, preserving board number and orientation, even after later
  rounds exist. All other rounds and pairings stay unchanged and standings recalculate.
  Pairings removed by withdrawal are restored with explicit repair before ordinary game
  entry rather than by make-up replacement.
- **Disqualification conversion** converts a recorded actual game into a bye/forfeit pair
  on the same board, players, and orientation, using tournament defaults or overrides.
- **Withdrawal** removes the player's unresolved draft or in-progress entries, optionally
  awards the opponent a standalone bye using the tournament default (or leaves the
  opponent unpaired), never touches completed rounds or recorded board outcomes, and never
  awards the withdrawing player a new bye/forfeit. **Re-entry** is status-only; bringing a
  reinstated player into an older round requires explicit repair with an active entry.
- No operation automatically re-pairs players or edits unrelated rounds.

### Completion guard and reopen

`complete_tournament` requires `in_progress` status and every division to contain all
planned rounds `1..planned_rounds`, each in derived `completed` status. Otherwise it raises
`TournamentNotCompletableError` listing every missing or non-completed round and changes
nothing. While completed, round/result/event-day operations raise
`TournamentNotInProgressError`, setup changes remain refused, and completing again raises
`InvalidTransitionError`.

`reopen_tournament` is allowed only from `completed`, moves the status to `in_progress`,
increments the version, records `tournament.reopen`, and preserves all rounds, participants,
outcomes, and roster statuses. Corrections and event-day workflows are allowed again, and
completion must pass the full guard again.

### Standings derivation

Standings are derived on demand by the tournament's registered rules profile and are never
stored in the tournament snapshot or SQLite. Per division, the rules layer tallies every
roster player, including withdrawn players and players with no outcomes. Draft rounds are
skipped. In started or completed rounds, resolved outcomes count immediately while
unresolved boards contribute nothing, so live partial rounds are reflected in standings.

The `wespa 0.1` profile tracks wins, draws, losses, byes, forfeits, actual games played
(`wins + draws + losses`, excluding non-game outcomes), exact half-point units rendered as
`Decimal`, and signed cumulative spread. Rows sort by points descending, spread descending,
display number ascending, then stable player ID as display fallback. Players equal on both
points and spread share a standard competition rank (for example `1, 2, 2, 4`); display
number and player ID only order tied rows. Ratings and prize rankings are not derived.

## SQLite persistence (schema version 3)

Each SQLite file holds one tournament, its divisions, roster, rounds, participants, boards,
outcomes, audit entries, and migration history. The repository applies schema migrations
transactionally when a file is created or opened.

Schema version 3 contains:

- `tournament`: one singleton row with name, ruleset identifier/version, planned rounds,
  status, state version, and `default_bye_spread` / `default_forfeit_spread` (SQL defaults
  `100` and `-100`);
- `divisions`: display order and case-insensitive unique name per tournament;
- `players`: division membership, per-division unique display number, WESPA ID partial
  unique index, details, and `status` (`active`/`withdrawn`, default `active`);
- `rounds`: `(division_id, round_number)` key, a `started` flag distinguishing draft
  from started rounds even when a started round has zero participants, and optional
  pairing provenance (`ruleset_identifier`, `ruleset_version`, `strategy_identifier`,
  `strategy_version`, nullable integer `seed`, and `input_snapshot`) constrained so all
  provenance fields are present and non-empty together, or all are null; `pair_round`
  persists this provenance with the draft plan, manual draft edits clear it, and
  lifecycle/result/event-day operations preserve it;
- `round_participants`: frozen participant snapshot keyed by `(division_id, round_number,
  player_id)` with foreign keys to the round and to the player in that same division;
- `boards`: `(division_id, round_number, board_number)` key with `player_1_id`,
  `player_2_id`, optional `first_player_id`, and checks that the players differ and the
  first player is on the board;
- `board_outcomes`: one row per resolved board with either `game` scores or a
  `bye_forfeit` pair (`bye_player_id`, `bye_spread`, `forfeit_spread`), enforced by check
  constraints and foreign keys;
- `standalone_outcomes`: one row per player/round with kind (`bye`/`forfeit`) and signed
  spread;
- `audit_entries` and `schema_migrations`.

Foreign keys, uniqueness constraints, and triggers protect invariants: participants and
outcomes require a started round, a started round with participants cannot revert to draft,
and board bye/forfeit outcomes require the bye player to be on that board.

Migration version 2 is additive from version 1: it adds default spreads, player status,
and the round/board/outcome tables. Migration version 3 is additive from version 2: it
adds the pairing-provenance columns to `rounds`; existing rounds migrate with no
provenance. Existing version 1 and 2 files upgrade on open while keeping their tournament
state, divisions, players, rounds, outcomes, and audit history; old rows receive default
spreads `100`/`-100`, `active` status, and no provenance. Each migration runs in its own
transaction, so a failed migration rolls back both its DDL and its migration-history
entry. Opening a file made by a newer schema is refused, and non-contiguous migration
history is rejected.

Writes use explicit transactions that commit tournament rows and the matching audit entry
atomically or roll everything back. `validate_save` checks the expected state version, the
single-version increment, tournament identity, and that the audit entry version matches
the saved state before writing; stale saves raise `StaleStateError` without changing the
file. Updates synchronize child rows using natural keys (`INSERT ...
ON CONFLICT ... DO UPDATE` and selective deletes for missing children) instead of deleting
and reinserting whole rosters or rounds, preserving existing SQLite row identity for
unrelated rows and avoiding needless cascades.

Connections enable foreign keys, set a busy timeout, and use rollback (`DELETE`) journal
mode rather than WAL. With the single-writer model, a cleanly closed tournament is one
portable file that can be copied and reopened with identical state, standings, and audit
history. A future multi-user service will be the single writer for a tournament file.

## Testing strategy

- Domain tests run directly against immutable snapshots with no database, clock, or model
  provider, covering values, round model, standard round operations, results/repairs, and
  withdrawals/re-entry.
- Rules tests verify WESPA scoring, draws, negative scores, signed bye/forfeit spreads,
  actual-game exclusion for byes/forfeits, draft/unresolved behavior, tie ranking, display
  fallback, division independence, and unknown-ruleset errors.
- Application tests use the in-memory repository and fake clock/ID generation to verify
  operations, audit records, versioning, failures, stale writes, round planning/results,
  corrections, repairs, make-ups, conversions, withdrawals/re-entry, completion guards, and
  reopen. Pairing integration tests verify request projection (standings/history/draft
  exclusion/withdrawn eligibility), all baseline strategies through `pair_round`, manual
  and strategy failure diagnostics, invalid result rejection, no-mutation failure atomicity,
  replacement/default bye spread/provenance clearing and preservation, and typed lifecycle
  refusals.
- Pairing tests exercise the self-contained contract, canonical serialization, validator,
  import boundary, and manual/seeded-random/round-robin strategies without a database or
  application object.
- Storage tests use real temporary SQLite files and cover migration rollback, schema
  refusal, version 1 and 2 to 3 migrations, persistence round trips for all round/outcome
  and pairing-provenance data, file copying, constraint and trigger enforcement,
  transaction rollback, stale saves, and row-identity preservation.
- The E1 acceptance test drives the public API against a real SQLite file, exercises the
  complete setup workflow including refused changes, copies the closed database, reopens
  it, and compares tournament state and audit history. It also executes the setup example.
- The E2 acceptance test drives the public API against a real SQLite file through one
  coherent multi-division tournament scenario: manual boards/order/orientation, standalone
  outcomes and no-shows, negative scores/draws and default/overridden spreads, derived
  round completion and in-progress corrections, later-round pairing before a make-up with
  unchanged later pairings, withdrawal/re-entry/repair, completed-game locks,
  disqualification conversion, completion guard/completed lock/reopen/re-completion, and
  copy/reopen equality of tournament state, audit history, and standings rows. It also
  executes the runnable tournament example and verifies its output and persisted state.
- The E3 acceptance test drives only public production imports against a real SQLite file:
  it pairs manual, seeded-random, and round-robin rounds including odd-field byes, records
  results to change standings, checks provenance and audit metadata, demonstrates failed
  pairing atomicity and replacement/manual-edit provenance behavior, completes and copies
  the closed database, and verifies identical reopened state, audit history, standings, and
  provenance. It also executes the runnable pairing example and verifies output, persisted
  state, usage exit code, and existing-file refusal.
- Future WESPA Swiss pairing (E5), reports/simulation (E4), UI/LLM work (E6-E8), and
  interchange (E9) will be tested with deterministic scenarios and invariant checks.
  Automated tournaments and simulations will drive the same application operations as
  interactive clients. Assistant behavior will have a separate evaluation corpus for
  interpretation, clarification, and proposed operations.
