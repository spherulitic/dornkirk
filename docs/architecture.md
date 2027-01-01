# Architecture

This document records the boundaries of Dornkirk and the parts implemented so far. The
repository is built in vertical epics; packages for future areas appear when they have real
behavior.

## Principles

- **The engine is authoritative.** The LLM will interpret requests and explain results.
  It does not calculate scores, standings, ratings, or pairings, and it does not write
  tournament data directly.
- **The engine does not require an LLM or a terminal UI.** Domain, application, storage,
  rules, pairing, tournament-plan, CLI, simulation, and assistant code/tests run without a
  model provider or terminal UI; Textual is an optional `dornkirk[tui]` extra imported
  only by the TUI panes/entry point.
- **A tournament is a local record.** Each tournament is stored in one SQLite database
  file (schema version 6) that can be copied, archived, and inspected independently.
- **Changes are explicit and attributable.** Every successful mutation records who or
  what requested it, which operation ran, and what changed.
- **Rules and draws are reproducible.** The `wespa 0.1` profile is pure and versioned.
  Accepted pairing draws retain their canonical input snapshot (including the explicit
  `as_of_round` snapshot), ruleset identity, strategy identifier/version, optional seed as
  round provenance, and the canonical decision trace in audit details.

## Package layout

| Area | Status | Responsibility |
|---|---|---|
| `domain` | Implemented | Immutable tournament, division, player, round, board, and outcome models; typed identifiers, errors, roster and lifecycle rules, derived round status, event-day rules, repairs, conversions, withdrawals/re-entry, completion/reopen, and optional prepared-plan provenance and pairing-schedule value objects. No I/O. |
| `tournament_plan` | Implemented | Self-contained pure versioned tournament-plan model, TOML/JSON parse and canonical serialization, grouping resolution, schedule resolution (including ranking/Swiss/Quartile strategy options, explicit per-round `as_of_round`, and Quartile block windows), deterministic TOML emission, and plan digests. Imports only the standard library and its own package. |
| `application` | Implemented | Per-tournament setup, plan preparation, effective-plan derivation/export, round, pairing, result, correction, and event-day operations and queries; attribution and audit records; clock/ID protocols; repository contract with an in-memory implementation; operation/query registry, deterministic schemas, confirmation policy metadata, human-reference resolution helpers, pure mutation planning/preview, registry-backed dispatch, and the session-scoped proposal/confirmation client. `application/registration.py` coordinates injectable read-only WESPA lookups with atomic verified setup addition and unverified fallback. Uses `rules` to answer standings queries, `pairing` to project as-of snapshots, validate, persist, and trace draft pairings, and `tournament_plan` to resolve and serialize plans; enforces Quartile three-round block continuity from persisted provenance and the start gate requiring all players verified or confirmed new. |
| `rules` | Implemented | Pure, versioned scoring profiles and derived division standings. Imports only `domain`; no I/O. Currently registers `wespa 0.1`. |
| `storage` | Implemented | One-file SQLite repository at schema version 6, transactional migrations, prepared-plan/schedule persistence (with optional schedule as-of metadata wrapped inside existing `options_json`), audit persistence, constraint enforcement, and optimistic version checks. |
| `pairing` | Implemented | Self-contained pure pairing contracts, shared validation, canonical request/trace serialization, reusable ranking/orientation/bye helpers, manual/seeded-random/round-robin baseline strategies, ranked King-of-the-Hill/Queen-of-the-Hill strategies, regular WESPA Swiss (score groups, hard repeat cap, promotion/float/fallback), and fixed-group three-round Quartile (8-15 shapes, canonical schedules/byes, block selection), all with structured trace events. Imports only the standard library and its own package; no storage, domain/rules/application, UI, or LLM dependency. |
| `simulation` | Implemented | Deterministic test-only simulation lab: versioned scenarios, seed derivation, dummy/scripted results, runner over E6 proposals, E5 plan strategies/options/as-of/Quartile block seed handling, invariant checks including persisted schedule/as-of provenance, deterministic run JSON/HTML artifacts, and batch mode with reproducible failure summaries. Uses only application operations and the real SQLite adapter through the runner; no model provider. |
| `cli` | Implemented | Headless stdlib argparse entry point (`python -m dornkirk.cli`) for real `prepare`, isolated simulation `run`/`simulate`, seed-list/range `batch`, read-only `reports`, WESPA `wespa-search`/`wespa-verify`/`wespa-confirm-new`, and `export-tou` commands with clear output safety and exit codes. |
| `reporting` | Implemented (E9) | Pure immutable report models and self-contained printable HTML renderers (pairings, standings, scorecards, index). No engine, storage, network, UI, or LLM dependency; application builds snapshots and official standings. `simulation` inspection HTML remains separate. |
| `wespa` | Implemented (E9) | Read-only public WESPA player-directory adapter (search/exact lookup, injectable network, typed errors, snapshot digest), immutable player records, and deterministic round-indexed `.TOU` export/preflight/write helpers. No write API, credentials, or automatic upload; external formats stay out of the domain. |
| `assistant` | Implemented (E7.1-E7.4) | Provider-independent non-streaming provider/message/tool types, scripted/fake provider, registry-derived query/proposal tools plus deterministic reference/display tools and 18 immediate workflows (WESPA-first add/verify, non-destructive start, create/pair round, draft board/round edits, fixed-board assign/clear, new result/no-show, operator-authorized split HTML report output), schema/type-driven JSON input decoding, bounded deterministic tool results with explicit truncation metadata/full handles, and the bounded memory-only `AssistantSession` turn loop with grounded query artifacts, deterministic clarification/candidate handling, same-board conflict withholding, multi-result E7.1 grouping, and structured turn errors. General proposal tools remain pending-only; the setup add/verify workflows call `application.registration` with an injected read-only directory. E7.4 adds a stdlib-only BYOK OpenAI-compatible/DeepSeek HTTP/JSON adapter with bounded retries/typed errors/credential redaction and a deterministic offline plus opt-in live evaluation harness/metrics. Pure core modules avoid storage/UI and provider SDKs; only the explicit adapter module imports HTTP/env stdlib code. |
| `tui` | Implemented shell, conversation, score entry, pending review, artifacts (E8.1-E8.3) | Optional Textual front end (`python -m dornkirk.tui`, `dornkirk[tui]`) with an open/create launcher and keyboard-first shell. A UI-agnostic `TournamentSession` controller owns the public SQLite repository lifecycle, shared human/assistant `ProposalClient`, `TournamentService` queries/operations, fast human-attributed score/correction/no-show flows, conversation gateway/scope/history/artifact-open boundaries, and pending single/group review/confirm/reject; panes render roster, pairings, results, standings, score entry, a full-width conversation pane with blue user messages and hidden-by-default debug overlay for structured engine artifacts/clarifications/pending notifications, faithful pending previews, and external artifact opening through an injectable opener with explicit refresh/help/empty/stale/error/offline states. A provider-independent `tui/assistant.py` gateway adapter binds E7 `AssistantSession` with injectable providers/factories and default CLI BYOK env configuration; no direct SQLite/SQL or provider SDK exists in panes/widgets, Textual stays optional, and artifacts remain separate from TUI/tournament data paths. |

The `pairing` package is self-contained. It uses its own frozen request/result types and
diagnostics and has no dependency on the domain model, rules, storage, application layer,
LLM, or user interface. The application layer translates tournament state plus the
requested snapshot into a frozen `PairingRequest`, invokes the single `pair` dispatch
entry point, independently validates the accepted `PairingResult` with the shared
validator, and translates it back into domain boards and standalone byes. Manual,
seeded-random, and round-robin baseline strategies plus King-of-the-Hill,
Queen-of-the-Hill, regular WESPA Swiss, and fixed-group Quartile pairing are implemented
in the pure pairing package (strategies version 1). The application layer projects
explicit as-of snapshots (round 0 = pre-tournament rating seeding; positive rounds only
through the named started/completed round) and enforces Quartile three-round block
continuity from persisted provenance (fixed block-start snapshot/groups, atomic refusal
of seed/as-of/options/roster/history/provenance mismatches, and unfinished-block
restarts/switches). Pairing trace is persisted in `round.pair` audit details, and no
operation re-pairs players automatically after withdrawals, corrections, or other
event-day changes. Deliberate deviations from `tsh 3.340` (typed control plane instead of
tsh command syntax, deferred round-robin variants, no `swiss_order`/`top_down_swiss`, no
Chew, Fontes via explicit as-of only, no automatic repeat repair/increase, Quartile
minimum 8/no silent regrouping, KOTH/QOTH ignoring repeats, provenance clearing on direct
draft edits, and storage wrapper/no schema bump) are enumerated in
[tournament_rules.md](../tournament_rules.md).

## Dependency direction

```text
assistant (E7.1-E7.4)   tui (E8.1-E8.3)     cli (implemented)
         |                   |                    |
         v                   v                    v
     application ---> rules ---> domain
       |  |                        ^
       |  +-----------> pairing    |
       |             (self-contained)
       |
       +-----------> storage ------+
                            ^
                            |
                       simulation (runner/artifacts)
```

- `domain` imports no other Dornkirk package.
- `rules` imports only `domain` to derive standings from immutable tournament snapshots
  through registered ruleset profiles.
- `pairing` imports only the standard library and its own package; it has no dependency on
  `domain`, `rules`, `application`, `storage`, storage files, or any front end.
- `tournament_plan` imports only the standard library and its own package; it has no
  dependency on domain, rules, application, storage, or any front end.
- `application` imports `domain`, `rules` (it calls `calculate_standings` for standings
  queries and pairing request projection), `pairing` (request/result contracts,
  serialization, dispatch, and validation), and `tournament_plan` (plan resolution and
  canonical serialization/emission), and defines the repository protocol it needs.
- `storage` imports `application` and `domain` types to implement that protocol. Domain,
  rules, pairing, and application code never import storage.
- `simulation` drives `application` through the same proposal/query contract as any other
  client, uses `domain`/`rules`/`pairing`/`tournament_plan` types, and uses the real
  SQLite adapter through the runner when writing run databases. Pure scenario/seed/dummy/
  PRNG modules avoid ambient randomness, clocks, filesystem I/O, network, LLM, and TUI
  dependencies; simulation artifacts never write SQLite directly.
- `cli` is a thin stdlib adapter over `application`, `simulation`, `storage`, and
  `tournament_plan`: `prepare` uses the normal proposal flow with human attribution while
  `run`/`batch` invoke the deterministic simulation artifact APIs.
- `reporting` imports only the standard library and its own view models; it never
  imports domain, application, rules, storage, simulation, network, or UI code.
- `wespa` is an adapter package for external player/format boundaries. Its API module
  imports stdlib networking/JSON only behind an injectable fetcher and never touches
  storage; the `.TOU` module consumes immutable domain snapshots and writes files only in
  its explicit writer. Application imports `wespa` for WESPA-first registration, player
  validation, and CLI reports through injectable clients; domain does not import `wespa`
  (validation state is a domain value object).
- `assistant`'s core is provider-independent and imports only stdlib plus application/
  domain pure types (and `dornkirk.rules` error classes for classification); its pure
  protocol/fake/tool/decoder/bounds modules avoid storage, TUI, network/SDK, filesystem,
  shell, and runtime imports. General proposal paths reach state only through
  `ProposalClient` queries/pending proposal/group creation and never confirm or execute
  general proposals; the explicit immediate workflows call service/registration
  operations directly with an injected read-only directory for setup and an injected
  operator-authorized report writer for HTML output, and are the documented exception. The session loop depends on the provider protocol (not an SDK/network
  adapter) and keeps
  conversation history in memory only. The explicit E7.4 `openai_compatible` adapter
  imports only stdlib `urllib`/`json`/env/time modules (no SDK), handles BYOK credentials
  outside the database/audit, and the `evaluate` harness uses application fixtures plus
  the adapter solely when live mode is requested; neither imports storage/TUI/shell.
- `tui` is an optional Textual front end: `tui/session.py` imports no Textual, `sqlite3`,
  or `dornkirk.assistant` modules and exposes `TournamentSession` as the testable
  controller boundary. Panes/widgets call only that controller, which opens/creates/closes
  the database through the public `SqliteTournamentRepository` lifecycle and reads/mutates
  state through public `TournamentService` operations/queries. The dedicated
  `tui/assistant.py` gateway adapter is the only TUI module importing the E7 assistant
  core (provider protocol/session/fake-able provider and BYOK env loader); it never imports
  SQLite, provider SDKs, Textual, or storage and keeps conversation/history memory-only.
  `tui/session.py` resolves conversation scope and calls the gateway protocol plus the
  injectable artifact-opener boundary; `tui/app.py` contains all Textual widgets/workers
  and imports neither SQLite nor assistant modules. Structured browsing never changes state
  version or audit history. Textual imports are confined to `tui/app.py` (lazily imported by
  `dornkirk.tui.main`); mandatory runtime dependencies stay empty. The SQLite repository
  synchronizes connection access with a re-entrant lock and allows worker-thread reads
  from the TUI conversation worker without changing the single-writer contract.
- Future front ends and adapters (including a hosted/web client) reuse the same application
  operations/queries, proposal confirmation, and provider-independent assistant session
  contracts rather than reaching through the TUI or SQLite directly.

## Operations, audit, and versions

State changes go through named methods on `TournamentService`. Read-only queries return
the current immutable domain snapshot, ordered audit history, individual rounds, division
rounds, or derived standings; queries never increment versions or write audit entries.

The service covers setup (`create_tournament`, `prepare_tournament`,
`reconfigure_tournament`, division/player operations), lifecycle (`start_tournament`,
`complete_tournament`, `reopen_tournament`),
round planning and execution (`create_round`, draft board/standalone edits, `pair_round`,
`start_round`),
result entry and corrections (`record_game_result`, `record_no_show`,
`correct_game_result`, `correct_bye_forfeit_spread`,
`correct_standalone_outcome_spread`), event-day operations (`repair_round`,
`record_make_up_game`, `convert_game_to_bye_forfeit`, `withdraw_player`,
`reinstate_player`), and queries (`get_tournament`, `audit_history`, `get_round`,
`get_division_rounds`, `get_division_standings`, `get_tournament_plan`).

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

### Pairing projection, as-of snapshots, validation, and provenance (E3/E5)

`pair_round(division_id, round_number, strategy, options, *, context, seed=None,
as_of_round=None)` is the uniform public operation for existing draft rounds in an
in-progress tournament. It refuses setup/completed tournaments, missing divisions or
rounds, and started/completed rounds with existing typed errors, and it never creates a
round. Manual, seeded-random, round-robin, King-of-the-Hill, Queen-of-the-Hill, regular
WESPA Swiss, and Quartile pairing all use the same call site. Application-facing
`ManualOptions`/`ManualBoard` use domain `PlayerId` values and are translated to the
pairing package's opaque string IDs at the boundary; the E5 strategy constants and typed
options (`KingOfTheHillOptions`, `QueenOfTheHillOptions`, `SwissOptions`,
`QuartileOptions`) are exported from `dornkirk.application` alongside the baseline ones.

The request projection uses the current immutable tournament snapshot, ruleset identity,
and requested as-of snapshot, and includes:

- division identity and target round number;
- every division player with display number and `eligible=True` only when active
  (`withdrawn` players remain present with `eligible=False`);
- standings/history from the requested `as_of_round`: `0` means no results/history and
  pre-tournament rating seeding (higher rating first, missing ratings last, equal ratings
  sharing one rank resolved by the pairing seed); a positive as-of round must reference an
  existing started/completed earlier round and includes only rounds at or before it.
  Ranking strategies default omitted `as_of_round` to `round_number - 1` (round 1 → round
  0); explicit `as_of_round = 0` on a later round ignores all results. Draft rounds,
  including the target round and any existing draft plan being replaced, are always
  excluded;
- standings from the registered rules profile (`wespa 0.1` today): rank, half-point units,
  spread, games, wins/draws/losses, bye/forfeit counts;
- neutral history from included started/completed rounds: prior board opponents as a
  multiset, explicit first/second-player orientation counts, and `last_round_opponent`
  from the as-of round itself.

KOTH/QOTH pair strictly by resolved ranked position (KOTH adjacent; QOTH blocks of four
`1v3,2v4` with an even tail of two paired together), ignore repeat history completely,
assign the bye first to the lowest-ranked eligible player among those with fewest byes
(shared with all automatic strategies), and use the common orientation priority (fewer
previous firsts, else more previous seconds, else seeded random). Swiss groups by points
in half-point units (draws half, byes win-equivalent), processes groups in tsh default
top/bottom order, promotes/floats/merges/falls back to the whole division before
refusing, and enforces `allowed_repeats=n` as a hard maximum of `n+1` total meetings.
Failures return structured `no_legal_draw` diagnostics with
`suggested_action=increase_allowed_repeats` and never partially draw or auto-repair; a
new explicit `pair_round` with a larger cap can replace/re-pair the draft. Fontes is
regular Swiss projected from an explicit earlier `as_of_round`; regular and Fontes draws
can coexist in one event/plan. Quartile requires at least 8 eligible players, constructs
the documented serpentine groups/schedules/byes for 8-15 (and general `4k+r`) fields, and
uses the application's persisted-provenance continuity check: continuation rounds require
the block-start option and same seed, reuse the block-start snapshot/groups regardless of
intervening results, and refuse atomically on missing/cleared/non-quartile prior
provenance, seed/as-of/block mismatches, roster/player/history drift, active-block strategy
switches/restarts, or out-of-block rounds. After three rounds a fresh block or strategy
switch is allowed.

The operation invokes the pairing package's `pair` dispatch, then independently validates
the returned result with `validate_pairing` to defend against an invalid strategy result.
An invalid request, unsupported strategy or version, option mismatch, missing/invalid seed,
invalid as-of round, Quartile minimum/continuity failure, manual draw failure, or invalid
result raises `PairingError` carrying structured `Diagnostic` records (stable
`DiagnosticCode`, message, and context mapping). Nothing is persisted on failure: the
draft plan, state version, provenance, and audit history remain unchanged.

An accepted draw is translated back to domain `Board` entries in board order with explicit
first-player orientation and to standalone `StandaloneOutcome(kind=bye)` entries using the
tournament's configured `default_bye_spread`; the pairing module does not choose spreads.
Ineligible/unpaired players are not added to the round. The plan and `PairingProvenance`
(ruleset identity, strategy identifier/version, seed when supplied, and the exact canonical
request text from `serialize_request`, including `as_of_round` and options) are attached
atomically by the domain `set_paired_draft_round` transition, producing one state-version
increment and one `round.pair` audit entry. Audit details include strategy/ruleset
identifiers and versions, the seed value or `None` when absent, effective `as_of_round`,
a deterministic SHA-256 digest of the canonical request snapshot, the canonical persisted
`trace` JSON (ranking ties, bye choice, score groups, promotion/float/merge/fallback,
repeat use, Quartile block/groups/schedules, boards, orientation), and Quartile
`block_start_round`/`round_offset`; the snapshot itself lives on
`Round.pairing_provenance`.

A successful `pair_round` replaces any existing draft plan and provenance. Direct manual
draft edits (whole-round replacement or granular board/standalone edits, including manual
bye reassignment) clear provenance; starting rounds, recording results/corrections/repairs,
withdrawals/reinstatement, and tournament lifecycle operations preserve it. The process is
deterministic and reproducible for a given snapshot, strategy, options, and seed.

### Tournament plan preparation, persistence, and effective view (E4.2)

The pure `tournament_plan` package owns the plan model, parsing/canonical JSON/TOML
emission, grouping, schedule resolution, and plan digests. Domain `PreparedPlan` stores
the original provenance atomically with the tournament: format version, canonical plan
JSON, matching SHA-256 digest, immutable player-key to `PlayerId` mapping, and immutable
division-key to `DivisionId` mapping. Live schedule defaults are domain
`DivisionPairingSchedule`/`RoundPairingPolicy` values keyed by division ID and positive
round number with strategy identifier/version, canonical JSON-object options, and
optional explicit `as_of_round`. SQLite schema version 6 carries forward the v4 scheduling layout: policies with
as-of metadata are stored in the existing `pairing_schedule.options_json` column under a
canonical `$dornkirk_schedule_policy` wrapper object, while policies without it keep the
historical plain options-object representation, so existing files and schema-v3-to-v4
migration data stay readable without migration. Plan schedule options may carry optional
fixed `seed` values for seeded-random/KOTH/QOTH/Swiss/Quartile; runtime `pair_round`
always receives a separate `seed` argument, and simulation translates plan seeds into it
(using the block-start round to derive/reuse Quartile continuation seeds when unfixed).
These
entries are defaults for each division/round, not enforcement rules: runtime round-level
or game-level overrides remain possible through explicit operations and audit, and actual
pairing provenance is recorded per round. Both prepared provenance and schedule are
optional fields on the immutable `Tournament` aggregate (empty/`None` for manually created
tournaments), so all existing snapshot/replace operations preserve them; division
removal explicitly drops that division's schedule entry, adding a division leaves it
unscheduled, and removing a player leaves provenance mappings intact.

`prepare_tournament(plan, *, context)` is a registry mutation with policy `NONE`,
preconditions `tournament_absent` and `valid_tournament_plan`, and audit operation
`tournament.prepare`. Its pure planner validates/resolves the plan first (invalid
grouping, manual draws, schedule coverage, or options raise `PlanValidationError` before
any ID allocation), rejects a non-empty repository with `TournamentAlreadyExistsError`,
and allocates tournament/division/player IDs once in resolved display order. It creates a
setup-stage tournament at state version 1 with persisted provenance and resolved schedule,
returning exactly the previewed target on apply; proposal execution adds `proposal_id`
attribution. No state, audit entry, clock read, or ID allocation occurs on failure.

`get_tournament_plan()` is a side-effect-free registered query returning
`TournamentPlanView`: original `prepared_plan` provenance (or `None` for a manually
created tournament), structured current `divisions` and live `schedule`, an optional
E4.1 `effective_plan` when every current division has players, and explicit
`missing_schedule` entries for current division/planned-round cells without defaults
(added divisions, added planned rounds, or manual tournaments). Effective derivation
preserves plan-local keys for existing prepared players/divisions, assigns deterministic
fallback keys (`player-<uuid>`, `division-<uuid>`) to later additions, and reflects
current names, order, roster membership/details, and settings while keeping the original
provenance unchanged. `export_tournament_plan_toml(view)` / `view.export_toml()` refuses
incomplete/empty/invalid plans with typed `TournamentPlanExportError` and otherwise emits
deterministic E4.1 TOML via `emit_plan_toml`; malformed stored schedule options raise
typed `TournamentPlanDerivationError`. The E6 schema generator handles recursive
`PlanOptionValue`/future-strategy options with deterministic `$defs`/`$ref` entries.

### Registry, schemas, policies, and references (E6.1)

`dornkirk.application` registers every current public service operation and query as
stable names (47 entries: 41 mutations and 6 queries), with frozen typed input
contracts, deterministic JSON-compatible input/result schemas generated by standard-library
introspection, preconditions, error shapes, and per-operation audit operation names.
`OperationEntry.kind` separates side-effect-free queries (`OperationKind.QUERY`) from
mutations (`OperationKind.MUTATION`). Confirmation policy is central registry metadata:
`ConfirmationPolicy.NONE` covers queries, routine/reversible mutations, and non-destructive
`start_tournament`, while `ConfirmationPolicy.CONFIRM` is reserved for
`apply_wespa_player_record`, `complete_tournament`, `convert_game_to_bye_forfeit`,
`mark_player_new_unrated`, `remove_player`, `reopen_tournament`, `repair_round`,
`start_round`, and `withdraw_player`. Policies can be adjusted centrally in the registry without changing
clients.

Reference-resolution helpers take an immutable tournament snapshot and resolve
human-facing division/player references to canonical IDs without side effects:
`resolve_division` matches division names case-insensitively and `resolve_player`
supports exact name and/or division-local display number with optional division scope.
Found results return the domain object; missing references raise
`ReferenceNotFoundError`, ambiguous matches raise `AmbiguousReferenceError` with ordered
structured candidate records, and malformed selectors raise
`InvalidOperationInputError`. `division_candidates` and `player_candidates` provide
structured candidate lists for interactive disambiguation. Proposals always use
canonical IDs.

### Mutation planning and side-effect-free previews (E6.2)

Every registered mutation has one pure planner in `application.planning` shared by direct
`TournamentService` calls and registry-backed previews. A planner takes the immutable base
snapshot (or `None` for an empty repository), the typed registry input, and the ID
generator, and returns a frozen `MutationPlan` containing operation/audit name,
confirmation policy, base state version/tournament identity, target snapshot, and
structured audit change details. Planning never touches the repository, audit history,
or clock; newly allocated IDs live in the target snapshot and are reused exactly when the
plan commits.

`OperationDispatcher` is the public registry-backed surface: `preview(operation, input)`
validates the typed input contract and returns a `MutationPlan`; `apply(plan, context)`
commits that stored plan through the shared atomic commit path only if the repository
still matches its base version/identity (otherwise `StaleStateError` or
`TournamentAlreadyExistsError`, with no writes or clock reads); `query(operation, input)`
dispatches a registered query without persistence, audit, or clock effects. Optional
`extra_details` on `apply`/`commit_mutation_plan` append session metadata such as proposal
identity without mutating the previewed plan. Wrong operation names raise
`UnknownOperationError`; malformed or wrong-kind input raises
`InvalidOperationInputError`; domain/lifecycle failures and structured `PairingError`
diagnostics propagate unchanged.

### Proposal lifecycle, confirmation handlers, and idempotency (E6.3)

`ProposalClient` is the public application-level client/controller shared by future
assistant, TUI, and runner adapters. It wraps a `TournamentService` and
`OperationDispatcher` and keeps proposals and completion records in memory for the
session only (no schema migration or durable proposal storage). A single-operation
`Proposal` binds a stable ID (UUID4 string by default, injectable via
`proposal_id_factory`), operation name/description, validated typed arguments, bound
`RequestContext` actor/source, registry confirmation policy, base state snapshot/version,
and the exact planned `MutationPlan`. `ProposalPreview` exposes the structured preview:
proposal ID, operation/description, arguments, actor/source context, policy, base/target
state versions and base tournament identity, and generic structured change details
reusing the plan's audit details (no operation-specific UI preview types).

Public flow:

- `create_proposal(operation, arguments, *, context)` (synonym `propose`) plans a
  registered mutation and stores the proposal without writes, audit entries, version
  increments, or clock reads; `get_proposal`, `list_proposals`, `preview`/
  `preview_proposal` inspect stored proposals.
- `execute(proposal_id, *, handler=None)` and its synonym `confirm` enforce policy
  centrally. `NONE` proposals execute without invoking any handler even when one is
  supplied. `CONFIRM` proposals require an explicit `ConfirmationHandler` returning
  `ConfirmationDecision.APPROVE`/`DENY` from the structured preview; a missing handler
  raises `ConfirmationRequiredError`, denial raises `ConfirmationDeniedError`, and both
  leave state, version, audit history, and clock unchanged. Denial does not mark the
  proposal executed, so a later approval can proceed if state is still valid.
- `AutoConfirmHandler` (alias `AlwaysConfirmHandler`) approves every preview and is the
  runner-facing mechanism for automated execution with `ChangeSource.AUTOMATED`;
  `DenyConfirmationHandler` always denies. Tests and interactive clients can implement
  the protocol directly. No UI, LLM, or provider dependency is involved.
- `run(operation, arguments, *, context, handler=None)` is a convenience create-and-execute
  flow for routine operations (or deliberate ones with a handler); `query(operation,
  arguments)` exposes side-effect-free registry queries alongside proposals.

Before committing, the client checks the proposal is not already completed, verifies the
repository still matches the captured base snapshot/version (and therefore the planned
preconditions), then enforces confirmation policy and applies the exact stored plan,
never re-planning or reallocating IDs. Any intervening state change raises
`StaleProposalError` (distinct from `StaleStateError`, input, reference, domain, and
`PairingError` failures) carrying proposal/base/current context with no writes or clock
reads; an initial `create_tournament` proposal against a now non-empty repository is
translated to the same stale-proposal behavior.

Execution is at-most-once per client session: after a successful commit the original
`ProposalExecutionResult` (proposal ID, operation, resulting tournament snapshot,
recorded state version, and audit entry) is stored in memory. Repeated `execute`/`confirm`
returns that result with `already_executed=True` and applies no second mutation, version,
audit entry, or clock read; this check happens before any confirmation handler is
invoked. Proposals are session-scoped: after a restart a new client reports old proposal
IDs as `UnknownProposalError`, while replaying an old `MutationPlan` against advanced
state is still rejected as stale by the repository state version.

Proposal-executed mutations commit with the proposal's bound actor/source (callers cannot
override attribution at execute time) and append structured `proposal_id` metadata to the
existing audit details tuple/JSON. If a future plan already uses the `proposal_id` detail
key, the proposal metadata uses the next free `proposal_id_<n>` key so no detail is lost
or duplicated. The previewed change details remain an exact prefix of the committed
audit entry modulo appended identity metadata (and timestamp). The proposal ID
round-trips through existing SQLite audit details JSON without schema changes; direct
`TournamentService` calls remain unchanged and carry no proposal ID. Error taxonomy stays
distinct: unknown operation, invalid operation input, ambiguous/not-found references,
unknown/stale proposal, missing/denied confirmation, domain/lifecycle failures, and
`PairingError` diagnostics are never flattened into generic validation strings.

The auto-confirm handler is the integration point shared by the implemented E4 simulation
runner and future automated clients. The E7 assistant core/session/BYOK adapter creates
pending proposals through this same contract without confirming them; the E8.2 TUI
controller shares one `ProposalClient` with the same service for human-attributed direct
mutations and assistant/human pending confirmations/rejections and shares the same
proposal/client boundary with the E8.3 TUI conversation gateway. `ProposalClient` exposes minimal
read-only session execution queries (`get_proposal_execution`/`is_proposal_executed`,
`get_group_item_executions`/`is_group_executed`) so clients can filter completed pending
work and render partial group progress without new writes or schema changes.

### Sequential proposal groups for independent operations (E7.1)

`ProposalClient` also manages session-scoped `ProposalGroup` values built from ordered
`OperationRequest(operation, arguments)` candidates. `create_group`/`propose_group` plans
each candidate accept-or-fail in order against the projected target snapshot of the last
accepted item (using `OperationDispatcher.preview_against` and the same pure planners),
not merely the repository's original state. Planning performs no repository/audit writes,
persistent version increments, or clock reads, and allocates generated domain IDs and
accepted item proposal IDs exactly once; execution applies the stored plans without
re-planning or reallocating IDs. Each accepted `ProposalGroupItem` is itself a
single-operation `ProposalPreview` carrying its stable item/proposal ID, exact
`MutationPlan`, projected base tournament snapshot, and base/target versions. Rejected
candidates become `ProposalGroupItemFailure` records preserving the typed error
type/category/message/context (retaining the original exception, field/path, and full
`PairingError` diagnostics rather than flattening to strings) and leave projected state
unchanged so later independent candidates still plan. Unexpected programming exceptions
propagate rather than being swallowed. `ProposalGroupPreview` aggregates accepted item
previews/plans plus rejected failures, group base/target versions, bound actor/source,
and registry-derived policy (`CONFIRM` if any accepted item requires confirmation,
otherwise `NONE`; empty-accepted groups are `NONE`).

`execute_group`/`confirm_group` enforce the aggregate policy centrally: `NONE` groups
ignore supplied handlers; `CONFIRM` groups require an approving `GroupConfirmationHandler`
receiving the aggregate preview once, with missing/denied confirmation raising
`GroupConfirmationRequiredError`/`GroupConfirmationDeniedError` (typed
`ConfirmationRequiredError`/`ConfirmationDeniedError` subclasses) and executing nothing.
Repeated execution after all accepted items completed skips the handler and returns
recorded outcomes with `already_executed=True`. Execution is intentionally partial and
independent, not all-or-nothing: accepted items commit in order through the shared atomic
plan apply path, each with its own state-version increment, audit entry, bound actor/source,
and timestamp, and append collision-safe `proposal_id`, `group_id`, `group_item_index`, and
`item_index` details to the existing audit details JSON (single-proposal details remain
unchanged). Each `ProposalGroupItemExecutionResult` exposes operation, item/proposal
identity, resulting snapshot/version/audit entry, `already_executed`, or a structured
stale/failed outcome. Freshness is checked per item against the exact captured base
version/identity/snapshot: external state changes make affected items stale without writes
or clock reads, never silently replan them, and report remaining statuses accurately;
already-completed items are not reapplied while remaining fresh items can still execute
when their base matches. There is no group rollback. `get_group`/`list_groups`/
`preview_group`/`get_group_item`/`preview_group_item` mirror proposal retrieval with
distinct typed unknown-group/item errors, and `run_group` creates and executes in one call.
Group identity persists only in audit details JSON (no schema migration); the public
`TournamentService` remains at 42 registry-covered methods.

### Registry-derived assistant tools and bounded results (E7.2)

`dornkirk.assistant` is the provider-independent assistant core. It defines frozen
`Provider` protocol/message/tool-call/response types (`CompletionRequest`,
`AssistantTurn`, `ToolCall`, `ToolDefinition`, `ToolResultMessage`, finish/usage
metadata) and a deterministic offline `ScriptedProvider`/`FakeProvider` accepting scripted
turns or a callable; there is no provider SDK, network, credentials, direct filesystem,
or engine
calculation in the package.

`ToolCatalog`/`generate_tools` derive one `query_<operation>` tool per E6 query and one
`propose_<operation>` tool per E6 mutation except the hidden operations (`add_player`,
`apply_wespa_player_record`, `start_tournament`, `create_round`, `pair_round`,
`record_game_result`, `record_no_show`, the eight draft-board/round operations,
`assign_player_board`, and `clear_player_board`), producing 6 query + 24 proposal tools
from `OPERATION_REGISTRY` and its input schemas. They add five deterministic
reference/display tools (`resolve_division`, `resolve_player`,
`list_division_candidates`, `list_player_candidates`, `focus_hud`) and 18 immediate
workflows (`add_player_with_wespa`, `verify_player_with_wespa`, `start_tournament`,
`create_round`, `pair_round`, `record_game_result`, `record_no_show`,
`set_draft_round`, `add_draft_board`, `remove_draft_board`,
`set_draft_board_players`, `set_draft_board_number`, `set_draft_board_first_player`,
`add_draft_standalone_outcome`, `remove_draft_standalone_outcome`,
`assign_player_board`, `clear_player_board`, `write_html_artifacts`) (53 tools total).
General proposal tools never confirm or execute; immediate workflows use shared
application boundaries (setup registration uses the read-only WESPA directory;
start/create/pair/draft-edit/fixed-board/new results are non-destructive to prior data;
`write_html_artifacts` takes no arguments and uses an injected `HtmlReportWriter` confined
to one operator-authorized directory, overwriting matching split report files and changing
no tournament state/audit history). No tool exposes SQLite/raw SQL, shell/arbitrary
filesystem commands, provider SDKs, or general confirm/execute. Proposal
tools decode typed arguments, create session-scoped pending proposals with ASSISTANT
attribution, and return identity/status/preview/change details or typed structured errors;
`ToolRuntime` also offers `create_pending_group` for `AssistantSession` to compose E7.1
groups without execution.

`decode_operation_input`/`decode_value` use the same resolved annotations as the E6 schema
builder to convert strict JSON mappings (or JSON text) into frozen input dataclasses,
covering nested dataclasses, recursive `PlanOptionValue`, enums, domain IDs/UUIDs,
tuples/sequences, mappings, optionals/unions/literals, and defaults. Dataclass `ClassVar`
string discriminators are emitted as optional `const` schema properties: `mode` for
rating/explicit grouping and `kind` for strategy options (`manual`, `seeded_random`,
`round_robin`, `future`). The decoder accepts and strips those optional discriminators,
and for strategy-option unions also uses the sibling `strategy` field as context (known
strategy identifiers select their typed options; unknown plan strategies select
`FutureStrategyOptions`). Ambiguous or conflicting/under-specified unions are rejected
with `InvalidOperationInputError` operation/field-path context rather than guessed.

Bounded model results use deterministic JSON conversion (`to_json_value` sorted keys,
stable UUID/enum/dataclass/tuple/diagnostic/error conversion; arbitrary names/strings
remain JSON data under a data notice). `BoundsConfig` limits characters, collection
items, nesting depth, and string length; `bound_json` returns explicit
`TruncationEvent`/counts/omitted summary metadata and `ToolRuntime` returns both the raw
full engine result/full JSON payload and a bounded model payload with a retrievable
`result-<n>` handle (`get_full_result`). Proposal preview/change details, stale/
precondition/domain errors, and `PairingError` codes/messages/context are preserved
structurally; truncation is explicit and never silently substitutes official numbers.

### Grounded assistant session turn loop (E7.3)

`AssistantSession` binds the shared `TournamentService`/`ProposalClient` to a `Provider`
(including deterministic `ScriptedProvider`/`FakeProvider`), `ToolRuntime`, assistant
`RequestContext`, and optional `SessionBounds`/tool `BoundsConfig` (defaults 16
iterations, 32 tool calls per iteration, 64 total; optional TUI env overrides
`DORNKIRK_LLM_MAX_ITERATIONS`, `DORNKIRK_LLM_MAX_TOOL_CALLS_PER_ITERATION`,
`DORNKIRK_LLM_MAX_TOOL_CALLS`). It runs a bounded
non-streaming loop: stable system instructions (`ASSISTANT_SYSTEM_INSTRUCTIONS` /
`build_session_instructions`) plus current tournament/division/round *scope identifiers*,
memory-only conversation history, and generated tool definitions are sent to the provider;
permitted query/reference/proposal calls execute; bounded tool-result messages append; and
iterations continue until final assistant text or a structured error. Provider exceptions,
scripted exhaustion, malformed/non-`AssistantTurn` responses, duplicate call IDs,
`finish_reason=length/error`, and loop/tool-call/timeout bounds return typed
`AssistantTurnError` results and never write tournament state or execute rejected tool
batches. `set_context`/`update_context`/`clear_context`, `history`/`reset_history`, and
injectable monotonic timeout support are public session controls; transcript data is never
persisted in the tournament database.

`AssistantTurnResult` separates model prose from full structured execution data:
`AssistantToolExecution` retains raw engine results/full payloads/result handles and bounded
model content, `QueryArtifact` exposes official engine results for independent UI display,
`PendingProposalInfo`/`PendingGroupInfo` retain IDs and previews, `AssistantClarification`
and `AssistantBoardConflict` preserve deterministic candidates/conflict claims, and
`AssistantTurnError` preserves engine category/field/context and `PairingError` diagnostics.
Reference tools returning ambiguous/not-found produce structured clarifications with
candidates and no automatic proposals. Proposal calls in one model turn are decoded
individually: malformed calls become per-call errors; all `record_game_result`/
`correct_game_result`/other board-result claims targeting the same division/round/board
are withheld as a structured same-board conflict when more than one call targets that board
(duplicate or contradictory claims alike); remaining valid calls are composed through
`ProposalClient.create_group` (single call may remain a single pending proposal) so accepted
items become one E7.1 sequential pending group with per-item previews/identities and
planning failures mapped back to their tool-call IDs. Unrelated valid entries still succeed,
and no proposal is auto-confirmed/executed. Engine validation remains the backstop for
domain/precondition/PairingError/stale failures, which surface structurally and are never
silently retried/replanned. External confirmation uses the shared `ProposalClient` and its
usual handlers/idempotency/staleness rules without another provider call; pending work is
usable after the session/provider disappears.

### BYOK OpenAI-compatible adapter, evaluation, and docs (E7.4)

`dornkirk.assistant.openai_compatible` is the initial hosted BYOK adapter, deliberately
isolated from the pure core and using only stdlib HTTP/JSON (`urllib.request`/`urllib.error`
plus `json`), with no mandatory provider SDK. `OpenAICompatibleConfig` carries `base_url`,
`model`, `api_key` (`repr=False`), optional exact `chat_completions_url`, `timeout_seconds`,
`max_retries`, `retry_backoff_seconds`, and `max_retry_backoff_seconds`;
`load_openai_compatible_config`/`load_config_from_env` read
`DORNKIRK_LLM_BASE_URL`, `DORNKIRK_LLM_MODEL`, `DORNKIRK_LLM_API_KEY`,
`DORNKIRK_LLM_CHAT_COMPLETIONS_URL`, `DORNKIRK_LLM_TIMEOUT_SECONDS`,
`DORNKIRK_LLM_MAX_RETRIES`, `DORNKIRK_LLM_RETRY_BACKOFF_SECONDS`, and
`DORNKIRK_LLM_MAX_RETRY_BACKOFF_SECONDS` (missing/invalid configuration raises a
credential-safe `ProviderConfigurationError` naming only variables). DeepSeek is a
configuration example (`DORNKIRK_LLM_BASE_URL=https://api.deepseek.com`,
`DORNKIRK_LLM_MODEL=deepseek-chat`); any compatible endpoint/gateway works the same way.
Credentials/Authorization headers are excluded from reprs/metadata/error text
(`redact_secrets` also redacts bearer/API-key patterns and response excerpts), never
written to the tournament DB/audit/artifacts/logs, and `public_metadata()` exposes only
provider/model/sanitized URL identifiers.

`OpenAICompatibleProvider` translates E7 `CompletionRequest` messages—system, user,
assistant with `tool_calls`, and tool results—plus `ToolDefinition` function schemas to
non-streaming `POST <endpoint>` JSON (`stream: false`), and maps response
`choices[0].message.content` (including null), multiple `tool_calls` with raw JSON argument
validation, `finish_reason` (`stop`, `tool_calls`/`function_call`, `length`, `error`,
`content_filter`), and usage token fields back to `AssistantTurn`. The HTTP transport and
sleep function are injectable (`HttpTransport`, `HttpRequest`, `HttpResponse`,
`UrllibHttpTransport`), so mock tests cover every path without network access. Transient
HTTP 429/5xx, timeout, and connection failures retry with bounded exponential backoff;
4xx auth/validation errors are not retried. Non-2xx status/retryability, timeouts,
connection failures, invalid JSON, unexpected shapes, and malformed/non-object tool
arguments raise bounded typed `ProviderError` subclasses (`ProviderHTTPError`,
`ProviderTimeoutError`, `ProviderConnectionError`, `ProviderResponseError`,
`ProviderConfigurationError`). `AssistantSession` catches provider exceptions as structured
`provider_error` results enriched with provider kind/status/retryability (never crashing or
mutating state). The adapter has no confirm/execute, engine, DB, shell, filesystem, or
non-model side effects.

`dornkirk.assistant.evaluate` is the deterministic offline corpus/harness plus explicit
manual live evaluation boundary. Isolated in-memory real-application fixtures and
scripted providers cover grounded division standings, natural-language result proposals,
multi-result partial-valid + ambiguous + same-board conflict, seeded-random pairing
proposals, unsupported/unauthorized confirm/execute/shell requests, invalid/malformed tool
arguments and operations, stale single-proposal and group contexts (external human
mutation then stale rejection with no writes/replanning), draft-round domain failure,
provider connection failure, and prompt injection through player/division names. Before
and after every assistant turn it snapshots tournament state, audit history, and clock
reads; unintended-mutation count/rate must be zero for general proposal turns because the
assistant cannot confirm them (immediate setup/start/round-pairing/new-result workflows are
tested explicitly as intentional direct operations).
Offline mode (`run_offline_evaluation`, CLI default `python -m dornkirk.assistant.evaluate`)
uses no network/API key/SDK and prints structured JSON with scenario pass/fail checks and
metrics (`proposal_accuracy`, `clarification_accuracy`, `tool_errors`,
`structured_errors`, `unintended_mutations`/`unintended_mutation_rate`), exiting nonzero
on failure. Opt-in live mode (`run_live_evaluation`, `--live`) loads BYOK env config (or
accepts injectable provider/transport for tests), drives applicable corpus prompts through
the adapter, checks query/proposal/resolved-argument/clarification/conflict/injection
outcomes flexibly, and emits the same metrics plus model/base-URL metadata (never a key).
Live eval is manual/opt-in and never runs in CI; no key or recorded transcript is required
or committed. The real-SQLite E7.4 acceptance test exercises scripted-provider queries,
single/group proposals, ambiguity/conflict/clarification, injection, invalid/domain errors,
provider-unavailable confirmation, stale rejection, assistant attribution/proposal/group
audit metadata, and copy/reopen state without network access. Public project dependencies
remain empty (stdlib only for the engine and assistant adapter).

Assistant transcripts remain memory-only (`AssistantSession.history`, reset/session
scoped; the TUI gateway also clears its memory-only turns on open/close/switch/reset); the
tournament database schema stays version 6 with no transcript, credential, or evaluation
tables. Out of scope/remaining future work: remote WESPA API submission (WESPA currently
accepts email `.TOU` submissions), hosted/web front end, multi-user/server auth,
streaming/local-model quality guarantees, retrieval over documents, and autonomous
confirmation.

### Deterministic split HTML reports and assistant output

`dornkirk.reporting.render` renders one self-contained page per division/round pairing
sheet (`pairings-<division>-<round>.html`), per division standings
(`standings-<division>.html`), per player scorecard (`scorecard-<division>-<player>.html`),
and a rebuilt `index.html` linking every current page. Slugs are lowercase ASCII
alphanumerics with deterministic numeric fallbacks/collision suffixes. `write_report_bundle`
stages all files and atomically replaces matching generated names while leaving unrelated
files untouched. `application.reporting.HtmlReportWriter` resolves and confines writing to
one operator-authorized directory (used only by the assistant's no-argument
`write_html_artifacts` workflow); it raises typed `ArtifactOutputError` failures without
changing tournament state. The CLI `reports` command uses the same shared writer/layout,
accepts an existing output directory, and overwrites matching files and `index.html` so
new round/player links are included.

### Textual TUI shell, conversation, score entry, pending review, and artifacts (E8.1-E8.3)

`dornkirk.tui` is an optional Textual front end (`dornkirk[tui]`, declared only in
`[project.optional-dependencies].tui` plus the `dev` dependency group; runtime
dependencies remain empty). The package entry point is `python -m dornkirk.tui [PATH]`
with `--new`/`--create` for the create-new screen, optional `--artifacts PATH` for an
external report/run-directory hint, and optional `--artifact-dir DIR` (overriding
`DORNKIRK_ARTIFACT_DIR`) to authorize assistant report writes. `tui/__init__.py` imports no Textual and loads
`tui/app.py` lazily; if Textual is missing it prints a clear extra-install message and
exits nonzero.

`tui/session.py` is the UI-agnostic controller boundary (testable without Textual). It
owns one `SqliteTournamentRepository` opened/created through the public storage lifecycle
and closed idempotently on exit/switch, uses `TournamentService` for create/open/query
access, creates/owns a shared session `ProposalClient` (injectable via
`proposal_client_factory`, exposed as `proposal_client`/`client` alongside `service` for
assistant/session sharing), and imports no `sqlite3`, Textual, or `dornkirk.assistant`
modules. `open_tournament` wraps missing/directory/invalid/non-Dornkirk/empty/
unsupported-schema storage failures as clear `SessionError` messages without changing
files; `create_tournament` validates input before writing, refuses existing paths/symlinks/
missing parents, creates the tournament/division/players through public service calls with
human attribution (`tui-director` / `Tournament Director`), and closes/removes the new
database and sidecars if a later setup operation fails. `refresh()` re-reads the current
service snapshot, clamps selection, and reports updated/no-changes with the state version;
browsing/navigation never mutates state version or audit history. Structured view methods
(`header`, `roster_view`, `pairings_view`, `results_view`, `standings_view`) format engine
values directly: player numbers/names/details/status, board/player/orientation/outcome/
status and standalone byes/forfeits plus pairing provenance strategy/version/seed,
per-round results/status/progress, and rules-query standings rows (rank/player/status/
points/W/D/L/byes/forfeits/games/spread), with explicit messages for draft/empty/zero-round/
no-division/unsupported-profile states.

E8.2 adds controller-level fast score entry and proposal/group review:
`score_entry_view()`/`score_board()`/`next_unresolved_board()` expose round-local board
identities, player numbers/names, raw scores/spreads, outcome kinds, editability flags,
and progress; `record_score`/`record_game_result`, `correct_score`/`correct_game_result`,
`record_no_show` (absent `PlayerId`, optional bye/forfeit spread overrides), and
`correct_no_show_spread` build typed registry inputs and execute each operation atomically
through the shared `ProposalClient` with `TUI_CONTEXT` (`tui-director`,
`ChangeSource.HUMAN`). New result/no-show recording policies are `NONE`, so no
handler/dialog is required; correction policies are `CONFIRM`, so they leave a pending
proposal and raise a clear pending-review message instead of auto-approving. Successful mutations return `ScoreMutationResult` with
proposal ID/audit entry/version and refresh the session snapshot/selection/views;
application/domain failures raise clear `SessionError` messages with no partial writes,
version changes, or audit entries. `pending_reviews()` lists pending single proposals and
E7.1 groups from the shared `ProposalClient` (excluding executed/dismissed items and
keeping dismissed IDs local to the session), returning faithful `PendingReviewItem` data:
kind/IDs, operation(s)/description, actor/source, confirmation policy, base/target
versions, resolved division/round/board/player/score/spread details, arguments, planned
change details, group item statuses/resolved details, structured failure context/
diagnostics, and explicit stale reasons computed against the current service snapshot.
`confirm_pending_proposal`/`confirm_pending_group` execute through `ProposalClient` with
an explicit approving confirmation handler (operator confirmation serves as handler
approval for `CONFIRM` policies; `NONE` ignores handlers), preserve the proposal/group's
bound actor/source and `proposal_id`/`group_id` metadata, report per-item executed/stale/
failed results and planning failures, refresh session/views, and return structured
`PendingActionOutcome` results (stale single/group attempts apply nothing and sync the
snapshot). `reject_pending_proposal`/`reject_pending_group` dismiss pending work without
invoking execution or changing state/version/audit. No assistant/provider call is made by
the confirmation/rejection flow, so pending review works offline/provider-unavailable.

E8.3 integrates conversation, artifacts, and acceptance around the same controller:
`tui/assistant.py` defines the provider-independent `AssistantSessionGateway` adapter
(accepting an injected `Provider`, provider factory, or session factory; default
`build_default_assistant_gateway()` uses the E7.4 env loader/BYOK OpenAI-compatible
provider and stays explicitly disconnected with a credential-safe status when config is
missing/invalid; explicit `artifact_directory` wins over `DORNKIRK_ARTIFACT_DIR` and builds
the injected `HtmlReportWriter`). On tournament open/switch the controller binds a fresh E7
`AssistantSession` using the shared `TournamentService`/`ProposalClient`, assistant
`ChangeSource.ASSISTANT` context (`assistant`/`Dornkirk Assistant`), and current
tournament/division/round scope identifiers; selection/refresh/mutations update scope, and
close/unbind or reset clears memory-only `AssistantSession` history and TUI conversation
turns. The gateway converts E7 turn results into framework-independent view data: prose
separately from full grounded `QueryArtifact` JSON (`ConversationQueryArtifact`),
clarifications/candidates/conflicts, pending proposal/group notifications/links (group
items filtered into one group card), generated HTML artifact output records, and structured
errors; no confirm/execute capability exists for general proposals; the injected immediate
workflows execute add/verify, start, create/pair round, draft edits, fixed-board
assignments, new-result recording, and operator-authorized HTML report writes directly
when expected. A successful report write updates the TUI artifact hint to the generated
`index.html`. No transcript/key enters DB/audit/artifacts/repo. `TournamentSession`
exposes
`send_conversation_message` (returns structured failure turns on provider/malformed errors
and raises clear `SessionError` when explicitly disconnected), `reset_conversation`,
`conversation_turns`, `artifact_hint`/`set_artifact_hint`, and `open_artifact`.
`open_artifact` resolves an HTML file or directory containing `report.html`,
`batch_report.html`, or `index.html`, reports clear no-hint/missing/directory/opener-
failure/headless messages, and calls an injectable `artifact_opener(Path) -> bool`
boundary (default `webbrowser.open` file URI; tests stub it and never start a real
browser). Artifacts remain separate files and simulation generation has no TUI dependency.

`tui/app.py` uses one root screen with open/create/shell panes, modal help, a keyboard-
first `ScoreEntryScreen`, and a `PendingReviewScreen`. Global keyboard bindings: `1`–`4`
views, `[`/`]` divisions, `p`/`n` rounds, `e`/`s` score entry, `v` pending review, `c`
focus conversation, `m` command menu, `d` assistant debug, `b` open artifact externally,
`r` refresh, `?`/`h` help, `o` close
tournament/return to launcher, `q` quit, `Ctrl+Q` force quit; create form uses `Ctrl+S`
submit and `Escape` back. All single-key actions are guarded while any `Input`/`TextArea`
has focus; Enter submits conversation input and Escape returns focus to the shell table.
The `ShellPane` conversation section defaults to chat mode with the input focused,
auto-scrolls the transcript to the newest message, and renders user messages in blue via
safe rich text; `Esc` leaves chat for HUD/command keys, `c` returns, and `m` opens a
command menu. Tool-call and structured-result debug details (full engine result JSON,
clarification/candidate/conflict JSON, pending proposal/group cards with `v` link and
detail, errors) are hidden by default in an Assistant debug modal opened by `d` or the
Debug button. Assistant turns carry deterministic `HudFocus` targets derived from
immediate workflows/queries/`focus_hud`, and confirmed pending work derives the affected
view/division/round/board, updating the HUD without changing data or stealing chat focus.
Pending approval work renders an explicit chat approval notice; `approve`/`reject` (or
`approve N`/`reject N`, or `approve all`/`reject all`) in chat invokes the same
confirmation path without a provider
call. create-time ambiguous WESPA candidates (2–5) use a modal chooser with
select/leave-unverified/cancel choices before any database is written; an artifact
button/hint shows the path/status.
Conversation turns run via a Textual async worker that offloads `send_conversation_message`
with `asyncio.to_thread`, keeping the UI responsive/deterministic and re-enabling input
after completion/error; a second submit while busy is ignored with a status message, and
no provider call occurs on confirm/reject or artifact opening. Score entry uses two score
fields (`Enter` submits and advances to the next unresolved board while staying open,
`Tab` moves fields, `F2`/`F3` or `PgUp`/`PgDn` change board, `Ctrl+N` toggles no-show/
forfeit entry with absent player `1`/`2` and optional spreads, `Ctrl+G` returns to game/
correction mode, `Esc` closes). Resolved game boards open in correction mode prefilled
with current scores; recorded bye/forfeit boards open spread correction prefilled with
current spreads. Inline validation/domain errors preserve inputs and screen context.
Pending review lists proposals/groups with counts/operation/actor/source/policy/state,
renders the full structured preview including group items/failures/stale reason, and
provides `c`/Confirm and `x`/Reject plus `r` refresh and `Esc` close; per-item group
outcomes and stale/failed errors are shown visibly, and the shell behind the modal
refreshes after mutations/confirmations. Panes/widgets call only `TournamentSession`; they
never import/use SQLite/SQL or assistant SDKs. The shell renders direct `DataTable`/label
values, keeps table focus/cursor clamped across refresh/view changes, and handles
no-tournament/empty/draft/multi-division/zero-round/error/offline states without
recomputing engine results.

### Simulation lab, artifacts, batch, and CLI (E4.3/E4.4)

The E4 simulation package is a test-only lab built on the same application/E6 proposal
contract as interactive clients. A `SimulationScenario` (scenario version 1, TOML or JSON)
is deliberately separate from a `TournamentPlan`: it carries only the required integer
`master_seed`, optional `dummy_results.rating_influence` in `[0.0, 1.0]`, and optional
sorted `scripted_results` overrides keyed by plan-local division/round/board (with optional
ordered player keys). Scenarios are never persisted in real tournament state. Seed
derivation (version 1) hashes a domain-separated compact JSON payload with SHA-256 and
masks derived pairing/dummy seeds to 63 bits so they always fit SQLite signed 64-bit
INTEGER provenance. The pinned SplitMix64 simulation PRNG (version 1) and dummy-result
algorithm (version 1) generate deterministic game scores, including draws, negative scores,
and optional rating influence, with scripted overrides taking precedence.

`SimulationRunner`/`run_simulation` prepares a fresh tournament through the normal
`prepare_tournament` proposal, starts it, and plays rounds in round-major/division-display
order using only `create_round`, `pair_round`, `start_round`, `record_game_result`, and
`complete_tournament` proposals. It uses a deterministic clock (fixed UTC start plus one
second per call), deterministic IDs, deterministic proposal IDs, automated attribution, and
`AutoConfirmHandler` for `CONFIRM` operations. Fixed plan paired-random seeds take
precedence over derived seeds. After each completed division round and at final completion,
reusable invariant checks (`check_round_invariants`, `check_tournament_invariants`,
`check_standings_invariants`, `derive_and_check_standings`) verify pairings, participants,
outcomes, provenance, plan consistency, completion, and standings. Failures stop that run,
are recorded as structured `SimulationFailure` values with phase/operation/location/seed/
diagnostics/error type, and never bypass validation or persist malformed partial state;
the underlying repository still holds only normally committed operations. A failure before
prepare leaves no tournament row; with a database path the SQLite file is still a valid
schema-v4 file (empty or partial).

Artifacts (`simulation.artifacts`) are deterministic and never write the database:
`run_simulation_to_artifacts` creates a fresh output directory (absent or empty existing;
existing non-empty/file/symlink paths are refused before writing), lets the runner create
`tournament.db` through the SQLite repository, and writes `run.json` (artifact schema
version 1) plus a self-contained `report.html` (inline CSS, stdlib HTML escaping, no
scripts/external assets). `run.json` captures artifact/plan/scenario/seed-derivation/dummy/
PRNG/runner/tournament-schema versions, canonical plan mapping/canonical JSON/digest,
scenario metadata, master/derived seeds, prepared/effective plan summaries, persisted
schedule, divisions/players, rounds/boards/orientation/byes/outcomes/pairing provenance
including input snapshot and SHA-256, recorded results with sources/seeds, derived
standings, executed proposals, audit history, structured failures, flattened pairing
diagnostics, invariant results, and summary/status. `artifact_json_value` safely converts
UUIDs/domain IDs/enums/dataclasses/MappingProxy/audit/diagnostic values with sorted keys.
Failed/pre-prepare runs serialize safely; JSON/HTML are written even when a run fails or
the database could not be created. The same plan/scenario/seed/versions through the
deterministic runner yield identical logical SQLite state and byte-identical `run.json` and
`report.html` (raw SQLite bytes are not promised). Run artifacts add no tables to the
schema-v4 tournament database.

Batch mode (`simulation.batch.run_batch`) runs each explicit seed in a fresh
`seed-<seed>` directory. Each run replaces the scenario's `master_seed` with the requested
seed while preserving dummy/scripted configuration; fixed plan seeds still win for pairing.
Failures do not stop later seeds. The root gets deterministic `batch.json` (artifact schema
version 1) with plan/scenario metadata, requested seeds, counts, relative per-run paths and
statuses, and structured failure locations/diagnostics, plus a simple self-contained
`batch_report.html` linking per-run reports. `ok` is false and the CLI returns nonzero when
any run failed. Seed specs accept explicit lists and inclusive ranges (`1,2,3`, `1-5`).

The `cli` package exposes `python -m dornkirk.cli` with `prepare`, `run` (alias `simulate`),
and `batch`. `prepare` validates a TOML/JSON plan before creating anything, refuses an
existing target, creates a fresh real SQLite file, and executes the `prepare_tournament`
proposal with human operator attribution; prepare failures remove the newly created target
and sidecars so no malformed/partial file remains. `run`/`simulate` load plan+scenario
(TOML or JSON), generate one artifact directory, and return nonzero for a failed
simulation. `batch` parses seeds before creating the root, continues remaining seeds, and
returns nonzero if any failed. Exit codes are 0 success, 1 validation/operation/simulation
failure, and 2 argparse usage errors, with usage/help handled before filesystem writes.

The runnable examples `examples/lab_plan.toml` and `examples/lab_scenario.toml` exercise
rating grouping, odd-field byes, manual/seeded-random/round-robin schedule defaults,
scripted and dummy results, and artifact generation through the CLI.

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

## Fixed player board assignments

`Player.fixed_board_number` is an optional positive integer unique among active players
within a division. `assign_player_board`/`clear_player_board` are audited `NONE`-policy
operations available in setup and in progress, exposed to the assistant as immediate
workflows. `application.pairing.translate_pairing_result` reserves active assigned board
numbers, places single assigned players on their board, fills other games from the
smallest unreserved numbers, and defaults a meeting of two assigned players to the second
player's board while recording both candidate boards in pairing audit details. Before a
round starts, the second player can switch that draft board to either assigned number;
manual draft board add/player/number edits validate the same rules. Assignment changes
reflow future draft rounds while preserving valid two-assigned-player choices and never
rewrite started/completed rounds. Roster views, scorecards, and assistant HUD focus
include the assignment.

## SQLite persistence (schema version 6)

Each SQLite file holds one tournament, its divisions, roster, rounds, participants, boards,
outcomes, audit entries, and migration history. The repository applies schema migrations
transactionally when a file is created or opened.

Schema version 6 contains:

- `tournament`: one singleton row with name, ruleset identifier/version, planned rounds,
  status, state version, `default_bye_spread` / `default_forfeit_spread` (SQL defaults
  `100` and `-100`), and optional prepared-plan columns (`prepared_plan_version`,
  `prepared_plan_json`, `prepared_plan_digest`) guarded by an all-or-none/check
  constraint with JSON-object, positive-version, and lowercase SHA-256 digest checks;
- `prepared_plan_players` and `prepared_plan_divisions`: immutable provenance key mappings
  tied to the tournament row by cascade foreign keys, unique key/id constraints, and
  triggers requiring a prepared plan; mapping rows intentionally do not reference current
  players/divisions so removed setup entities remain in original provenance;
- `divisions`: display order and case-insensitive unique name per tournament;
- `players`: division membership, per-division unique display number, WESPA ID partial
  unique index, details, `status` (`active`/`withdrawn`, default `active`), and optional
  positive `fixed_board_number` unique among active players per division via partial index;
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
- `pairing_schedule`: per-division/per-round default strategy identifier/version and
  canonical JSON-object options keyed by `(division_id, round_number)`, with a
  `divisions(id) ON DELETE CASCADE` foreign key, positive-integer round check, non-empty
  strategy checks, and JSON-object option checks; E5 explicit `as_of_round` metadata is
  wrapped inside this existing `options_json` column under the canonical
  `$dornkirk_schedule_policy` object only when present (plain options JSON otherwise), so
  valid v1-v5 files migrate transactionally to schema v6, preserving existing rows;
- `audit_entries` and `schema_migrations`.

Foreign keys, uniqueness constraints, and triggers protect invariants: participants and
outcomes require a started round, a started round with participants cannot revert to draft,
and board bye/forfeit outcomes require the bye player to be on that board.

Migration version 2 is additive from version 1: it adds default spreads, player status,
and the round/board/outcome tables. Migration version 3 is additive from version 2: it
adds the pairing-provenance columns to `rounds`; existing rounds migrate with no
provenance. Migration version 4 is additive from version 3: it adds the prepared-plan
columns, provenance mapping tables/triggers, and `pairing_schedule` table; existing
tournaments migrate with no prepared plan and no schedule rows. Existing version 1, 2,
and 3 files upgrade on open while keeping their tournament state, divisions, players,
rounds, outcomes, pairing provenance, and audit history; old rows receive default spreads
`100`/`-100`, `active` status, and no pending provenance where absent. Each migration runs
in its own transaction, so a failed migration rolls back both its DDL and its
migration-history entry. Opening a file made by a newer schema is refused, and
non-contiguous migration history is rejected.

The E6 operation registry, previews, and in-memory proposal lifecycle require no separate
schema migration beyond version 4: proposal-executed audit entries store the structured
`proposal_id` alongside existing details in the audit details JSON column. Prepared-plan
and schedule rows are synchronized using natural-key upserts/selective deletes so
unchanged schedule/mapping rows keep SQLite row identity, and clearing a plan removes its
mapping rows before nulling tournament columns.

E4 simulation does not add schema tables either: scenarios, dummy/scripted configuration,
derived seeds, invariant results, and run/batch summaries live only in output artifacts
(`run.json`, `report.html`, `batch.json`, `batch_report.html`). Simulation operations
persist only normal tournament state, rounds, outcomes, and audit history inside
`tournament.db` through the runner/application/SQLite repository path. A prepared real
tournament database is still a single portable schema-v4 file with no artifact sidecars.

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
  exclusion/withdrawn eligibility), all baseline and E5 strategies through `pair_round`,
  explicit as-of/round-0 snapshots, Swiss hard repeat caps/promotion/fallback/Fontes,
  KOTH/QOTH ranked/byes/orientation/repeat ignorance, Quartile shapes/schedules/blocks and
  atomic continuity refusals, trace persistence in audit details, manual/strategy failure
  diagnostics, invalid result rejection, no-mutation failure atomicity, replacement/default
  bye spread/provenance clearing and preservation, and typed lifecycle refusals. Registry/schema/reference tests cover all 47 entries, deterministic JSON
  schemas (including cycle-safe recursive plan schemas), policy classification, preconditions/error shapes, and reference resolution.
  Planning/dispatch tests preview every registered mutation, check no writes/clock reads,
  verify preview IDs/plans match direct execution, and exercise stale plans and query
  dispatch. Proposal tests cover typed previews, injectable proposal IDs, routine policy
  with ignored handlers, deliberate missing-handler/denial/later-approval flows, scripted
  and auto-confirm handlers with automated context, stale and stale-initial rejection,
  idempotent repeated confirmation with recorded outcomes, audit `proposal_id`/collision
  handling, and typed error/diagnostic preservation. Proposal-group tests cover sequential
  projected-state planning, generated-ID stability, mixed accepted/rejected candidates with
  preserved domain/pairing failures, aggregate policy/confirmation handlers, per-item atomic
  audit/group metadata, partial independent execution, stale and repeated-execution
  idempotency, collision-safe group details, and SQLite copy/reopen round-trips. Plan tests
  cover domain
  provenance/schedule validation and preservation, preparation preview/direct/proposal
  parity, effective-plan derivation/export, manual-tournament behavior, and schema v6
  storage/corruption behavior.
- Assistant tests cover provider protocol/scripted fake behavior, registry-derived catalog
  counts/kinds/names/schemas and fake-registry additions, every registered input contract
  JSON round-trip plus defaults/invalid-field paths/recursive plan options/discriminators,
  bounded result limits/truncation/full handles/diagnostics/error/serialization and
  injection-like data, all query/reference/proposal runtime paths without side effects,
  pending-only general-proposal behavior, immediate WESPA setup workflows, and import
  boundaries (no storage/TUI/network/SDK).
  E7.3 session tests cover grounded natural-language query turns with official artifacts,
  deterministic found/ambiguous/not-found reference clarifications without proposals,
  pending-only proposal turns with external confirmation after provider unavailability,
  multi-result sequential grouping with per-call previews/failures and idempotent external
  confirmation, same-board contradictory/duplicate claim withholding alongside unrelated
  valid boards, provider/malformed/truncated/exhausted and tool/loop/timeout bound errors
  with no writes, invalid/unknown/confirm/execute/shell/db tool rejection, injection-data
  preservation, memory-only history/context scoping/reset, domain/PairingError diagnostics,
  stale proposal/group confirmation, and full-artifact/bounded-model separation.
  E7.4 tests cover BYOK config/env loading and missing-key errors, request/response message/
  tool-definition/multiple-tool-call/finish/usage mapping, malformed JSON/arguments/shapes,
  HTTP auth/validation and transient status retries/backoff, timeout/connection errors,
  credential/header redaction, credential-free metadata, structured session provider
  errors, deterministic offline corpus/CLI/JSON/metrics, live-mode mock-transport/fake-
  provider metric aggregation and failure cases, offline default-suite isolation with an
  opt-in skipped live smoke test, and the real-SQLite E7.4 acceptance workflow (grounded
  query artifacts, pending-only single/group proposals, ambiguity/conflict clarifications,
  injection data preservation, invalid/domain/provider errors, provider-unavailable
  external confirmation with ASSISTANT attribution/proposal/group audit metadata,
  stale-proposal rejection, and copy/reopen audit state).
- Pairing tests exercise the self-contained contract, canonical serialization, validator,
  import boundary, and manual/seeded-random/round-robin, KOTH, QOTH, Swiss, and Quartile
  strategies (including all 8-15 Quartile shapes/agreed examples, fixed schedules/byes,
  hard repeat caps/refusals, fallback, ranking ties, orientation, and trace) without a
  database or application object. Tournament-plan tests cover new strategy options,
  `as_of_round`, Quartile block validation/canonical emission, and self-contained import
  boundaries. Simulation/CLI tests cover fixed vs derived seeds, regular/Fontes as-of
  snapshots, block continuation refusals, deterministic artifacts/batch, and failed-run
  diagnostics for new strategies.
- Storage tests use real temporary SQLite files and cover migration rollback, schema
  refusal, version 1, 2, and 3 to 4 migrations, persistence round trips for all round/outcome,
  pairing-provenance, prepared-plan, and schedule data, file copying, constraint and trigger enforcement,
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
- The E6 acceptance test drives public production imports against a real SQLite file
  through the proposal client: routine execution without confirmation, deliberate denial
  and later approval, auto-confirmed automated execution, preview/state-change stale
  rejection, repeated confirmation returning `already_executed` without a second
  version/audit entry, side-effect-free queries, concrete distinct error categories
  (invalid input, ambiguous/missing references, domain failure, stale/unknown proposal,
  pairing diagnostics), and persisted actor/source/`proposal_id` audit details compared
  across close/reopen. It also checks that session-scoped proposal IDs are unknown after
  restart while old plans still fail stale.
- Simulation tests cover scenario TOML/JSON parsing/validation, seed derivation, pinned
  PRNG/dummy known answers, invariant checks for valid/corrupt states, runner end-to-end
  multi-policy runs over in-memory and SQLite repositories, deterministic IDs/clock/
  proposals, plan validation failures, pairing/domain/invariant failure atomicity, and
  import boundaries (stdlib/Dornkirk only; pure modules avoid ambient randomness/IO/clock).
  Artifact/batch tests cover `artifact_json_value`, deterministic `run.json`/`report.html`
  and `batch.json`/`batch_report.html`, required evidence fields, SQLite logical equality,
  pre-prepare/partial failure safety, output/target refusal, seed-spec parsing, per-seed
  master-seed override with preserved dummy/scripted config, failure continuation with
  reproducible context, and no direct database writes.
- CLI tests cover `python -m dornkirk.cli` prepare validation/attribution/existing-target
  refusal/failure cleanup, run/simulate artifacts and failed-run exit codes, batch
  success/failure/exit codes, JSON and TOML inputs, invalid seed specs, help/usage without
  filesystem side effects, and existing-output safety.
- TUI tests cover the UI-agnostic `TournamentSession` controller on real temporary SQLite
  fixtures (create/open/refusal/cleanup, refresh/external change, disconnected assistant,
  no mutations/version/audit changes from browsing) and headless Textual pilot interaction
  (keyboard view/division/round navigation, roster/pairings/results/standings values
  matching application queries, draft/empty/multi-division/zero-round/no-division states,
  create flow validation/cleanup/success, missing/invalid/existing-file refusals, help
  overlay, simulation runner `tournament.db` opening and artifact hint). E8.2 tests add
  rapid direct score entry (draws/negative scores/highlighted-board selection), inline
  validation and domain errors preserving state/version/audit/input context, game
  correction, no-show/forfeit with spreads and spread correction, human attribution/
  proposal IDs, pending assistant single/group previews resolved names/numbers/boards/
  change details, confirm/reject with assistant attribution and `proposal_id`/`group_id`
  metadata, group partial/planning-failure and stale single/group handling with no writes,
  explicit `NONE` vs `CONFIRM` policy handling, provider/assistant disconnect with zero
  model calls, and shell/view/version refresh. E8.3 tests add controller/gateway
  conversation query artifacts and scope/history reset/close/switch behavior; provider
  failure/malformed/disconnected/BYOK missing-invalid-credential-safe statuses; injectable
  session/provider factory paths; structured artifact panel independence from prose;
  clarifications/candidates/same-board conflict and partial-valid group confirmation;
  assistant pending notifications into E8.2 review; confirm/reject with zero provider calls
  and view refresh; busy worker off-loop responsiveness and shortcut suppression while
  typing; generate/pair/start next round via assistant group then scoring; artifact opener
  valid file/directory path, missing/no-hint/headless-failure stubs; and no real browser/
  network. Import-boundary tests verify core packages never import Textual/tui, panes avoid
  SQLite/storage/assistant/SDK imports, only the dedicated gateway adapter imports E7
  assistant core (not SDK/storage/Textual), the controller runs with Textual blocked, and
  pyproject keeps Textual optional (with `uv sync --locked --extra tui` in CI).
- The E4 acceptance test drives the CLI end to end against real SQLite files: real prepare
  with schema-v4 plan provenance/effective export and copy/reopen single-file handoff; a
  multi-round, multi-division simulation with manual/random/round-robin schedules,
  odd-field byes, scripted/dummy results, orientation, provenance, standings, audit, and
  DB/JSON/HTML artifacts; same-seed reproducibility and valid batch seeds in separate
  directories with deterministic summaries; a reproducible pairing-capacity failure batch
  that continues all seeds, records seed/division/round/diagnostics, exits nonzero, and
  leaves no bypassed/malformed state; output/target safety refusal; and execution of the
  runnable example files.
- The E8 acceptance test drives the public TUI/controller and Textual pilot over real
  SQLite with a scripted provider and stub opener: open a prepared tournament and browse
  views, grounded conversational query with independent structured artifacts, direct score
  entry/correction, natural-language mutation group confirm/reject, stale proposal
  visibility/no-write handling, provider-unavailable structured/score/pending-confirm
  operation, generate/pair/start next round via assistant group then scoring, external
  artifact opener called for existing report/missing path safely, copy/reopen final state/
  audit equality, and architecture/import checks.
- The E5 acceptance test drives only public production imports against real temporary
  SQLite files: KOTH/QOTH strict ranked positions, repeated-opponent ignorance, bye-first
  and orientation rules; Swiss score groups, hard repeat-cap refusal, explicit
  repeat-increase re-pairing, promotion/fallback, and regular vs Fontes as-of snapshots in
  one event; Quartile 8-15 shapes/agreed examples, fixed three-round groups/schedules/
  byes, continuation from the block-start snapshot despite intervening results, atomic
  roster/seed/as-of/provenance refusals, and fresh block/strategy switching after three
  rounds; round-0 rating seeding/ties; deterministic replay/provenance/audit trace,
  copy/reopen equality, manual bye reassignment/provenance clearing; persisted E5
  plan/schedule/prepare/simulation/CLI evidence; example execution; and architecture/
  import-boundary plus schema-v4/no-migration assertions.
- E9 is implemented through pure printable reports, read-only WESPA player validation,
  WESPA-first registration with the start validation gate, and preflighted `.TOU` export;
  schema v5 added validation metadata and schema v6 adds fixed board assignments.
  Remaining future work is
  remote WESPA submission once an accepted API exists, hosted/web front end,
  multi-user/server auth, streaming/local-model quality, and document retrieval; these
  reuse the same application/proposal, provider-independent assistant, and deterministic
  scenario/invariant contracts without changing the engine or storing credentials/
  transcripts in tournament files.
