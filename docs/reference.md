# Dornkirk Technical Reference

This document contains the detailed API, pairing, plan/schema, assistant, simulation, TUI, and test reference. For a director-facing guide, see [README.md](../README.md). See also [architecture.md](architecture.md) and [tournament_rules.md](../tournament_rules.md).

## Implemented capabilities and limitations

The deterministic WESPA 0.1 engine (E1-E5), E6 proposal/confirmation workflow, E7
assistant/BYOK adapter, and E8 optional Textual TUI are implemented for
`RulesetRef("wespa", "0.1")`. Through the public application API, a headless stdlib CLI,
and a single SQLite tournament file, a client can:

- create a tournament, configure its ruleset, format, divisions, roster, and default
  bye/forfeit spreads during setup, then start it with locked setup configuration;
- prepare a setup-stage tournament at state version 1 directly from a validated E4.1
  tournament plan (`prepare_tournament`) with one `tournament.prepare` audit entry,
  deterministic ID allocation, persisted prepared-plan provenance/digest, and resolved
  per-division/per-round pairing-schedule defaults; query the prepared provenance and
  current effective plan/schedule via `get_tournament_plan`, and export complete plans
  as deterministic TOML for handoff;
- plan manual rounds in multiple independent divisions: draft boards with explicit board
  order and optional first-player orientation, standalone byes/forfeits, and whole-board
  or granular draft edits;
- generate draft pairings for existing draft rounds through the uniform `pair_round`
  operation using manual, seeded-random (explicit seed required), round-robin,
  King-of-the-Hill (KOTH), Queen-of-the-Hill (QOTH), regular WESPA Swiss, and fixed-group
  three-round Quartile strategies, with application-facing manual boards using domain
  `PlayerId` values, explicit per-round `as_of_round` standings snapshots (round 0 =
  pre-tournament rating seeding with ties broken by the pairing seed), deterministic
  orientation/fewest-byes bye rules, hard Swiss repeat caps with structured refusal,
  regular vs Fontes as-of draws in one event, Quartile 8-15 group shapes/schedules/byes
  with three-round block continuity and atomic refusal of roster/seed/as-of/provenance
  drift, structured failure diagnostics that preserve plan/version/audit state, and
  immutable pairing provenance containing the ruleset, strategy identifier/version, seed,
  canonical request snapshot, and persisted canonical decision trace in audit details;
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
- group independent operations into sequential proposal groups through `ProposalClient`:
  each candidate is planned against the projected target of prior accepted items,
  rejected/invalid/conflicting candidates become structured per-item failures without
  blocking valid items, and execution commits each accepted item atomically in order with
  its own version increment, audit entry, and `group_id`/item metadata (partial independent
  semantics, no group rollback or silent replanning);
- expose registry-derived assistant tools through `dornkirk.assistant`: 47 registered
  operations generate 6 read-only `query_<operation>` and 24 pending-only
  `propose_<operation>` tools plus five deterministic reference/display tools and 18
  immediate workflows (`add_player_with_wespa`, `verify_player_with_wespa`,
  `start_tournament`, `create_round`, `pair_round`, `record_game_result`,
  `record_no_show`, `set_draft_round`, `add_draft_board`, `remove_draft_board`,
  `set_draft_board_players`, `set_draft_board_number`, `set_draft_board_first_player`,
  `add_draft_standalone_outcome`, `remove_draft_standalone_outcome`,
  `assign_player_board`, `clear_player_board`, `write_html_artifacts`). The
  model-facing proposal tools for
  `add_player`, `apply_wespa_player_record`, `start_tournament`, `create_round`,
  `pair_round`, `record_game_result`, `record_no_show`, the eight draft-board/round
  operations, and the two fixed-board operations are deliberately hidden. New results,
  pairings, draft edits, fixed-board assignments, and no-argument
  operator-authorized split report output execute immediately without approval;
  corrections remain approval-gated. Tool schemas use
  schema/type-driven JSON decoding into frozen E6 input contracts, discriminator/context
  handling for pairing and E4 plan option unions, bounded deterministic JSON results with
  explicit truncation metadata and retrievable full results, and an offline scripted/fake
  provider. No general confirm/execute, raw SQL, shell, arbitrary filesystem, or
  provider-SDK tool is exposed; the immediate workflows are the only direct assistant
  mutations and use the shared application boundaries (setup registration uses the
  read-only injected WESPA directory adapter; HTML report output uses the injected
  operator-authorized report writer);
- run grounded assistant sessions through `dornkirk.assistant`: `AssistantSession` binds
  the shared `TournamentService`/`ProposalClient`, E7.2 tool runtime, fake/scripted or
  caller-supplied provider, and assistant-attributed context in a bounded non-streaming
  turn loop with memory-only conversation history and configurable tournament/division/
  round scoping. An optional injected `HtmlReportWriter` enables the no-argument immediate
  `write_html_artifacts` workflow to write the split report pages into one authorized
  directory, overwriting matching generated files and returning the index/file list without
  changing tournament state or audit history; when no writer is injected the tool returns
  a clear configuration error. It returns structured `AssistantTurnResult` artifacts (prose separately
  from full query/engine results and bounded model messages), deterministic reference
  clarifications/candidates, pending proposal/group IDs+previews, same-board conflict
  clarifications, and typed provider/tool/bound errors. Multiple proposal calls in one
  model turn become one E7.1 sequential group; contradictory or invalid entries are
  withheld/reported without blocking unrelated valid items; general confirmation/execution
  remains external via `ProposalClient` and never requires another model call. The
  immediate workflows (WESPA-first setup add/verify, non-destructive start, create/pair
  round, draft edits, fixed board assignments, first-time result/no-show recording, and
  split HTML report output) execute with assistant attribution/operator authorization and
  return completed results instead of pending proposals. `pair_round` auto-creates missing
  draft rounds; pairing only requested rounds leaves other planned rounds unpaired.
  Correction operations remain pending approval;
- connect a BYOK hosted OpenAI-compatible model (including DeepSeek) through
  `dornkirk.assistant.openai_compatible` using only the standard library HTTP/JSON client
  (no mandatory provider SDK). `OpenAICompatibleConfig` / `OpenAICompatibleProvider` map
  E7 messages, tool definitions, assistant `tool_calls`, tool results, finish reasons, and
  usage to/from non-streaming `/chat/completions`; support configurable base URL or exact
  chat-completions URL, model, API key, timeout, bounded retries/backoff, injectable HTTP
  transport/sleep for offline tests, and credential-free metadata. HTTP/network/timeout/
  malformed-response/tool-argument failures become bounded typed `ProviderError` values
  surfaced structurally by the session; Authorization headers/API keys are redacted from
  reprs and errors and never enter the tournament database, audit, artifacts, or logs;
- run a deterministic offline assistant evaluation corpus through
  `python -m dornkirk.assistant.evaluate` (scripted providers, no network/API key) and an
  explicit opt-in `--live` mode through the BYOK adapter. Scenarios cover grounded
  standings queries, result proposals, partial-valid multi-result ambiguity/conflict,
  pairing proposals, unsupported/unauthorized requests, invalid tool arguments, stale
  proposal/group contexts, engine/provider failures, and prompt injection through player/
  division data. The structured JSON summary reports scenario pass/fail, checks,
  proposal/clarification accuracy, tool-error counts, and unintended-mutation count/rate
  (verified against tournament version/audit/clock state after general assistant turns;
  must stay zero because the model cannot confirm general proposals; WESPA setup
  workflows are tested separately as intentional immediate mutations);
- launch the optional Textual TUI shell (`dornkirk[tui]`, `python -m dornkirk.tui`) to
  open an existing tournament `.db`, create a basic tournament through public application
  APIs (with WESPA-first roster checks when the launcher's directory client is active),
  browse keyboard-first Roster, Pairings, Results, and Standings views by division
  and round with direct engine values, choose among 2–5 WESPA candidates during create
  setup, and use the fast score-entry flow (`e`/`s`) for
  record/correct/no-show/spread-correction results that commit immediately for routine
  `NONE` operations through the shared human-attributed `ProposalClient`; review pending
  assistant/human single proposals and E7.1 groups (`v`) with faithful resolved/change
  previews, per-item group results/failures, explicit confirm/reject, stale/offline
  behavior, and no extra model call. Focus the conversation pane (`c`), send natural-
  language requests with Enter, and view assistant prose in the full-width chat (user
  messages in blue) with full grounded engine query artifacts/results,
  clarifications/candidates/conflicts, structured errors, and pending
  proposal/group notifications/links in the hidden debug view (`d`); assistant-created pending work appears
  in the same Pending Review screen and is confirmed/rejected through the shared client
  without another model call. The default CLI binds a BYOK OpenAI-compatible provider from
  the E7.4 environment loader when configured and otherwise stays explicitly disconnected
  with a clear status; structured views, score entry, pending review, and artifact opening
  all work offline/provider-unavailable. Conversation history is memory-only and reset
  per opened/closed/switched tournament; keys/transcripts never enter the DB/artifacts/
  repo. Open a configured `--artifacts` HTML file, generated report directory
  (`index.html`), or simulation/batch run directory (`report.html`/`batch_report.html`)
  externally with `b`/the visible button through an injectable/patchable system-browser
  opener boundary, with clear no-hint/missing/headless messages and no in-terminal HTML
  viewer. Authorize assistant HTML report output with `--artifact-dir DIR` or
  `DORNKIRK_ARTIFACT_DIR` (explicit flag wins); the immediate `write_html_artifacts`
  workflow overwrites matching generated files inside that directory and updates the TUI
  artifact hint to `index.html`. Textual is installed only through the optional
  `tui` extra (and dev dependency group), never imported by engine/application/simulation/
  assistant/cli modules, widgets/panes never access SQLite or assistant SDKs directly, and
  generated artifacts stay separate from tournament DB/TUI data paths;
- close, copy, and reopen the SQLite tournament file without losing tournament state,
  pairing provenance, standings inputs, or audit history;
- run the E4 deterministic simulation lab over any valid plan/scenario: `SimulationRunner`
  drives only normal E6 proposals with deterministic IDs/clock/proposal IDs and automated
  attribution, scripted overrides, seeded dummy results, and reusable invariant checks;
- generate deterministic artifacts for one run into a fresh output directory: portable
  `tournament.db` (produced by the runner), versioned `run.json`, and a self-contained
  `report.html` with inline CSS and escaped text; run a seed list/range in batch mode with
  per-seed directories, `batch.json`, `batch_report.html`, continued execution after
  failures, and reproducible structured failure locations;
- drive all of this headlessly with `python -m dornkirk.cli` (`prepare`, `run`/`simulate`,
  `batch`, `reports`, `wespa-search`, `wespa-verify`, `wespa-confirm-new`, `export-tou`)
  using only the standard library and installed package code;
- generate deterministic printable pairings, standings, and scorecards from an official
  tournament snapshot; validate players against the public WESPA player API with durable
  source/time/digest provenance; and export preflighted WESPA `.TOU` files for email
  submission (no API upload).

Remaining limitations:

- E5 pairing implements the documented supported `tsh 3.340`-style profile for manual,
  seeded-random, round-robin, KOTH, QOTH, regular Swiss, and fixed-group Quartile within
  `wespa 0.1`. Rounds must still be created explicitly before pairing; Dornkirk never
  re-pairs automatically after withdrawals, corrections, repairs, or other event-day
  changes. Deliberate deviations and limitations from `tsh 3.340` are documented in
  [tournament_rules.md](../tournament_rules.md) and include: Dornkirk's typed
  application/plan/CLI control plane is not `tsh` command syntax; round-robin variants
  are deferred; no `swiss_order`/`top_down_swiss`; no Chew pairing; Fontes is regular
  Swiss from an explicit earlier `as_of_round` only (no Chew/Fontes scheduling
  automation); no automatic repeat repair or automatic `allowed_repeats` increase (a new
  explicit `pair_round` with a higher cap is required); KOTH/QOTH ignore repeat history
  completely; Quartile requires at least 8 eligible players, never silently regroups, and
  refuses roster/as-of/seed/provenance drift mid-block; manual bye reassignment or other
  direct draft edits clear provenance; the pairing trace is persisted in audit details
  JSON (not a new schema table); schedule `as_of_round` metadata uses the existing
  `pairing_schedule.options_json` `$dornkirk_schedule_policy` wrapper (carried forward
  into schema v6); Swiss score groups use points in half-point units; QOTH pairs an
  even two-player tail after full blocks; and ranking strategies require an explicit
  integer seed at runtime (the application applies the documented as-of default, round 1
  → round 0, and plan simulation derives/reuses block seeds when no fixed plan seed is
  given).
- WESPA interchange/reporting (E9) is implemented locally: deterministic printable HTML
  reports; read-only WESPA player lookup with durable validation provenance; WESPA-first
  setup registration (unique exact/partial matches verified automatically, 2–5 matches
  offered as choices, unresolved/outage players unverified) with a start gate requiring every player to be verified or
  explicitly confirmed new/unrated; explicit confirmed-new handling; and preflighted
  `.TOU` export. WESPA does not currently
  accept API submissions, so Dornkirk produces files for email and does not upload or
  record remote receipt. Simulation inspection HTML remains a test-lab artifact, not a
  final report. The optional Textual TUI shell (E8.1-E8.3) is implemented: open/create,
  structured browsing, fast score entry/correction/no-show, conversation pane over E7
  `AssistantSession` with grounded structured artifacts, pending proposal/group
  review/confirm/reject without a model call, external artifact opening, and
  offline/provider-unavailable operation. E7.1-E7.4 are implemented: sequential groups,
  registry-derived tools with bounded results/JSON decoding, the grounded
  `AssistantSession` turn loop with scripted or provider-supplied models, and the stdlib
  BYOK OpenAI-compatible/DeepSeek adapter plus offline/live evaluation harness. General
  proposals still require external confirmation via the shared `ProposalClient`; only the
  explicit immediate workflows (WESPA setup add/verify, non-destructive start, create/pair
  round, draft-board/round edits, fixed-board assignment/clear, new result/no-show
  recording, and operator-authorized split HTML report output) execute immediately.
- Assistant hosted-provider support is non-streaming only and does not claim offline/local
  model quality or availability; no retrieval over manuals/documents, web front end,
  multi-user/server auth, streaming responses, hosted artifact service, or autonomous
  confirmation is implemented. Live evaluation calls are manual/opt-in and never run in CI;
  no live transcript or API key is stored in the repository or tournament file, and
  conversation history is memory-only (TUI conversation history resets on open/close/
  tournament switch). The adapter sends the system instructions, tournament scope
  identifiers, conversation messages, and bounded tool-result data (which can include
  names/standings) to the configured endpoint, so operators choose a provider/privacy
  policy appropriate for their tournament data.
- The E4 simulation lab is test-only: `prepare` is the real-life setup step and its plan
  provenance/schedule live in the real tournament database, while simulation scenarios
  (master seed, dummy options, scripted overrides) are never persisted as real tournament
  semantics. Simulation results enter a run database only through normal application
  operations and audit entries; the real tournament database has no simulation-recipe
  tables.
- Fixed `seeded_random` plan seeds are accepted as arbitrary Python integers by the pairing
  PRNG, but persisted round provenance stores the seed in SQLite as a signed 64-bit
  integer. Derived simulation pairing seeds are masked to 63 bits (safe), and fixed plan
  seeds used in run artifacts should be kept within `-2**63..2**63 - 1`.
- Ratings are not calculated, persisted as results, or submitted to WESPA; roster ratings
  are informational only. Prize rankings are not implemented, and standings are derived
  on demand rather than stored.
- `wespa 0.1` is the only registered scoring/standings profile. Other ruleset references
  may be stored on a tournament during setup but cannot produce standings.
- A tournament file is managed by one repository/service writer at a time. Simulation
  artifacts use one fresh output directory per run; existing non-empty paths are refused.

### Textual TUI shell, conversation, score entry, pending review, and artifacts (E8.1-E8.3)

Textual is an optional dependency (`dornkirk[tui]`); core engine/application/storage/
simulation/assistant/CLI code and tests work without it. Install the extra and launch the
keyboard-first shell against an existing tournament database (including a simulation
runner output `tournament.db`) or start the create-new flow. Structured browsing, score
entry, pending review, and artifact opening need no provider or API key:

```sh
uv sync --extra tui
# Open an existing tournament file (or open the launcher with no path):
uv run --extra tui python -m dornkirk.tui /tmp/dornkirk-e4/run/tournament.db
# Start on the create screen (optional path prefills the target):
uv run --extra tui python -m dornkirk.tui --new /tmp/new-tournament.db
# Enable external artifact opening for an HTML file or run directory:
uv run --extra tui python -m dornkirk.tui /tmp/dornkirk-e4/run/tournament.db \
  --artifacts /tmp/dornkirk-e4/run
# Authorize the assistant to write HTML reports into a directory:
uv run --extra tui python -m dornkirk.tui /tmp/dornkirk-e4/run/tournament.db \
  --artifact-dir /tmp/dornkirk-e4/reports
```

To enable the conversation pane with a BYOK OpenAI-compatible/DeepSeek model, export the
same E7.4 environment variables outside the repository (see the BYOK section below); the
default CLI loads them through `load_openai_compatible_config`, shares the opened
tournament `TournamentService`/`ProposalClient` with `AssistantSession`, and binds an
assistant `ChangeSource.ASSISTANT` context scoped to the current division/round. Missing or
invalid configuration keeps the assistant explicitly disconnected with a clear status
instead of crashing:

```sh
export DORNKIRK_LLM_BASE_URL="https://api.deepseek.com"
export DORNKIRK_LLM_MODEL="deepseek-chat"
export DORNKIRK_LLM_API_KEY="<your-api-key>"
uv run --extra tui python -m dornkirk.tui /tmp/dornkirk-e4/run/tournament.db \
  --artifacts /tmp/dornkirk-e4/run
```

The shell header shows the tournament name/status/state version/ruleset, file path,
current division, planned rounds, current round status, and artifact path/status. Views
and keys:

| Key | Action |
|---|---|
| `1` / `2` / `3` / `4` | Roster / Pairings / Results / Standings |
| `[` / `]` | Previous / next division |
| `p` / `n` | Previous / next round |
| `e` or `s` | Open score entry for the selected round (Pairings starts on the highlighted board) |
| `v` | Open pending proposal/group review |
| `c` | Focus the conversation input (Enter sends; available only when connected) |
| `Esc` | Leave default chat mode for HUD/command keys |
| `m` | Open the command menu for non-chat actions |
| `b` | Open the configured artifact path externally in the system browser/handler |
| `r` | Refresh from the current service snapshot (reports updated/no changes) |
| `?` or `h` | Help overlay (`Escape` or `?` closes) |
| `o` | Close the open tournament and return to open/create |
| `q` | Quit (repository closes cleanly) |

Single-key global shortcuts (`1`–`4`, `r`, `e`, `s`, `v`, `p`, `n`, `b`, `q`, etc.) are
ignored while typing in any input field; the TUI starts in chat mode with the input focused
when the assistant is connected, `Escape` leaves chat for HUD/command keys, and `m` opens
the command menu;
to the structured view, and `Ctrl+Q` always quits. Completion of a pending review returns
focus to the shell view.

- **Open existing:** the launcher accepts a tournament `.db` path; missing, directory,
  invalid/non-Dornkirk, empty, or newer-schema files show a clear error and never modify
  the file. A valid simulation artifact directory needs no `run.json`/`report.html`:
  opening its `tournament.db` works directly. `--artifacts PATH` is a separate display/open
  hint (an HTML file or a run directory containing `report.html`, with
  `batch_report.html` fallback) and never adds artifact data to the tournament database
  or TUI data path.
- **Create new:** Ctrl+S submits the create form (or use the button); Escape goes back.
  Fields cover database path, tournament name, ruleset identifier/version (default
  `wespa`/`0.1`), planned rounds, default bye/forfeit spreads, division name, and optional
  player lines formatted `Name | rating | country | wespa_id` (only `Name` is required).
  Creation goes through public `TournamentService` APIs with human attribution, refuses
  existing paths/symlinks and missing parents, and removes a newly created file (and
  sidecars) if a later setup operation fails.
- **Views:** Roster, Pairings (boards/player numbers/names/first-player orientation,
  outcomes/status, standalone byes/forfeits, and pairing provenance strategy/version/seed
  when present), Results (all rounds with status/progress/outcomes), and Standings (rules
  query rows: rank/player/points/W/D/L/byes/forfeits/games/spread) render structured
  engine/application data directly with no recomputation. Draft, empty, multiple-division,
  zero-round, no-division, and unsupported-standings-profile states show explicit messages.
  Browsing and navigation are read-only (no state version or audit change); `r` refreshes
  after external/service changes. Selection/focus is preserved across refresh when
  possible.
- **Fast score entry (`e`/`s`):** opens a modal flow on the next unresolved board
  (or the highlighted Pairings board) without requiring conversation/assistant. Score
  fields accept draws (`0-0`) and negative scores; `Enter` submits and advances to the
  next unresolved board while keeping the flow open, `Tab` moves between fields,
  `F2`/`F3` (or `PgUp`/`PgDn`) change board, `Ctrl+N` toggles no-show/bye-forfeit entry
  (absent player `1`/`2` plus optional bye/forfeit spreads), `Ctrl+G` returns to game or
  correction entry, and `Esc` closes back to structured views. Resolved game boards open
  in correction mode with current scores prefilled; recorded bye/forfeit boards let you
  correct spreads. New game/no-show recording operations are `ConfirmationPolicy.NONE`
  and execute immediately through the shared `ProposalClient` with human attribution
  (`tui-director` / `Tournament Director`, `ChangeSource.HUMAN`), appending `proposal_id`
  and refreshing session/shell state/version/views. Corrections are `CONFIRM`: they leave
  a pending proposal and show a pending-review message instead of committing directly.
  Inline validation/domain errors keep the inputs and screen context and never partially
  write state/version/audit history.
  Non-`NONE` direct operations are not auto-approved: they surface a clear message and
  leave the proposal pending for the explicit review flow.
- **Conversation dock (default chat mode; `c`, Enter; `d` debug):** a full-width dock at
  the bottom of the shell shows status, a full-width scrollable transcript with user
  messages in blue and automatic scroll-to-bottom, progress/busy text, the global status
  line, and a full-width single-line input at the bottom. The shell starts with chat
  input focused when the assistant is connected; `Esc` leaves chat for HUD/command keys,
  `c` returns, and `m` opens the command menu. Tool-call/structured-result details are
  hidden by default in the Assistant debug overlay (`d`, the Debug button, or command
  key; `Esc` closes it). The structured browser/HUD remains above it. Assistant actions
  and confirmed pending work focus the affected HUD view/division/round (roster,
  pairings/round/board, results, or standings); display-only requests use `focus_hud` or
  grounded queries and change no tournament data while preserving chat focus. When
  approval-gated work is pending, the chat displays an explicit approval notice and the
  operator can reply `approve`/`reject` (or `approve N`/`reject N` for multiple items),
  or `approve all`/`reject all` to process the entire pending package as one sequential
  package without another model call; Pending Review `v` remains available and `a`/`z`
  confirm/reject all pending items. Enter
  submits without
  blocking the UI event loop (the provider/tool turn runs in a worker thread while the
  event loop can still browse/update progress). Assistant prose appears in the chat; the
  debug view holds full engine query-result JSON (official standings/tables/numbers),
  clarification candidates and same-board conflict claims, structured errors, and
  pending proposal/group cards/IDs with a `v` review link. Conversation history is
  memory-only and scoped to the
  current opened tournament; opening/closing/switching resets the bound `AssistantSession`
  and history, and `TournamentSession.reset_conversation()` clears memory only. General
  assistant mutations remain pending through the shared `ProposalClient` until
  explicit operator confirmation; chat `/approve`-style replies use the same
  confirmation path with no model call. The immediate workflows are the deliberate
  exception: setup add/verify, non-destructive start_tournament, create_round/pair_round,
  draft board/round edits, fixed board assign/clear, new
  `record_game_result`/`record_no_show`, and `write_html_artifacts` execute immediately
  with assistant attribution/operator authorization (setup adds unverified on outage/ambiguity so the start gate remains
  authoritative; pair_round auto-creates missing rounds). Corrections to already-entered
  results use CONFIRM and explicitly ask for approval. No general confirm/execute tool is
  exposed. Provider
  failures/malformed responses appear gracefully as structured errors; while
  unavailable, structured browsing, score entry, pending confirm/reject, and artifact
  opening continue to work.
- **Pending proposals/groups (`v`):** lists pending single proposals and E7.1 sequential
  groups created via the shared `ProposalClient` (including conversation/assistant-
  attributed work); executed/rejected items are removed. The preview shows operation/
  description, actor and source (`human`/`assistant`/`automated`), confirmation policy,
  base/target state versions, resolved division/round/board/player/score/spread details,
  arguments, planned change details, group item statuses/resolved details, and structured
  failures/clarifications/diagnostics including stale reasons. `c` (or Confirm button)
  explicitly confirms the selected item: `NONE` executes directly, `CONFIRM` passes an
  approving handler to `ProposalClient`, and groups execute accepted items in order with
  per-item executed/already-executed/stale/failed results and planning-failure details;
  partial success is reported accurately. `x` (Reject) dismisses the proposal/group with no
  state, version, or audit change. Stale single/group confirmation attempts return/show
  clear stale results and apply nothing; rejected items are removed only from the TUI
  pending view. Assistant-created confirmations retain assistant actor/source and
  `proposal_id`/`group_id` audit metadata; no model/provider call is made, so pending
  review and newly generated rounds continue to work with `DisconnectedAssistant`/provider
  unavailable. `r` refreshes the snapshot and pending list, and shell views/status/version
  update after confirmations. `TournamentSession` exposes testable controller methods
  (`send_conversation_message`, `reset_conversation`, `conversation_turns`, `apply_hud_focus`,
  `open_artifact`,
  `set_artifact_hint`, `record_score`, `correct_score`, `record_no_show`,
  `correct_no_show_spread`, `score_entry_view`, `next_unresolved_board`, `pending_reviews`,
  `confirm_pending_proposal`/`reject_pending_proposal`,
  `confirm_pending_group`/`reject_pending_group`) without Textual.
- **Assistant boundary and BYOK:** `tui/assistant.py` provides the provider-independent
  `AssistantSessionGateway` adapter (injectable provider/provider factory/session factory)
  that binds the shared service/client + assistant context/scope to a fresh E7
  `AssistantSession` and converts turns to framework-independent conversation data.
  `DisconnectedAssistant` is the explicit unavailable gateway used by default library/app
  construction; the CLI launcher constructs `build_default_assistant_gateway()` from the
  E7.4 env loader. Keys, headers, and transcripts are never stored in the tournament DB,
  artifacts, audit, or repository; `public_metadata`/status text contain only
  credential-free provider/model identifiers. Panes/widgets call only `TournamentSession`
  (never SQLite/SQL or assistant SDKs); Textual is optional and future web clients can
  reuse the same application/proposal/assistant contracts.
- **Artifact opening (`b` / button):** resolves the configured `--artifacts`/session hint
  (HTML file or directory with `report.html`, then `batch_report.html`, then `index.html`)
  and opens it externally through the injectable `artifact_opener` boundary (default
  `webbrowser.open` with a file URI); tests always stub the opener and never launch a real
  browser. `write_html_artifacts` requires an operator-authorized directory supplied by
  `--artifact-dir` or `DORNKIRK_ARTIFACT_DIR` (flag wins), overwrites only generated report
  files there, and updates the session hint to the new `index.html`. Missing hint, missing
  path, directory without a report, unconfigured writer, non-directory target, permission
  error, opener returning false, or opener/headless exceptions show clear status/structured
  messages; no in-terminal HTML viewer is required and simulation artifact generation has no
  TUI dependency.

Run the deterministic assistant evaluation corpus (offline, scripted providers, no API key
or network) and print the structured JSON summary:

```sh
uv run python -m dornkirk.assistant.evaluate
uv run python -m dornkirk.assistant.evaluate --scenario grounded_standings_query
uv run python -m dornkirk.assistant.evaluate --list
```

The command exits 0 only when every scenario passes with zero unintended mutations; it
reports `proposal_accuracy`, `clarification_accuracy`, `tool_errors`,
`structured_errors`, `unintended_mutations`, and `unintended_mutation_rate`.

### BYOK OpenAI-compatible / DeepSeek configuration

The hosted adapter is credential-free in source and uses only Python's standard library
(`urllib` + `json`), with no SDK dependency. Configure it through environment variables
outside the repository (never commit a key or put it in tournament databases/config files):

```sh
# DeepSeek example (use your own key from your shell/secret store; never commit it)
export DORNKIRK_LLM_BASE_URL="https://api.deepseek.com"
export DORNKIRK_LLM_MODEL="deepseek-chat"
export DORNKIRK_LLM_API_KEY="<your-deepseek-api-key>"
# Optional overrides:
# export DORNKIRK_LLM_CHAT_COMPLETIONS_URL="https://api.deepseek.com/chat/completions"
# export DORNKIRK_LLM_TIMEOUT_SECONDS="60"
# export DORNKIRK_LLM_MAX_RETRIES="2"
# export DORNKIRK_LLM_RETRY_BACKOFF_SECONDS="0.5"
# export DORNKIRK_LLM_MAX_RETRY_BACKOFF_SECONDS="8"
# export DORNKIRK_LLM_MAX_ITERATIONS="16"
# export DORNKIRK_LLM_MAX_TOOL_CALLS_PER_ITERATION="32"
# export DORNKIRK_LLM_MAX_TOOL_CALLS="64"
```

For another OpenAI-compatible endpoint set `DORNKIRK_LLM_BASE_URL` (for example a gateway
`.../v1`, with `chat_completions_url`/`DORNKIRK_LLM_CHAT_COMPLETIONS_URL` if `/chat/completions`
is not under that base) and the provider's model name. `OpenAICompatibleConfig` can also be
constructed directly with `base_url`, `model`, `api_key`, optional `chat_completions_url`,
`timeout_seconds`, `max_retries`, `retry_backoff_seconds`, and
`max_retry_backoff_seconds`; `OpenAICompatibleProvider(config, transport=...,
sleep=...)` accepts an injectable `HttpTransport` and sleep function so normal tests make
no network calls. Required env vars are `DORNKIRK_LLM_BASE_URL`, `DORNKIRK_LLM_MODEL`, and
`DORNKIRK_LLM_API_KEY`; missing/invalid values raise a credential-safe
`ProviderConfigurationError` naming only the variable.

Optional live evaluation is manual/opt-in and uses the same env configuration (never run
in CI; no key is needed for the default test suite):

```sh
uv run python -m dornkirk.assistant.evaluate --live
# or one scenario:
uv run python -m dornkirk.assistant.evaluate --live --scenario natural_language_result_proposal
```

The TUI launcher uses the same environment configuration for its default conversation
gateway; without it the assistant stays disconnected while structured views/score entry/
pending review/artifact opening remain available. The emitted JSON identifies only the
provider, model, and sanitized base/endpoint URL (never the key). Live mode runs applicable
corpus prompts against the chosen model and
checks outcomes flexibly (grounded queries/no mutation, expected proposal operations and
resolved arguments, clarification/no invalid proposal for ambiguity/conflict, no forbidden
tools or mutations for injection attempts), reporting total/passed scenarios, proposal
accuracy, tool errors, clarification accuracy, and unintended-mutation count/rate. The
model never confirms its proposals; external operator confirmation still uses the shared
`ProposalClient` after the session ends.

Generated `*.db` tournament files and artifact output directories (`artifacts/`,
`.dornkirk/`) are ignored and must not be committed.

## WESPA interchange and reporting (E9)

### Deterministic reports

`dornkirk.reporting` is a pure presentation package: immutable report models and
self-contained HTML renderers with inline CSS, escaping, deterministic ordering, and print
rules. `dornkirk.application.reporting.build_report_bundle(tournament)` builds the view
models from one immutable tournament snapshot and official rules-profile standings;
renderers never recalculate standings. `write_tournament_reports(tournament, output)` writes split pages:
`index.html`, `pairings-<division>-<round>.html` (zero-padded round),
`standings-<division>.html`, and `scorecard-<division>-<player>.html`. Lowercase ASCII
slugs strip accents and punctuation; collisions and empty slugs receive stable numeric
suffixes. `index.html` is rebuilt with links to all current pages. Writes are staged and
atomically replace matching generated files while preserving unrelated files.
`python -m dornkirk.cli reports DATABASE --output DIR` does this read-only for a real
SQLite file; it accepts existing directories and overwrites matching report files (including
`index.html`, so newly created round/player links are included), while non-directory output
paths fail clearly. `HtmlReportWriter` confines assistant output to one resolved,
operator-authorized directory. Pairing sheets cover every division,
round, board, first-player orientation, bye/forfeit, and current result; standings show
official rank, points, spread, W/D/L, byes, forfeits, and games; scorecards show each
player's rounds, opponents, results, scores, rating/country/WESPA id/validation status.
Reports write no database state and need no network or LLM.

### WESPA player validation

`dornkirk.wespa` provides the read-only `WespaApiClient` over the public WESPA directory
(`/players.php?search=...` for candidate search, `/v2/player/{id}` for exact lookup),
returning immutable `WespaPlayerRecord` values (`player_id`, canonical name, country,
rating, source URL) with a deterministic SHA-256 snapshot digest. Network access is
injectable; errors are typed; no credentials or write endpoints are used. Search sorts
candidates but never chooses one. `python -m dornkirk.cli wespa-search NAME` prints
candidates.

Player details carry a durable `WespaValidation` with three states: `unverified`,
`verified` (requires WESPA id plus source URL, timezone-aware retrieval time, and digest),
and `confirmed_new` (explicit operator confirmation that no WESPA record exists; requires
empty WESPA id). Import via `service.apply_wespa_player_record(player_id, record, context,
retrieved_at)` / `wespa-verify` replaces canonical name/country/rating/id during setup;
`service.mark_player_new_unrated(player_id, context)` / `wespa-confirm-new` records the
explicit new-player decision. Both are registered mutations with audited validation
metadata. Schema version 5 adds player validation columns and consistency triggers,
and schema version 6 adds fixed player board assignments; opening a v4 or v5 file
migrates transactionally. `.TOU` export requires every player to be
verified or confirmed new.

### WESPA-first setup registration and start gate

`dornkirk.application.registration` coordinates the read-only WESPA directory with the
deterministic application operations. The TUI create screen and the two assistant setup
workflows share it:

- resolve an explicit WESPA id by exact lookup, or search by name and import only a
  unique exact canonical-name match or a unique partial-name match (fetching
  `/v2/player/{id}` and recording verified provenance);
- if 2–5 exact or partial candidates match, return them as ordered choices and never
  guess; the create screen shows a candidate chooser (select, leave unverified, or
  cancel) and the assistant presents the choices for the operator to pick. More than 5
  matches reports too many and asks for a more specific name or WESPA id;
- add the player unverified when the directory is unavailable, no match exists,
  candidates are ambiguous and left unresolved, or more than 5 match; any manually
  supplied fields are preserved as placeholders;
- for bulk creation, stop issuing WESPA requests after the first outage and mark the
  remaining players unverified so setup still completes without repeated timeouts;
- add verified players atomically through the registered `add_wespa_player` mutation
  (`player.add_verified` audit) rather than add-then-verify.

`service.add_player` remains the low-level deterministic API and callers can still create
unverified players directly; the WESPA-first path is the default for TUI/assistant setup.
Assistant tools `add_player_with_wespa` and `verify_player_with_wespa` execute immediately
during setup with assistant attribution and create no pending proposal. The model-facing
`propose_add_player`, `propose_apply_wespa_player_record`, `propose_start_tournament`,
`propose_create_round`, `propose_pair_round`, `propose_record_game_result`,
`propose_record_no_show`, the eight `propose_*` draft-board/round operations, and
`propose_assign_player_board`/`propose_clear_player_board` tools are hidden;
start/create/pair/draft-edit/fixed-board/new-result workflows execute immediately without
Pending Review, pair_round creates missing draft rounds, and changing an existing result
requires approval. Explicit
new-player confirmation still uses the registered `mark_player_new_unrated` operation and
remains a pending proposal in the assistant flow.

Setup → in-progress is gated by `Tournament.start_issues()`: every player must be
`verified` or `confirmed_new`, and the error lists each unverified player/division with
the required action. This adds no schema version. Existing in-progress/completed files
that already contain unverified players still load and operate; `.TOU` export may still
refuse them. Simulation rosters are synthetic and explicitly confirmed new via
`mark_player_new_unrated` before the simulation start gate.

### `.TOU` submission files

`dornkirk.wespa.build_tou_export(tournament, event_date=...)` preflights and renders one
`<DIVISION>.TOU` per division without writing; `write_tou_export(bundle, directory)` writes
only after all divisions pass. The file uses `*Mdd.mm.yyyy Tournament`, `*DIVISION`, the
padded `0` line, player rows, and `*** END OF FILE ***`. Rows are round-indexed and every
player has one cell per submitted round. Actual games encode the opponent number with a
leading `+` when that player had first turn and score plus `2000` for a win or `1000` for
a draw; byes encode own number and `2000 + recorded bye spread`; forfeits encode own number
and literal `0000`. A withdrawn player's missing rounds are padded with own number and
`0000`, preserving earlier results. Make-up games fill their original round's cell
regardless of when entered. Preflight rejects unverified players, non-completed rounds,
unresolved active players, duplicate/colliding division labels, and missing players or
rounds; no partial files are written. `python -m dornkirk.cli export-tou DATABASE --date
DD.MM.YYYY --output DIR` is the headless path. WESPA submission remains email only.

## Fixed player board assignments

Players may carry an optional positive `fixed_board_number`, unique among active players
within a division. `assign_player_board` and `clear_player_board` are audited
`ConfirmationPolicy.NONE` operations available during setup and in progress, and the
assistant exposes them as immediate workflows. Pairing reserves every active assigned
board, places a single assigned player on that board, and fills unassigned games from the
smallest unreserved positive board numbers. When two assigned players meet, the second
player's assigned board is the default and their other assigned board is recorded as the
alternative in pairing audit details; before the round starts, changing that draft
board's number to either assigned number is allowed and clears draft provenance as a
normal direct draft edit. Assigning or clearing a board reflows future draft rounds
(including preserving an already-valid two-assigned-player choice) without rewriting
started or completed rounds. Manual draft board additions, player replacements, and number
changes validate the same assignment/reservation rules. Schema v6 adds the nullable
`players.fixed_board_number` column and a partial unique index on active assignments.
Roster, scorecard reports, and assistant HUD focus show the assignment.

## Headless usage

Tournament files are SQLite databases with a `.db` extension and schema version 6.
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
    service.mark_player_new_unrated(alice, context=human)
    service.mark_player_new_unrated(bob, context=human)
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

`pair_round` accepts the same typed call path for every supported strategy:

- `MANUAL_STRATEGY` with `ManualOptions(boards=(ManualBoard(players, first_player_id), ...),
  byes=(...))`, using domain `PlayerId` values;
- `SEEDED_RANDOM_STRATEGY` with `SeededRandomOptions()` and an explicit integer `seed`;
- `ROUND_ROBIN_STRATEGY` with `RoundRobinOptions()`;
- `KING_OF_THE_HILL_STRATEGY`, `QUEEN_OF_THE_HILL_STRATEGY`, `SWISS_STRATEGY`, and
  `QUARTILE_STRATEGY` with their typed options (`KingOfTheHillOptions`,
  `QueenOfTheHillOptions`, `SwissOptions(allowed_repeats=...)`,
  `QuartileOptions(block_start_round=...)`) and an explicit integer `seed`.

Ranking-based strategies project an explicit `as_of_round` standings snapshot
(`0 <= as_of_round < round_number`, defaulting to `round_number - 1`, so round 1 seeds
from round 0 ratings). Positive as-of rounds must reference a started or completed
non-draft round; later rounds and drafts are excluded, `as_of_round = 0` includes no
results/history and ranks by rating with ties sharing rank, and `previous_opponents` is a
multiset with last-round opponents from the as-of round. Each strategy uses the same
`StrategyRef` constants and options types exported from `dornkirk.application`. Accepted
draws persist the validated plan and `PairingProvenance` (ruleset, strategy
identifier/version, optional seed, canonical input snapshot including as-of round) in one
version increment and audit entry (`round.pair`), whose details include the as-of round and
deterministic canonical trace text. Generated byes become standalone byes using the
tournament's `default_bye_spread`, and directors can reassign a bye with the existing draft
board/standalone operations; ineligible or unpaired players are not added. Direct manual
draft edits clear provenance; lifecycle and result/event-day operations preserve it.

Pairing failures, invalid options, as-of snapshots, or seeds, unsupported strategies, and
invalid strategy results raise `PairingError` with structured `diagnostics` (stable
`DiagnosticCode`, message, and context) for later explanation. Failed attempts write no
plan, save, version increment, audit entry, or provenance.

KOTH pairs adjacent ranked positions (`1v2`, `3v4`, ...), QOTH pairs blocks of four as
`1v3, 2v4, 5v7, 6v8, ...` with an even tail of two paired together, and both assign the
bye first (lowest-ranked eligible player among those with fewest byes) before applying
the position pattern. Both ignore repeat history completely. Swiss groups players strictly
by points in half-point units (draws half, byes win-equivalent in standings), processes
groups in tsh's default top/bottom order with promotion/float/merge/whole-division
fallback, and enforces `allowed_repeats=n` as a hard cap of `n+1` total meetings; a
refusal returns structured `no_legal_draw` diagnostics with
`suggested_action=increase_allowed_repeats` and changes nothing, after which an explicit
`pair_round` with a larger cap can re-pair the draft. Fontes-style Swiss in the same
event uses an explicit earlier `as_of_round` (for example `round - 2`), ignoring later
results. Quartile requires at least 8 eligible players, supports all 8-15 field shapes
and the fixed group schedules/byes for groups of 4, 5, 6, and 3+BYE, and runs in fixed
three-round blocks through `pair_round`: a fresh block at round `s` uses
`QuartileOptions()` or `QuartileOptions(block_start_round=s)` and records its resolved
block start/offset plus as-of/seed in canonical provenance and audit details.
Continuation rounds `s+1`/`s+2` require `QuartileOptions(block_start_round=s)`, reuse the
block-start snapshot and fixed groups regardless of intervening results, and refuse
atomically on missing/cleared/non-quartile prior provenance, mismatched block metadata or
as-of/seed/options, roster/status/history drift, out-of-block rounds, or attempts to
restart/switch strategies over an unfinished block. After `s+2` a fresh block or another
strategy is allowed; direct draft edits clear provenance and later continuation refuses
rather than silently regrouping. Every automatic draw's canonical trace is persisted in
the `round.pair` audit details alongside the snapshot digest, strategy/ruleset/seed/as-of
metadata (and Quartile block start/offset); audit details for ranking draws expose the
exact decisions without parsing prose. See [examples/e5_pairing.py](../examples/e5_pairing.py)
for a runnable KOTH/QOTH, Swiss repeat/as-of, and Quartile block example, and
[examples/e5_plan.toml](../examples/e5_plan.toml) /
[examples/e5_scenario.toml](../examples/e5_scenario.toml) for the plan/simulation/CLI form.

### Tournament plans and preparation (E4.2)

`TournamentService.prepare_tournament(plan, *, context)` (registry name
`prepare_tournament`, input `PrepareTournamentInput(plan=...)`, policy `NONE`, typed
`tournament.prepare` audit entry) resolves an E4.1 `TournamentPlan` through the pure
resolver before allocating anything. It creates a setup-stage tournament at state version
1 with the plan's name, ruleset, planned rounds, default spreads, ordered divisions and
players (including authored display numbers, details, and WESPA IDs), and resolved
per-division/per-round pairing-schedule policies as canonical strategy references/options
JSON. Schedule entries support manual, seeded-random, round-robin, `king_of_the_hill`,
`queen_of_the_hill`, `swiss` (`allowed_repeats`, optional fixed `seed`), and `quartile`
(optional `block_start_round`, optional fixed `seed`) in deterministic TOML/JSON, and may
carry an explicit per-round `as_of_round` so regular Swiss and Fontes-style earlier-snapshot
Swiss can coexist in one plan. Runtime `pair_round` takes the pairing seed as its separate
`seed` argument; plan-option `seed` fields are translated by the simulation runner (and a
fixed plan seed wins over a derived scenario seed for that strategy/round). Quartile
entries validate block windows (`block_start_round` through `+2`) so a three-round block
can be scheduled and continued by later rounds; simulation derives unfixed seeds from the
master seed and reuses the block-start seed for Quartile continuation rounds.
Tournament, division, and player IDs are allocated once through `IdGenerator` in
deterministic resolved order; previews reuse those exact IDs on apply, and proposals
attribute the single audit entry with `proposal_id`. Invalid plans, grouping/schedule
resolution failures, or a non-empty repository raise typed errors without writing state,
audit history, or reading the clock; resolution failures happen before IDs are allocated.

Prepared provenance is stored as `PreparedPlan` (domain value object): plan format
version, canonical plan JSON, its SHA-256 digest, immutable plan-local player-key to
`PlayerId` mapping, and immutable division-key to `DivisionId` mapping. Live schedule
defaults are stored as `DivisionPairingSchedule`/`RoundPairingPolicy` value objects per
division and round, including optional explicit `as_of_round` metadata. Storage keeps
schema version 6: policies with as-of metadata remain encoded in the existing
`pairing_schedule.options_json` column under a canonical wrapper, while policies without
as-of metadata keep the historical plain options-object representation. Schedules are
per-division/per-round defaults, not enforcement rules:
later round-level or game-level overrides remain possible through explicit operations/audit,
and actual pairing strategy provenance is recorded on each round. All existing mutations
preserve this plan state automatically.
Setup renames, reorders, player edits/moves/renumbering, and removals update
authoritative tournament state while leaving the original prepared provenance intact;
removing a player also keeps the provenance mapping intact. Removing a division deletes
its live schedule metadata, and a division added after prepare has no schedule entry.

`TournamentService.get_tournament_plan()` (registry query `get_tournament_plan`, input
`GetTournamentPlanInput()`, result `TournamentPlanView`) derives the current effective
view from authoritative state plus stored schedule: existing plan-local player and
division keys are preserved, players/divisions added later receive deterministic fallback
keys (`player-<uuid>`, `division-<uuid>`), and current names, order, roster details,
settings, and schedule policies are reflected. Original `PreparedPlan` provenance remains
separate in `prepared_plan` (`None` for a manually created tournament). The view exposes
structured `divisions`, live `schedule`, optional E4.1 `effective_plan` (when every
current division is non-empty), and explicit `missing_schedule` entries for every current
division/planned-round cell without a default (added divisions, increased planned-round
counts, or manual tournaments). No policies are invented. `view.export_toml()` /
`export_tournament_plan_toml(view)` validates completeness and resolution, then calls E4.1
`emit_plan_toml`; incomplete/empty/unexportable views raise typed
`TournamentPlanExportError` with actionable reasons. Malformed stored schedule options are
reported as typed `TournamentPlanDerivationError`.

### Simulation lab, artifacts, batch, and CLI (E4.3/E4.4)

The E4 scenario is separate from the real tournament plan and is test-only. A scenario
TOML or JSON document (`scenario_version = 1`) contains the required integer
`master_seed`, optional `[dummy_results]` with `rating_influence` in `[0.0, 1.0]`, and
optional `[[scripted_results]]` entries (`division`, `round`, `board`, `score_1`,
`score_2`, optional ordered `players = [key1, key2]`) targeting plan-local keys and
boards. Unknown fields and duplicate targets are rejected by `parse_scenario_toml`,
`parse_scenario_json`, and `load_scenario_toml`.

`SimulationRunner` / `run_simulation(plan, scenario, ...)` prepares a fresh tournament
through the normal `prepare_tournament` proposal, starts it, then plays every planned round
in round-major/division-display order using only `ProposalClient` operations:
`create_round`, `pair_round`, `start_round`, `record_game_result`, and
`complete_tournament`. It uses a deterministic clock (2020-01-01T12:00:00Z plus one second
per call), deterministic tournament/division/player IDs, deterministic proposal IDs
(`sim-proposal-000001`, ...), `ChangeSource.AUTOMATED` attribution, and
`AutoConfirmHandler` for `CONFIRM` policies. Manual options resolve plan-local keys to
domain player IDs; a fixed plan `seeded_random` seed takes precedence, otherwise the
pairing seed is derived from the master seed (`derive_pairing_seed`, 63-bit SQLite-safe).
Dummy results are deterministic per board (`derive_dummy_seed` + pinned SplitMix64 PRNG,
version 1) and scripted overrides take precedence. Every completed round, final completion,
and derived standings are checked by reusable invariant functions before success. Failures
stop that run immediately, preserve structured phase/operation/location/seed/diagnostics/
error-type details, and never bypass proposal validation or persist malformed state; a
partial run leaves a valid SQLite file containing only completed normal operations.

Artifact APIs in `dornkirk.simulation`:

- `run_simulation_to_artifacts(plan, scenario, output_directory)` runs one simulation and
  writes `tournament.db` (created by the runner through the real SQLite repository),
  `run.json`, and `report.html` into a fresh output directory. The output directory may
  not exist or may be an existing empty directory; an existing file/symlink/non-empty
  directory raises `ArtifactOutputError` before writing.
- `write_run_artifacts(result, output_directory)` writes only JSON/HTML for an already-run
  result and refuses to overwrite existing `run.json`/`report.html`; it never writes the
  database.
- `build_run_artifact`, `serialize_run_json`, `run_artifact_to_json`, `render_run_html`,
  and `render_run_report_html` expose deterministic serialization/HTML helpers.
  `artifact_json_value` safely converts UUIDs, domain IDs, enums, dataclasses,
  `MappingProxyType`, decimals, timestamps, audit values, diagnostics, and nested
  structures to stable JSON-compatible data.

Reproducibility: the same plan, scenario, master seed, and implementation/version constants
through the deterministic runner produce identical logical tournament state, pairings,
seeds, results, standings, audit history, and byte-identical `run.json` and `report.html`
(and identical `batch.json`/`batch_report.html` for the same seeds, since batch paths are
relative). There is no wall-clock-dependent metadata in run artifacts; SQLite logical state
is deterministic, while raw SQLite file bytes are not promised to be byte-identical across
environments/SQLite versions.

`run.json` uses artifact schema version 1 (`kind = "dornkirk.simulation.run"`) and contains
the run status/summary, plan canonical mapping/snapshot and digest, scenario metadata,
master and derived pairing/dummy seeds, ruleset/plan/scenario/seed-derivation/dummy/PRNG/
runner/tournament-schema versions, prepared and effective plan summaries, persisted
schedule, divisions/players, every round's boards/orientation/byes/standalone outcomes/
pairing provenance (ruleset, strategy/version, seed, input snapshot and SHA-256),
recorded game results with sources/seeds, derived standings, executable proposal records,
audit history, structured failures, flattened pairing diagnostics, and invariant check
results. Failed/pre-prepare runs still serialize safely; when the runner can create the
database it is a valid empty or partial schema-v4 file, and if repository creation itself
fails the database may be absent while JSON/HTML still report failure.

`report.html` is one self-contained file with inline CSS, stdlib HTML escaping, no
JavaScript, and no external assets. It shows summary, plan/participants/schedule,
rounds/boards/results/provenance, standings, seeds, persisted schedule/proposals/audit
history, failures/diagnostics, and invariant results, including safe empty states for
failed/partial/zero-round runs.

Batch mode (`run_batch(plan, scenario, seeds, output_root)`) runs each requested seed in a
fresh `seed-<seed>` directory. For each run the requested seed replaces
`scenario.master_seed` while preserving `dummy_results` and `scripted_results`; a fixed
seeded-random seed in the plan still wins for pairing, and derived pairing/dummy seeds
come from the run's master seed. A failing run does not stop later seeds. `batch.json`
(artifact schema version 1, `kind = "dornkirk.simulation.batch"`) records plan/scenario
metadata, the seed-override policy, requested seeds, counts, per-run status, relative
artifact paths, and structured failures with seed/division/round/board/diagnostics;
`batch_report.html` is a simple human summary with links to per-run reports. `run_batch`
returns `ok = False` when any seed failed; artifact paths are relative so the summary is
deterministic across output roots. Public batch helpers also include `parse_seed_spec`,
`build_batch_artifact`, `batch_artifact_to_json`, `render_batch_html`, and
`prepare_output_directory`.

#### Headless CLI

`python -m dornkirk.cli` (also available as `dornkirk.cli:main`) uses only argparse and
installed package code:

```sh
# Real setup-stage database from a plan, human operator attribution, refuses existing target:
uv run python -m dornkirk.cli prepare examples/lab_plan.toml \
  --database /tmp/dornkirk-e4/real.db

# One deterministic run with DB/JSON/HTML artifacts (alias: simulate):
uv run python -m dornkirk.cli run examples/lab_plan.toml examples/lab_scenario.toml \
  --output /tmp/dornkirk-e4/run

# Seed list or inclusive ranges into per-seed directories plus batch.json:
uv run python -m dornkirk.cli batch examples/lab_plan.toml examples/lab_scenario.toml \
  --seeds 1-5 --output /tmp/dornkirk-e4/batch
```

`prepare` validates the plan before creating anything, rejects an existing target (and
missing parent), creates a fresh real SQLite file, and runs `prepare_tournament` through
`ProposalClient` with `ChangeSource.HUMAN` and actor `local-director` / `Tournament
Director` by default (`--actor-id`/`--actor-name` override). On prepare failure after file
creation it closes and removes the new target and sidecars so no malformed/partial file is
left behind. `run`/`simulate` accept TOML or JSON scenarios (and plan JSON as well as
TOML), write artifacts even for failed simulations, print failure locations, and exit
nonzero. `batch` continues remaining seeds and exits nonzero if any failed. Exit codes are
`0` success, `1` validation/operation/simulation failure (including any failed batch run),
and `2` argparse usage errors; help/usage parsing happens before any filesystem writes.

The runnable example files are [examples/lab_plan.toml](../examples/lab_plan.toml) (6 players,
rating grouping into two 3-player odd-field divisions, 3 rounds with manual, seeded-random,
and round-robin defaults) and [examples/lab_scenario.toml](../examples/lab_scenario.toml)
(dummy rating influence plus scripted win and draw overrides). They can also be loaded via
`load_plan_toml` / `load_scenario_toml`; `dornkirk.simulation` and the CLI are tested by
unit, CLI, and acceptance suites against temporary SQLite files.

### Registry, previews, and proposals

The application package registers every current public operation and query (47 entries:
41 mutations and 6 queries) with frozen typed input contracts, deterministic
JSON-compatible schemas, preconditions/error shapes, and a central confirmation policy.
Queries, routine mutations, non-destructive `start_tournament`, new result/no-show
recording, and round/pairing creation use `ConfirmationPolicy.NONE`; deliberate
operations and result changes (`apply_wespa_player_record`, `complete_tournament`,
`convert_game_to_bye_forfeit`, `correct_bye_forfeit_spread`, `correct_game_result`,
`correct_standalone_outcome_spread`, `mark_player_new_unrated`, `record_make_up_game`,
`remove_player`, `reopen_tournament`, `repair_round`, `start_round`, `withdraw_player`)
require `ConfirmationPolicy.CONFIRM`.
Reference helpers `resolve_division`/`resolve_player`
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
from dornkirk.domain import PlayerDetails, RulesetRef, WespaValidation, WespaValidationStatus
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
                details=PlayerDetails(
                    "Alice Example",
                    wespa_validation=WespaValidation(status=WespaValidationStatus.CONFIRMED_NEW),
                ),
            ),
            context=human,
        ).proposal_id
    )
    started = client.create_proposal("start_tournament", StartTournamentInput(), context=human)
    # NONE policy: executes without a handler.
    result = client.execute(started.proposal_id)
    repeat = client.confirm(started.proposal_id)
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

### Sequential proposal groups (E7.1)

`ProposalClient.create_group(...)` / `propose_group(...)` plan an ordered sequence of
independent candidates supplied as `OperationRequest(operation, arguments)` values:

```python
from dornkirk.application import OperationRequest, ProposalGroupExecutionResult

group = client.create_group(
    [
        OperationRequest("add_division", AddDivisionInput("Open")),
        OperationRequest("add_player", AddPlayerInput(division_id, PlayerDetails("Erin"))),
    ],
    context=human,
)
preview = client.preview_group(group.group_id)
result = client.execute_group(group.group_id)  # synonym: confirm_group
assert isinstance(result, ProposalGroupExecutionResult)
```

Each candidate is validated and planned sequentially against the projected target snapshot
of the previous accepted item, not only the original repository state, and planning stays
side-effect-free (no repository/audit writes, persistent version increments, or clock
reads). Accepted items retain their own stable `proposal_id`/item identity, exact
`MutationPlan`, base/target snapshots and versions, and single-operation preview.
Generated domain IDs and item proposal IDs are allocated once during group planning and
reused exactly on execution. Invalid arguments, unknown/query operations, domain
preconditions, and pairing failures are captured as structured `ProposalGroupItemFailure`
values with typed error type/category/message/context and full `PairingError` diagnostics;
a rejected candidate leaves projected state unchanged so later accepted candidates still
plan against the last valid projected state.

A group binds its `RequestContext` actor/source and derives its aggregate policy from the
registry: `CONFIRM` if any accepted item requires confirmation, otherwise `NONE`
(empty-accepted/clarification-only groups use `NONE`). `execute_group`/`confirm_group`
calls a confirmation handler once with the aggregate `ProposalGroupPreview` for `CONFIRM`
groups and raises `GroupConfirmationRequiredError`/`GroupConfirmationDeniedError` (typed
`ConfirmationRequiredError`/`ConfirmationDeniedError` subclasses) without executing
anything when missing/denied; `NONE` groups ignore supplied handlers.

Execution is deliberately **partial and independent, not all-or-nothing**: accepted items
are applied in order through the normal atomic commit path, each with its own state-version
increment, audit entry, actor/source attribution, `proposal_id`, and collision-safe
structured `group_id`/item index details in the existing audit details JSON (no schema
migration). Each item result exposes its operation/identities, resulting snapshot/version/
audit entry, `already_executed`, or structured failure. If external state changes, affected
items are reported as stale per-item results without writes or clock reads and are never
silently replanned; already-completed items return `already_executed=True` on repeated
execution while remaining fresh items can still execute when their exact captured base
snapshot/version matches. `run_group(...)` is a create-and-execute convenience. Group
retrieval/listing/preview (`get_group`, `list_groups`, `preview_group`, `get_group_item`,
`preview_group_item`) mirrors the proposal API, with distinct typed errors for unknown
group/item IDs. Single-proposal `ProposalClient` behavior remains unchanged.

No additional schema migration is needed for E6 proposals or E7.1 groups: plan persistence
uses schema version 6, and proposal/group identity still lives in the existing audit
details column.

### Assistant tool catalog and bounded results (E7.2)

`dornkirk.assistant` provides a provider-independent, non-streaming chat-plus-tools
boundary (`Provider`, `CompletionRequest`, `AssistantTurn`, `ToolCall`, `ToolDefinition`,
`ToolResultMessage`, usage/finish metadata) with an offline `ScriptedProvider` (`FakeProvider`).
`ToolRuntime` wraps a `ProposalClient` (plus the bound service/WESPA directory for
explicit setup workflows) with an assistant `RequestContext`; it exposes generated
query/proposal tools, deterministic reference tools (`resolve_division`, `resolve_player`,
`list_division_candidates`, `list_player_candidates`, `focus_hud`), and the immediate
workflows `add_player_with_wespa`/`verify_player_with_wespa`/`start_tournament`/
`create_round`/`pair_round`/`record_game_result`/`record_no_show` plus the immediate
draft-edit tools (`set_draft_round`, `add_draft_board`, `remove_draft_board`,
`set_draft_board_players`, `set_draft_board_number`, `set_draft_board_first_player`,
`add_draft_standalone_outcome`, `remove_draft_standalone_outcome`) and fixed-board tools
(`assign_player_board`, `clear_player_board`). General proposal tools
never confirm or execute proposals; only those immediate workflows mutate state directly
(setup add/verify use the read-only WESPA lookup boundary; start/create/pair/new result
are non-destructive to prior data). The model-facing catalog hides their propose_*
counterparts. `focus_hud` is a non-mutating HUD navigation hint for display requests. `decode_operation_input` converts JSON tool arguments into the
matching E6 frozen input dataclasses, validating nested/recursive plans, enums, UUID/domain
IDs, tuples, mappings, unions, literals, and defaults into typed
`InvalidOperationInputError` field-path failures without side effects. Tool schemas expose
optional `const` discriminators (`mode` for rating/explicit grouping; `kind` for
manual/seeded_random/round_robin/king_of_the_hill/queen_of_the_hill/swiss/quartile/future
strategy options) and the decoder also resolves strategy-option unions from the sibling
`strategy` field, rejecting ambiguous inputs.
`bound_json`/`BoundsConfig` enforce deterministic character/item/depth/string limits with
explicit `TruncationEvent` metadata; `ToolExecutionResult` keeps the raw full engine
result and an unbounded JSON payload plus a bounded model payload and retrievable
`result-<n>` full-result handle.


### Grounded assistant sessions (E7.3)

`AssistantSession` runs bounded, non-streaming chat-plus-tools turns over the shared
`TournamentService`/`ProposalClient`, `ToolRuntime`, and a provider (`ScriptedProvider`/
`FakeProvider` or any `Provider`). It requires an assistant-attributed `RequestContext`,
keeps conversation history in memory only, and stores only current tournament/division/
round scope identifiers as prompt context—never a cached authoritative snapshot. Each
turn builds stable testable system instructions (`ASSISTANT_SYSTEM_INSTRUCTIONS` /
`build_session_instructions`), conversation history, and E7.2 tool definitions; calls the
provider; executes read-only query/reference/display tools, pending-only general proposal
tools, and immediate workflows (WESPA setup, start, create/pair round, draft edits, fixed boards, new result/no-show, HTML reports);
pair_round creates missing draft rounds immediately; appends bounded tool-result messages;
and
iterates to final assistant text or a typed structured failure. `SessionBounds` limits
provider iterations, tool calls per iteration/total, history size, and optional timeout
via an injectable monotonic clock. Defaults are 16 iterations, 32 tool calls per
iteration, and 64 total tool calls; optional positive-integer environment variables
`DORNKIRK_LLM_MAX_ITERATIONS`, `DORNKIRK_LLM_MAX_TOOL_CALLS_PER_ITERATION`, and
`DORNKIRK_LLM_MAX_TOOL_CALLS` override them when the TUI binds the assistant session.

`AssistantTurnResult` exposes final prose, full `AssistantToolExecution` records with raw
engine results/full payloads and separate bounded model content, `QueryArtifact` values for
independent UI rendering of official engine tables/numbers, pending proposal/group
identities and previews, structured reference clarifications/candidates and same-board
conflicts, and typed `AssistantTurnError` payloads preserving engine ErrorCategory,
domain context, and `PairingError` diagnostics. Reference ambiguity/not-found results remain
structured clarifications and never auto-create proposals. Multiple proposal calls in one
model turn are decoded and planned through one E7.1 `ProposalClient.create_group` with
per-tool-call result mapping, accepted item identities/previews, and structured planning
failures while unrelated valid calls succeed; same-board contradictory or duplicate result
claims are detected deterministically and all claims for that board are withheld as
structured conflict clarifications before any pending group is created. A single proposal
call may remain a single pending proposal. Invalid JSON/unknown/confirm/execute/shell/db
tool calls return structured errors; provider exceptions/exhaustion/malformed turns/length
truncation and loop/tool/timeout bounds never write tournament state or execute proposals.
The session never invokes general confirmation/execution; external callers confirm
pending proposals/groups through the shared `ProposalClient` even when the session/provider
is gone, and pending work stays session-scoped while confirmed audit entries retain
assistant attribution, `proposal_id`, and group metadata. The deliberate exception is the
immediate workflows (WESPA setup, start, create/pair round, draft edits, fixed boards, new result/no-show, HTML reports), which
call deterministic application operations immediately and record direct
assistant-attributed audit entries; corrections and other deliberate operations remain
approval-gated. No transcript persistence
or schema change is added.

### BYOK OpenAI-compatible adapter and assistant evaluation (E7.4)

`dornkirk.assistant.openai_compatible` is the initial hosted adapter and remains separate
from the pure core: the pure protocol/fake/tools/decoding/bounds/session modules still
import no network/SDK/storage/TUI code, while this adapter uses only stdlib `urllib` and
`json`. `OpenAICompatibleConfig` (or `load_openai_compatible_config()` /
`load_config_from_env()`) holds the base URL or exact chat-completions URL, model, API key
(`repr=False`), timeout, bounded retry count, and exponential backoff cap. The provider is
`OpenAICompatibleProvider`, with injectable `HttpTransport` (`HttpRequest`/`HttpResponse`,
default `UrllibHttpTransport`) and sleep callback; its `public_metadata()` returns only
provider/model/sanitized URL identifiers. `build_openai_request_payload` and
`map_openai_response` expose the non-streaming translation: system/user/assistant/tool
messages, assistant `tool_calls`, E7.2 function tools/schemas, response choices/content
(including `None`), multiple tool calls with raw JSON arguments, finish-reason mapping
(`stop`, `tool_calls`/`function_call`, `length`, `error`, `content_filter`), and usage.
Malformed response JSON, invalid shapes, malformed/non-object tool arguments, HTTP non-2xx
(including status/retryability metadata), timeouts, connection failures, and invalid
configurations raise bounded typed `ProviderError` subclasses
(`ProviderHTTPError`/`ProviderTimeoutError`/`ProviderConnectionError`/
`ProviderResponseError`/`ProviderConfigurationError`). Transient HTTP 429/5xx, timeout, and
connection failures retry with deterministic bounded backoff; 4xx auth/validation errors
are not retried. Credentials/Authorization values are redacted from errors, excerpts,
reprs, metadata, and evaluation summaries; keys never enter the tournament database,
audit, artifacts, or logs. The adapter only translates model turns—it has no
confirm/execute or direct engine/database access, and `AssistantSession` catches provider
failures as structured `provider_error` results with provider kind/status/retryability
context without crashing or writing state.

`dornkirk.assistant.evaluate` provides a deterministic offline corpus of isolated
real-application fixtures and scripted providers covering grounded standings, natural
language result proposals, multi-result partial valid + ambiguous + same-board conflict,
pairing proposals, unsupported/unauthorized tools, invalid arguments, stale proposal and
group contexts (external mutation then rejection without replanning/writes), draft-round
domain failure, provider unavailability, and prompt injection through player/division
names. The harness snapshots tournament state, audit history, and clock reads around every
assistant turn to prove unintended mutation count/rate is zero for general proposal
turns; pending proposals/groups and external confirmation are verified separately, and
the immediate setup/start/round-pairing/new-result workflows are tested explicitly as
intentional direct operations. The
offline CLI/API
(`run_offline_evaluation`, `EvaluationSummary.to_json`, `main`) emits structured JSON with
scenario checks and metrics and returns nonzero on failure. The opt-in live API/CLI
(`run_live_evaluation` / `--live`) runs applicable prompts against the BYOK adapter,
checks outcomes flexibly, emits model/base-URL metadata only and the same metrics
(proposal/clarification accuracy, tool errors, unintended-mutation rate), and can be
driven with an injected/mock provider/transport in tests. Live calls are manual only and
never required in CI; no live transcript or key is committed.

Runnable examples:

- [examples/headless_setup.py](../examples/headless_setup.py) creates and starts a small
  tournament.
- [examples/headless_tournament.py](../examples/headless_tournament.py) plays a complete
  two-round tournament with `wespa 0.1`, prints standings, and persists the audit history.
- [examples/pairing.py](../examples/pairing.py) pairs three rounds with manual, seeded-random,
  and round-robin strategies, prints boards/byes, and persists provenance and audit history.
- [examples/e5_pairing.py](../examples/e5_pairing.py) demonstrates KOTH/QOTH ranked pairings,
  Swiss hard repeat-cap refusal and explicit repeat increase with round-0/positive as-of
  snapshots, and a fixed three-round Quartile block with bye rotation, then persists the
  complete event in a `.db` file.
- [examples/lab_plan.toml](../examples/lab_plan.toml) and
  [examples/lab_scenario.toml](../examples/lab_scenario.toml) are runnable E4 plan/scenario
  files demonstrating rating grouping, odd-field byes, baseline strategies, scripted
  results, and dummy results through `python -m dornkirk.cli`.
- [examples/e5_plan.toml](../examples/e5_plan.toml) and
  [examples/e5_scenario.toml](../examples/e5_scenario.toml) are runnable E5 plan/scenario
  files demonstrating Quartile block rounds, Swiss as-of round 2, KOTH/QOTH with fixed
  seeds, explicit as-of metadata, effective-plan export, and the `prepare`/`run` CLI path
  (including `$dornkirk_schedule_policy` storage wrapper carried forward into schema version 6).

```sh
uv run python examples/headless_setup.py /tmp/dornkirk-setup.db
uv run python examples/headless_tournament.py /tmp/dornkirk-tournament.db
uv run python examples/pairing.py /tmp/dornkirk-pairing.db
uv run python examples/e5_pairing.py /tmp/dornkirk-e5-pairing.db
uv run python -m dornkirk.cli prepare examples/e5_plan.toml \
  --database /tmp/dornkirk-e5-prepared.db
uv run python -m dornkirk.cli run examples/lab_plan.toml examples/lab_scenario.toml \
  --output /tmp/dornkirk-e4-example-run
uv run python -m dornkirk.cli run examples/e5_plan.toml examples/e5_scenario.toml \
  --output /tmp/dornkirk-e5-example-run
```

### Tournament files and schema

Each file stores one tournament, its divisions, roster, rounds, participants, boards,
outcomes, prepared-plan provenance, pairing schedule defaults, audit entries, and migration
history. Schema version 2 adds default bye/forfeit spreads (defaults `100` and `-100`),
player `active`/`withdrawn` status, and the rounds, participants, boards, outcomes, and
standalone-outcome tables with foreign-key, check, and trigger invariants. Schema version
3 adds optional immutable pairing provenance on rounds (ruleset identifier/version,
strategy identifier/version, nullable integer seed, and exact canonical input snapshot)
guarded by an all-or-none check constraint. `pair_round` writes provenance together with
the draft plan; replacing the draft with another `pair_round` replaces it, direct manual
draft edits clear it, and lifecycle/result/event-day operations preserve it. Schema
version 4 adds optional prepared-plan columns on the singleton `tournament` row
(`prepared_plan_version`, `prepared_plan_json`, `prepared_plan_digest`) with an
all-or-none/check constraint and digest format checks, immutable plan player/division key
mapping tables (`prepared_plan_players`, `prepared_plan_divisions`) with plan-presence
triggers and uniqueness constraints, and a per-division/per-round `pairing_schedule` table
with foreign-key cascade on division removal and check constraints for positive rounds,
non-empty strategy references, and JSON-object options. Plan metadata is loaded and
validated as immutable domain values; corrupted/inconsistent rows raise
`InvalidTournamentFileError`. Opening a schema version 1, 2, or 3 file upgrades it
transactionally to version 4 without losing state, rounds, outcomes, pairing provenance,
or audit history; existing tournaments have no prepared plan or schedule rows. Opening a
file from a newer unsupported schema is refused. The database uses rollback (`DELETE`)
journal mode and foreign keys, so a cleanly closed tournament is one portable file that
can be copied and reopened; failed writes roll back both state and audit entry, and saves
against a stale state version are refused.

Schema version 6 is the current tournament-file schema; E4 simulation artifacts and
E5 pairing/schedule metadata do not add or migrate tournament schema tables. E5 schedule
`as_of_round` metadata is stored in the existing `pairing_schedule.options_json` column
using a canonical `$dornkirk_schedule_policy` wrapper only when present; policies without
as-of metadata keep the historical plain options JSON, and pairing trace lives in the
existing `audit_entries.details_json` column. A run directory adds `run.json` (schema
version 1), self-contained `report.html`, and a batch root adds `batch.json` (schema
version 1) plus `batch_report.html`; the runner writes the real SQLite file only through
normal application/proposal operations, never by direct writes.

The examples and the end-to-end E1 setup, E2 tournament, E3 pairing, E4 plan/prepare/
simulation/artifact/batch/CLI, E5 KOTH/QOTH/Swiss/Quartile/as-of/block workflow and plan/
simulation/CLI profile, E6 proposal/confirmation, E7 assistant/provider workflows, and E8
Textual TUI workflow are exercised by the test suite, including persisted acceptance
scenarios using real SQLite files. The E5 acceptance test covers real-SQLite KOTH/QOTH
bye-first/ranked/orientation/repeat-ignoring draws, Swiss score groups/hard repeat
refusal/explicit increased-cap re-pairing/promotion/fallback/regular-vs-Fontes as-of
snapshots, Quartile 8-15 shapes/fixed schedules/byes/continuation/atomic refusals/fresh
block and strategy switch, manual bye reassignment/provenance clearing, deterministic
replay/audit trace/copy-reopen equality, E5 plan/schedule/prepare/simulation/CLI evidence,
architecture/import boundaries, schema-v4 checks, and example execution. The E8 acceptance
test drives the public TUI/controller and Textual pilot with a scripted provider and stub
artifact opener through browse/query/score/correct/pending confirm-reject/stale/offline/
generate-next-round/artifact/copy-reopen plus architecture/import checks. Unit tests also
cover deterministic serialization/HTML safety, batch seed parsing/master-seed overrides/
failure continuation, CLI prepare/run/batch exit codes and output safety, and execution of
the E4/E5 example files against temporary directories.
