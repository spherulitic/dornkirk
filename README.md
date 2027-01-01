# Dornkirk

Dornkirk runs a WESPA-format Scrabble tournament from one `.db` file. It keeps the
roster, pairings, scores, standings, and audit trail together, and gives you a
keyboard-first TUI plus an optional natural-language assistant.

This page starts with a director’s quickstart. Below it are the full TUI and pairing
details; deeper technical material is in
[docs/reference.md](docs/reference.md), [docs/development.md](docs/development.md),
[docs/architecture.md](docs/architecture.md), and
[tournament_rules.md](tournament_rules.md).

## Quick start: run your first tournament

You do not need to know how to program. You need a terminal window, Git, and an internet
connection for the first-time setup. Dornkirk is not yet distributed as a standalone
installer or published package, so you run it from a local copy of its repository.

### 1. Get Dornkirk and install it once

Install [uv](https://docs.astral.sh/uv/) (the Python tool Dornkirk uses) and
[Git](https://git-scm.com/downloads). Then open a terminal and run:

```sh
git clone https://github.com/spherulitic/dornkirk.git
cd dornkirk
uv sync --extra tui
```

This downloads the project, enters its folder, and installs Dornkirk and its terminal
interface. Keep using this terminal and folder for the commands below.

### 2. (Recommended) connect the assistant

The assistant is the easiest way to start the tournament, create rounds, and generate
pairings from inside the TUI. You need an API key from an OpenAI-compatible provider
(for example DeepSeek). In the same terminal, before launching Dornkirk, set:

```sh
export DORNKIRK_LLM_BASE_URL="https://api.deepseek.com"
export DORNKIRK_LLM_MODEL="deepseek-chat"
export DORNKIRK_LLM_API_KEY="<your-api-key>"
```

If you do not want an assistant, skip this step; after creating the file in step 3, see
**No-assistant option** below.

### 3. Create the tournament file

Run:

```sh
uv run --extra tui python -m dornkirk.tui --new ~/tournaments/club-night.db
```

Fill in the create screen:

- **Database path:** a new file path (Dornkirk never overwrites an existing file).
- **Tournament name:** e.g. `Friday Club Night`.
- **Ruleset:** leave as `wespa` / `0.1`.
- **Planned rounds:** the total number you will play (e.g. `1` for a quick test, or `5`
  for a club night).
- **Default bye / forfeit spreads:** leave the defaults (`100` / `-100`) unless your
  event uses different spreads.
- **Division name:** e.g. `Open`.
- **Players:** one per line, in the form `Name | rating | country | wespa_id`. Only the
  name is required; for example:
  ```
  Alice Example | 1800 | USA | W1001
  Bob Example | 1750 | CAN |
  Cara Example
  ```

Press `Ctrl+S` to create the file. Dornkirk checks the roster against the public WESPA
player directory while creating it: a unique exact or unique partial name match imports
the canonical name, country, rating, and WESPA id with verification provenance. If 2–5
players match, Dornkirk shows the choices so you can pick the right one or leave the
player unverified. If more than 5 match, refine the name or supply a WESPA id; if WESPA
is unavailable or no match is found, the player is still added as **unverified** and
must be checked before the tournament can start. Setup may pause briefly while it asks
WESPA about the roster.

You now have a setup-stage tournament and roster. (To reopen an existing tournament
later: `uv run --extra tui python -m dornkirk.tui ~/tournaments/club-night.db`.)

### 4. Start and run rounds with the assistant

Starting the tournament, creating/pairing rounds, draft board/player/board-number edits,
fixed player board assignments, adding/verifying setup players, and recording **new**
results on unresolved boards take effect immediately. **Changing an already-entered
result**, starting a round, and other deliberate operations require explicit approval:
the assistant asks in chat, and you can reply `approve` or `reject` there (or `approve
all`/`reject all` when several items are pending). Pending Review with `v` works too:
`c` confirms, `x` rejects, `a` confirms all, `z` rejects all, `Esc` closes. A requested
“new/unrated” confirmation also requires explicit approval.

Every player must be **WESPA-verified** or explicitly **confirmed new/unrated** before the
tournament can start. If someone is unverified after creation, ask the assistant to
verify them (or confirm them as new/unrated), or use the CLI commands described below.

1. **Start the tournament.** Type:
   ```
   Start the tournament.
   ```
   Press `Enter`. The tournament starts immediately without an approval prompt.

2. **Create and pair round 1.** Type:
   ```
   Create round 1 and pair it with Swiss, allowed repeats 0, seed 2026.
   ```
   Press `Enter`. Missing draft rounds are created automatically and pairing happens
   immediately. The seed is any whole number; using the same seed with the same
   standings reproduces the same draw.

3. **Start round 1.** Type:
   ```
   Start round 1.
   ```
   Press `Enter`. This requires approval; reply `approve` in chat, or press `v`, `c`,
   `Esc`.

4. **Enter the scores.** Press `e` (or `s`). Type player 1’s score, press `Tab`, type
   player 2’s score, and press `Enter` to save and advance to the next board. Draws
   (`0-0`) and negative scores are allowed. Press `Esc` when finished.

   For a no-show/forfeit, press `Ctrl+N` inside score entry, choose absent player `1` or
   `2`, and optionally override the spreads.

5. **Check the results.** Press `2` for pairings, `3` for results, and `4` for standings.

6. **Run every remaining round.** If you planned more than one round, repeat steps 2–5
   for each round number, using a new seed if you like, e.g.:
   ```
   Create round 2 and pair it with Swiss, allowed repeats 0, seed 2027.
   ```
   New results entered through score entry save immediately; correcting an
   already-recorded result asks for approval. Then:
   ```
   Start round 2.
   ```

7. **Finish.** Once all planned rounds are completed:
   ```
   Complete the tournament.
   ```
   Confirm with `v`, then `c`.

Close Dornkirk with `q`. All data is saved in the single `.db` file; copy that file to
back it up or move it to another computer.

#### No-assistant option

You can still use Dornkirk without an API key: open an existing tournament file, browse
pairings/results/standings, enter and correct scores, review/confirm pending proposals,
and open artifact reports. The current TUI has no direct buttons for starting a
tournament, creating rounds, or generating pairings without the assistant; for a
no-assistant event, prepare the tournament with a plan/CLI (ask a technical helper or see
**Headless plans, simulation, and CLI** below) or use a prepared tournament file. Any
player left unverified must be resolved with `wespa-verify` or `wespa-confirm-new` before
the tournament can start.

### 5. More information

- **Pairing choices and when to use each one:** see **Pairing choices** below.
- **Full key list and screens:** see **Using the TUI** below.
- **Optional assistant/privacy settings:** see **Optional assistant setup (BYOK)** below.
- **CLI, plans, simulation, and backups:** see the sections below.

## Using the TUI

The header shows tournament name/status/version, file path, current division/round,
planned rounds, round status, and artifact hint.

| Key | Action |
|---|---|
| `1` / `2` / `3` / `4` | Roster / Pairings / Results / Standings |
| `[` / `]` | Previous / next division |
| `p` / `n` | Previous / next round |
| `e` or `s` | Open score entry for the selected round |
| `v` | Open pending proposal/group review |
| `c` | Focus the conversation input (when the assistant is connected) |
| `Esc` | Leave chat mode for HUD/command keys |
| `m` | Open the command menu for non-chat actions |
| `d` | Open the hidden assistant debug view (tool calls / structured results) |
| `b` | Open the configured artifact externally in the system browser/handler |
| `r` | Refresh from the current tournament snapshot |
| `?` or `h` | Help overlay (`Escape` or `?` closes) |
| `o` | Close this tournament and return to open/create |
| `q` | Quit (closes the database cleanly) |

The TUI starts in **chat mode** when the assistant is connected: the message input has
focus by default. `Escape` leaves chat for the HUD/command keys above, `c` returns to
chat, and `m` opens a command menu. Single-key shortcuts are ignored while typing in an
input field; `Ctrl+Q` always quits.

### Browsing

- **Pairings** shows boards, player numbers/names, first-player orientation, progress,
  byes/forfeits, and pairing provenance (strategy/version/seed) when present.
- **Results** shows every round with status, progress, and outcomes.
- **Standings** shows rank, player, points, W/D/L, byes, forfeits, games, and spread from
  the engine.
- Draft, empty, zero-round, multiple-division, and unsupported-ruleset states show
  explicit messages. Browsing never changes tournament state or audit history.

### Fast score entry and corrections

Press `e` or `s` from Pairings/Results or the shell. The score-entry screen starts on
the next unresolved board (or the highlighted board):

- enter both scores; draws (`0-0`) and negative scores are accepted;
- `Enter` commits and advances to the next unresolved board without closing the screen;
- `Tab` moves between score fields;
- `F2`/`F3` or `PgUp`/`PgDn` change board;
- `Ctrl+N` toggles no-show/bye-forfeit entry (choose absent player `1`/`2`, optionally
  override bye/forfeit spreads);
- `Ctrl+G` returns to game/correction entry;
- `Esc` closes back to the structured view.

Resolved game boards open prefilled in correction mode. Recorded bye/forfeit boards let
you correct the spreads. New results and no-shows commit immediately with human
attribution; corrections to already-recorded results require confirmation and leave a
pending proposal (surrender the score screen and press `v` to confirm or reject). Clear
inline errors preserve your inputs and never partially write the tournament.

### Pending proposals and assistant work

Press `v` to review pending single proposals and sequential groups (from the assistant
or other shared proposal clients).

- The preview shows operation, actor/source, policy, base/target versions, resolved
  division/round/board/player/score details, group items, failures, and stale reasons.
- `c` (or Confirm) explicitly approves and executes the selected item/group. Groups
  execute accepted items in order and show per-item results, including partial failures.
- `x` (or Reject) dismisses the item/group without changing state, version, or audit.
- `a` (Confirm all) approves every pending item as one sequential package; `z` (Reject
  all) dismisses all pending items without changing state.
- `r` refreshes; `Esc` closes.

Confirmation works even if the assistant/provider is disconnected because it makes no
model call. When pending approval exists, the assistant explicitly asks in chat; you can
reply `approve` or `reject` there (or `approve N`/`reject N` when several items are
pending), or `approve all`/`reject all` to process the whole pending package, without
another model call. Stale proposals apply nothing. Rejecting only removes the item from
the TUI's pending view.

### Assistant conversation pane

The assistant occupies a full-width dock at the bottom of the screen, separate from the
structured tournament browser/HUD above it. The chat transcript is full width, your
messages are shown in blue, and the single-line message input spans the full width at the
very bottom. The TUI defaults to chat mode; the transcript auto-scrolls to the newest
message. Tool-call and structured-result details are hidden by default in the **Assistant
debug** view (press `d` or use the Debug button; `Esc` closes it). If your terminal is
small, maximize it or reduce the font size to give the transcript more room.

To use it, configure a BYOK OpenAI-compatible provider (see below), type a request, and
press `Enter` (the input is focused by default; `Esc` then `c` returns to chat after using
HUD/command keys). While it runs you can keep using the UI; progress is shown in the
dock.

- Assistant prose appears in the chat; the hidden debug view (`d`) contains full tool
  call and structured-result details such as official engine query output,
  standings/pairings numbers, clarifications, conflicts, and errors.
- When the assistant changes data (starts the tournament, adds a player, pairs rounds,
  or records results), the HUD updates to show the affected view/division/round. Asking
  “show me pairings for round 5” or “show standings” switches the HUD without changing
  tournament data. Chat focus is preserved.
- Starting the tournament, creating/pairing rounds, draft board edits (board numbers,
  players, first player, add/remove board, standalone byes/forfeits, full draft-plan
  rewrites), fixed player board assignments, and recording new results execute
  immediately with assistant attribution. Asking to pair rounds automatically creates
  missing draft rounds; pairing only the requested rounds (for example 7 of 8 round-robin
  rounds) leaves remaining planned rounds unpaired.
- Assigning a player to an unchanging board (for example “Randi at board 4 every round”)
  applies immediately: future pairings and reflowed draft rounds place that player on the
  assigned board, while started/completed rounds are unchanged. Fixed board numbers are
  unique among active players in a division. When two assigned players meet, the second
  player may choose either assigned board by switching the draft board number before the
  round starts.
- Asking the assistant to write, save, or update HTML reports writes the current snapshot
  immediately into the operator-authorized artifact directory and overwrites matching
  generated files. Authorize that directory at launch with
  `--artifact-dir ~/tournaments/club-night-reports` or by setting
  `DORNKIRK_ARTIFACT_DIR` (the explicit flag wins). After a successful write, press `b`
  to open the refreshed `index.html`.
- Corrections to already-entered results and other deliberate operations require
  approval. The assistant explicitly asks in chat; reply `approve`/`reject` (or
  `approve N`/`reject N` when several are pending), or `approve all`/`reject all` to
  process every pending item as one package, or use Pending Review `v` (`a`/`z` for all).
  Chat approval uses no extra model call and works like Pending Review; the model still
  cannot confirm/execute anything itself.
- During setup, asking the assistant to add a player or verify an existing player checks
  WESPA and executes immediately, without Pending Review. A unique exact or unique
  partial name match imports canonical verified data; if 2–5 match, the assistant lists
  the choices and asks you which one to use before applying it. More than 5 matches, an
  outage, or a missing match leaves the player unverified. Asking to confirm someone as
  new/unrated still creates a pending proposal for explicit approval, and the tournament
  cannot start until every player is verified or confirmed new.
- Conversation history is memory-only and resets when you open/close/switch tournament.
  Nothing is stored in the `.db`, artifacts, or repository.
- If the provider is missing/failing/malformed, the pane shows a structured error; all
  non-conversation functions continue to work.

### Opening artifacts

Use `--artifacts PATH` to point at an HTML file, a generated report directory
(`index.html`), or a simulation/batch run directory (`report.html`, or
`batch_report.html` fallback):

```sh
uv run --extra tui python -m dornkirk.tui ~/tournaments/club-night.db \
  --artifacts ~/tournaments/run-2026
```

Press `b` or use the visible button to open it externally in your system browser or
handler. Missing hint/path, missing report, or headless opener failures show clear
messages. There is no in-terminal HTML viewer, and artifacts stay separate from the
tournament database. Assistant-written reports also update this hint to the new
`index.html`.

To let the assistant write reports during the session, authorize a directory separately
from the open hint:

```sh
export DORNKIRK_ARTIFACT_DIR="$HOME/tournaments/club-night-reports"
# or pass --artifact-dir "$HOME/tournaments/club-night-reports" (takes precedence)
```

The assistant tool writes no tournament state or audit entries, accepts no arbitrary path
or HTML content, and never writes outside that authorized directory.

## Reports, WESPA player checks, and .TOU submission

After scores are entered, generate printable reports from the tournament file without
changing it:

```sh
uv run python -m dornkirk.cli reports ~/tournaments/club-night.db \
  --output ~/tournaments/club-night-reports
```

The output directory contains separate self-contained HTML pages:
`index.html` (links to every current page), `pairings-<division>-<round>.html` (for
example `pairings-open-01.html`), `standings-<division>.html`, and
`scorecard-<division>-<player>.html` (for example `scorecard-open-chrislipe.html`).
Names use lowercase ASCII slugs; rounds are zero-padded and duplicate slugs get stable
numeric suffixes. Re-running `reports` overwrites matching generated files and rebuilds
`index.html` with links to all current pages, so a newly created round such as
`pairings-open-02.html` appears without deleting unrelated files. The TUI `--artifacts`
option can point at the report directory.

Before starting the tournament or making a WESPA submission, resolve every unverified
player against the public WESPA player directory. New players added through the create
screen or assistant are checked automatically first; use these commands to resolve
players that could not be matched or were added during an outage. Search first, then
import the exact player id you selected:

```sh
uv run python -m dornkirk.cli wespa-search "Player Name"
uv run python -m dornkirk.cli wespa-verify ~/tournaments/club-night.db \
  --division Open --player 1 --wespa-id 3039
```

`wespa-verify` imports the WESPA canonical name, country, rating, and id, and records
the source URL, retrieval time, and payload digest. If a player genuinely has no WESPA
record, explicitly confirm that they are new and unrated:

```sh
uv run python -m dornkirk.cli wespa-confirm-new ~/tournaments/club-night.db \
  --division Open --player 2
```

Players left unverified block both tournament start and `.TOU` export; Dornkirk never
guesses that an unchecked name is a new player. Once all players are resolved and all
rounds are complete, export one `.TOU` file per division:

```sh
uv run python -m dornkirk.cli export-tou ~/tournaments/club-night.db \
  --date 31.12.2026 --output ~/tournaments/club-night-tou
```

`.TOU` export is preflighted atomically: unresolved active players, incomplete rounds,
and unverified players produce an error and no files. Withdrawn players are padded with
`0000` forfeit losses; byes encode `2000 + recorded bye spread`; make-up games fill their
original round. Today the submission step is emailing the generated file(s) to the WESPA
Ratings Officer. Dornkirk does not upload to WESPA.

## Pairing choices

Pairing is always recorded with its strategy, seed, rules snapshot, and decision trace.
Given the same input snapshot, options, and seed, the draw is reproducible. The full
tsh-style rule profile and deviations are in [tournament_rules.md](tournament_rules.md).

| Strategy | What it does | Typical use |
|---|---|---|
| Manual | Uses the boards/byes you specify exactly | Repairs, overrides, initial draw |
| Seeded random | Random draw from an explicit seed | First round with no reliable ratings |
| Round robin | Circle schedule; every player meets once | Small fields |
| King-of-the-Hill (KOTH) | Rank order, pair `1v2, 3v4, ...`; ignores rematch history | Final rounds/contenders |
| Queen-of-the-Hill (QOTH) | Rank order, pair `1v3, 2v4, 5v7, ...`; ignores rematch history | KOTH variant |
| Swiss | Score groups, top/bottom pairing, repeat cap, promotion/float/fallback | Main event |
| Quartile | Fixed three-round groups seeded from four quartiles; minimum 8 players | Opening rounds with unreliable ratings |

Useful rules to know:

- **Ranking snapshot (“as of” round):** ranking strategies can use an explicit earlier
  standings snapshot. Round `0` means pre-tournament rating seeding (ties broken by the
  pairing seed). By default a round uses the previous round; **Fontes** is simply Swiss
  asked to use round `n-2` instead of `n-1`. Regular and Fontes Swiss can be mixed in one
  event.
- **Repeats in Swiss:** `allowed_repeats = n` is a hard limit; a pair may meet at most
  `n + 1` times. If no legal draw exists, Dornkirk refuses and changes nothing. To repair,
  ask for a new pairing with a higher allowance explicitly; it never increases the cap or
  repairs automatically.
- **Byes:** automatic byes go to the lowest-ranked eligible player among those with the
  fewest prior byes. Bye spread/scoring is handled by the tournament default outcome.
  Generated byes can be reassigned using draft edits, which clear pairing provenance.
- **First/second:** the player with fewer previous firsts plays first; otherwise the
  player with more previous seconds plays first; otherwise the pairing seed chooses.
- **KOTH/QOTH:** strictly positional; they ignore repeat history completely.
- **Quartile:** fixed three-round blocks (groups of 4, 5, 6, or 3+BYE depending on field
  size) with fixed schedules and byes to the lowest-seeded players. Continue the block
  with the same block start/seed; roster changes or drift mid-block are refused rather
  than silently regrouping. After three rounds, switch to another strategy (usually
  Swiss).
- Direct manual draft edits and bye reassignment clear that round’s pairing provenance;
  later Quartile continuation then refuses explicitly.

For examples of all strategies and the exact rule details, see
[examples/e5_pairing.py](examples/e5_pairing.py) and
[tournament_rules.md](tournament_rules.md).

## Optional assistant setup (BYOK)

The assistant uses an OpenAI-compatible chat-completions endpoint with your own key.
Configure environment variables outside the repository; never commit keys or put them in
tournament files:

```sh
# DeepSeek example
export DORNKIRK_LLM_BASE_URL="https://api.deepseek.com"
export DORNKIRK_LLM_MODEL="deepseek-chat"
export DORNKIRK_LLM_API_KEY="<your-api-key>"
```

Optional overrides include `DORNKIRK_LLM_CHAT_COMPLETIONS_URL`,
`DORNKIRK_LLM_TIMEOUT_SECONDS`, `DORNKIRK_LLM_MAX_RETRIES`, and retry/backoff settings.
Assistant turn bounds default to `DORNKIRK_LLM_MAX_ITERATIONS=16`,
`DORNKIRK_LLM_MAX_TOOL_CALLS_PER_ITERATION=32`, and `DORNKIRK_LLM_MAX_TOOL_CALLS=64`;
optional positive-integer environment variables with those names override them for a
session. `DORNKIRK_ARTIFACT_DIR` authorizes the assistant report-writing tool's output
directory (overridden by `--artifact-dir`); reports overwrite matching generated files
there immediately. Without valid provider configuration the assistant stays explicitly
disconnected; all other TUI and headless functions remain usable.

Privacy note: a configured provider receives the system instructions, tournament scope
identifiers, conversation messages, and bounded tool results, which can include player
names/standings. Choose a provider/privacy policy appropriate for your event data.
Credentials and transcripts are not written to the tournament database, audit, or
artifacts.

## Headless plans, simulation, and CLI

Dornkirk also runs without the TUI. Useful commands from the repository:

```sh
# Try a complete headless E5 event (KOTH/QOTH, Swiss as-of/repeats, Quartile block)
uv run python examples/e5_pairing.py /tmp/dornkirk-e5-pairing.db

# Prepare a real setup-stage tournament from a plan
uv run python -m dornkirk.cli prepare examples/e5_plan.toml \
  --database /tmp/dornkirk-e5-prepared.db

# Rehearse a plan with a deterministic dummy/scripted scenario
uv run python -m dornkirk.cli run examples/e5_plan.toml examples/e5_scenario.toml \
  --output /tmp/dornkirk-e5-run

# Run several master seeds
uv run python -m dornkirk.cli batch examples/lab_plan.toml examples/lab_scenario.toml \
  --seeds 1-5 --output /tmp/dornkirk-lab-batch
```

- `prepare` creates a **real** setup-stage tournament file from a validated plan; it
  refuses an existing target and reports validation errors before writing.
- `run`/`simulate` and `batch` are **test-only rehearsal tools** using deterministic dummy
  or scripted results. They write a run directory containing `tournament.db`, `run.json`,
  and `report.html` (or per-seed directories plus `batch.json`/`batch_report.html`).
  Simulation recipes are never injected into real tournament semantics.
- `examples/lab_plan.toml` and `examples/e5_plan.toml` show how to author plans and
  schedules, including `as_of_round`, fixed seeds, and Quartile blocks.
- The Python API example in [docs/reference.md](docs/reference.md) shows the full
  create → pair → score → standings workflow for scripts and integrations.

## Tournament files, backups, and artifacts

- One tournament = one SQLite `.db` file containing roster, rounds, outcomes, prepared
  plan/schedule metadata, pairing provenance, and audit history.
- The database uses rollback journal mode, not WAL. Close Dornkirk cleanly before copying
  the file; a cleanly closed file can be copied, archived, and reopened. Opening a
  schema-v1/2/3/4/5 file upgrades it transactionally to schema v6; a newer unsupported
  schema is refused without modification.
- Do not edit the database by hand. Use the TUI/assistant/headless operations so changes
  are validated, versioned, and audited.
- Simulation/batch artifact directories are separate from tournament files. They are
  safe inspection outputs; keep generated `*.db` files and artifact directories out of
  version control.

## Current limitations

- **Reporting/submission:** printable HTML reports and `.TOU` export are implemented.
  WESPA does not currently accept API submissions, so Dornkirk prepares the files for
  email and does not upload them. Simulation HTML remains an inspection artifact, not a
  final tournament report.
- **Pairing:** rounds must be created explicitly; Dornkirk never re-pairs automatically
  after withdrawals, corrections, repairs, or other event-day changes. Round-robin
  variants, `swiss_order`, `top_down_swiss`, Chew pairing, and automatic repeat
  repair/increase are not implemented. KOTH/QOTH ignore repeats; Quartile requires at
  least 8 eligible players and refuses roster/as-of/seed/provenance drift mid-block.
  These deviations from `tsh 3.340` are intentional and documented in
  [tournament_rules.md](tournament_rules.md).
- **Events/tournaments:** only the `wespa 0.1` scoring/standings profile is registered.
  Ratings are informational only and are not submitted or recalculated. Prize rankings
  are not implemented; standings are derived on demand.
- **Assistant/TUI:** the assistant is non-streaming and optional; there is no hosted/web
  front end, multi-user/server authentication, in-terminal HTML viewer, document
  retrieval, or autonomous confirmation. Conversation history is memory-only. One
  process should write a tournament file at a time.
- **Plan seeds:** fixed plan pairing seeds should stay within SQLite’s signed 64-bit
  range (`-2**63` to `2**63 - 1`).

## Documentation map

- [tournament_rules.md](tournament_rules.md) — authoritative `wespa 0.1` rules profile
  and pairing semantics/deviations.
- [docs/reference.md](docs/reference.md) — detailed API, schemas, pairing internals,
  plans, simulation, assistant tools/evaluation, and TUI technical reference.
- [docs/development.md](docs/development.md) — development setup, tests, formatting, and
  example commands.
- [docs/architecture.md](docs/architecture.md) — package boundaries and dependency rules.
- [examples/](examples/) — runnable scripts and plan/scenario files.

## License

Dornkirk is licensed under the GNU General Public License v3.0 only. See
[LICENSE](LICENSE).

## About the name

Dornkirk is named after Emperor Dornkirk, the ruler of the Zaibach Empire and the
principal antagonist of *The Vision of Escaflowne*. A brilliant, centuries-old scientist
— ultimately revealed to have begun life on Earth as the scientist Isaac — he builds the
Fate Alteration Engine in an attempt to bring all of destiny under his control. The
project borrows his name as a nod to his grand, calculating designs on fate, while
keeping the engine firmly in the tournament director's hands.
