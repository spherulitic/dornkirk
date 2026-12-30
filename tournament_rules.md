# WESPA 0.1 Tournament Rules Profile

Authoritative profile for `RulesetRef("wespa", "0.1")`.

This document describes the scoring, lifecycle, and event-day rules implemented by
Dornkirk for the `wespa 0.1` ruleset. A tournament stores its governing ruleset reference
in each immutable snapshot; the reference is editable during setup only. Standings
derivation is implemented for `wespa 0.1`; asking for standings under an unregistered
ruleset reference raises `UnsupportedRulesetError`. The rules layer is pure: it derives
standings from a tournament snapshot and never stores standings in the tournament record.

## Identity and version

- The ruleset identifier is `wespa` and the version is `0.1`
  (`RulesetRef("wespa", "0.1")`, also exposed as `WESPA_0_1`).
- Rules profile behavior is selected by the exact `(identifier, version)` pair. Other
  references may be stored on a tournament but have no registered scoring profile.
- The ruleset reference may be changed only during `setup`; it is locked once the
  tournament starts, including while the tournament is completed.

## Games and scores

- An actual game is played by two different players on a board. Each player's final score
  is a signed integer; negative scores and zero are valid, and equal scores are valid.
  Boolean and non-integer scores are rejected.
- A board's two scores are aligned with the board's stored player order: `score_1`
  belongs to the first player in the board pair and `score_2` to the second. The optional
  `first_player_id` (who moves first) is separate from score entry and does not reorder
  the scores.
- A higher score earns 1 tournament point for that player and 0 for the opponent. Equal
  scores are a draw and earn 0.5 points for each player.
- Game spread is `score_1 - score_2`. It is added to the first player's cumulative spread
  and subtracted from the second player's cumulative spread, so the winner's spread is
  positive by the margin of victory and a draw contributes zero to both players.
- Wins, draws, and losses are tracked separately. Actual (rated) games are counted as
  `games_played = wins + draws + losses`; non-game outcomes never count as actual games.
- A second result cannot be entered on an already resolved board. Corrections use the
  explicit correction operations described below.

## Byes and forfeits

- Byes and forfeits are non-game outcomes. They can be assigned either:
  - on a board (`ByeForfeitOutcome`), paired with two players and a bye player, as in a
    no-show; or
  - to an unpaired player as a standalone outcome (`StandaloneOutcome`), with kind `bye`
    or `forfeit`.
- A bye earns 1 tournament point plus the player's recorded signed bye spread. A forfeit
  earns 0 tournament points plus the player's recorded signed forfeit spread. Spreads may
  be positive, zero, or negative and are not required to be opposites of one another.
- Byes and forfeits are counted separately from wins, draws, and losses. They are never
  included in `games_played` (the actual/rated-game count).
- On a board bye/forfeit pair, exactly one player is the bye player and the other receives
  the forfeit. The player with the recorded outcome must be one of the two board players.
- A no-show on a board awards the present player a bye and the absent player a forfeit.
  The board keeps its original number, players, and orientation; it is not re-paired.
  Recording a no-show requires an in-progress round and an unresolved board, and the
  absent player must be on that board.

### Default spreads, configuration, and overrides

- Newly created tournaments default to `default_bye_spread = 100` and
  `default_forfeit_spread = -100`.
- Both defaults are configured at tournament creation and may be changed with
  `reconfigure_tournament` during `setup` only. After the tournament starts, changing them
  is refused with `TournamentNotInSetupError`.
- The tournament defaults are used when an outcome does not supply an explicit spread:
  - adding a draft standalone bye or forfeit without a spread uses the matching default;
  - recording a no-show without overrides uses both defaults;
  - converting a game to a bye/forfeit without overrides uses both defaults;
  - awarding an opponent a bye when a player withdraws uses `default_bye_spread`.
- Per-outcome overrides are recorded with the outcome and do not change the tournament
  defaults:
  - standalone outcomes may specify any integer spread;
  - no-shows may override `bye_spread` and/or `forfeit_spread`;
  - game-to-bye/forfeit conversions may override `bye_spread` and/or `forfeit_spread`.
- Corrections may change recorded spreads later:
  - `correct_bye_forfeit_spread` changes one or both spreads on a board bye/forfeit pair,
    requires at least one supplied spread, and preserves the board, players, orientation,
    and bye player;
  - `correct_standalone_outcome_spread` changes one standalone outcome's spread while
    preserving its kind and player;
  - spread corrections are allowed in started or completed rounds while the tournament is
    in progress, and refused in draft rounds (`RoundStateError`) and outside an
    in-progress tournament (`TournamentNotInProgressError`).

## Divisions, rounds, and derived status

- A tournament can have multiple divisions. Each division has its own roster and its own
  independent consecutive round numbering starting at 1, up to the tournament's
  `planned_rounds`. Different divisions may be at different points in their schedules.
- Rounds are created one at a time in consecutive order while the tournament is in
  progress; a round number cannot skip ahead or exceed `planned_rounds`.
- Round status is derived, not stored:
  - **draft (`draft`)**: the round has not been started; its participant snapshot is
    absent. A draft may contain boards and standalone outcomes, but not board outcomes.
    Draft rounds are freely editable as plans while the tournament is in progress and
    contribute nothing to standings.
  - **in progress (`in_progress`)**: the round has been started and at least one
    participant has no recorded outcome yet.
  - **completed (`completed`)**: the round has been started and every participant has a
    recorded outcome. A started round with only standalone outcomes, or with no
    participants, is completed immediately.
- Starting a draft round freezes the active roster as its participant snapshot. Every
  active player must appear exactly once on a board or as a standalone outcome, and no
  withdrawn player may be assigned. Starting a round does not require earlier rounds to
  be complete; later rounds may be started and recorded before earlier rounds finish.
- Completion is implicit: recording the last unresolved outcome (game, no-show pair, or
  standalone outcome) completes the round without a separate completion operation.
- Roster-status and repair changes do not silently rewrite a started round. Withdrawal
  removes pending unresolved entries as described below, and explicit repair may add
  active players to the participant snapshot.

## Boards, pairings, and immutability

- Board numbers are positive and unique within a round. A board always has exactly two
  different players and an optional `first_player_id` that must be one of those two
  players. Rounds store boards in ascending board-number order.
- Draft planning supports replacing the whole plan or granular board/standalone edits:
  add/remove boards, replace board players, renumber boards, set or clear the first
  player, and add/remove standalone outcomes. Draft editing is refused once the round has
  started (`RoundStateError`).
- Once a round has started, pairings and entries are immutable except through explicit
  operations:
  - record a first outcome on an unresolved board of an in-progress round;
  - record a no-show on an unresolved board of an in-progress round;
  - correct an actual game's scores or a bye/forfeit spread in a started or completed
    round (the pairing and orientation are preserved);
  - explicitly repair a started or completed round's non-game arrangement;
  - replace a board's bye/forfeit pair with a make-up game between the same players;
  - convert a recorded actual game into a bye/forfeit pair on the same board;
  - withdraw or reinstate a player, which only changes unresolved entries as described
    below.
- A repair (`repair_round`) replaces the round's boards and standalone outcomes and may
  expand the participant snapshot with active players who were not previously in the
  round. It can clear or re-pair non-game boards, add or remove standalone outcomes, and
  leave participants unpaired so they can be resolved later. It must respect the
  completed-game lock and cannot introduce a new `GameOutcome`; new actual games are
  entered with ordinary game-result operations once the board exists.
- **Completed-game lock:** a recorded actual game (`GameOutcome`) on a board is locked to
  its board number, player pair, orientation, and scores. A repair that removes or changes
  any of those raises `CompletedGameLockedError`. The score itself can be changed through
  `correct_game_result`, and the game can be converted to a bye/forfeit through the
  explicit disqualification conversion, but repair itself may not alter or drop it.
- No operation automatically re-pairs players or edits unrelated boards/rounds.
  Corrections, make-ups, conversions, withdrawals, and repairs affect only their named
  target (plus the withdrawal rules below), and later or unrelated pairings remain
  unchanged.

## No-shows, make-up games, and disqualification conversion

- A no-show is recorded as a board-level bye/forfeit pair: the present player receives the
  bye, the absent player receives the forfeit, and spreads use tournament defaults unless
  overridden.
- A missed board game can be made up later, including after later rounds have been
  paired, started, or completed. The original no-show remains a board-level bye/forfeit
  pair until `record_make_up_game` replaces that board's outcome with the actual game
  score between the same two players. The replacement preserves the board number, the
  two players, and the first-player orientation, requires a board that currently holds a
  `ByeForfeitOutcome`, and is allowed in a started or completed round while the tournament
  is in progress. Other rounds and their pairings are not changed; standings simply
  recalculate from the replaced outcome.
- Make-up replacement applies only to board-level bye/forfeit pairs. It cannot replace a
  standalone bye or forfeit, an unresolved board, or an existing game. If a board pairing
  was removed by withdrawal, use explicit repair to restore the board (adding a reinstated
  player to the participant snapshot as needed) and then enter the game with ordinary
  `record_game_result`; the restored board is not a bye/forfeit pair.
- Disqualification or other conversion of a recorded actual game to a bye/forfeit pair
  uses `convert_game_to_bye_forfeit` with the forfeiting player's ID. The other player
  becomes the bye player. The board number, player pair, and orientation are preserved,
  the outcome remains resolved so the round's status does not regress (a completed round
  stays completed), and spreads use tournament defaults unless overridden. Standings
  recalculate immediately. A converted board may later be replaced by a game
  through the make-up replacement operation, since it is then a board-level bye/forfeit
  pair.

## Withdrawal and re-entry

- Withdrawal is allowed only while the tournament is in progress and only for an active
  player; it changes the player's status to `withdrawn`. Withdrawing an already withdrawn
  player, or reinstating an already active player, raises `PlayerStatusError`. Both
  operations are refused outside an in-progress tournament
  (`TournamentNotInProgressError`).
- Withdrawal applies across the player's division rounds as follows:
  - **completed rounds** are left completely untouched, including recorded outcomes;
  - **in-progress started rounds** are left untouched when the withdrawing player is on a
    board whose outcome has already been recorded. Otherwise the player is removed from
    the round's participants, any board containing the player is removed, and any
    standalone outcome for the player is removed. With the default
    `opponents_get_bye=True`, the opponent from a removed unresolved board receives a
    standalone bye using the tournament's `default_bye_spread`. With
    `opponents_get_bye=False`, no bye is awarded and the opponent is left unpaired for
    manual repair or another outcome;
  - **draft rounds** have the withdrawn player's standalone outcome and any board
    containing the player removed, with the same opponent-bye choice using the tournament
    default bye spread. With `opponents_get_bye=False`, the opponent is left without an
    entry and the draft must be updated before starting.
- A withdrawing player is never awarded a new bye or forfeit for the removed entries.
  The player remains in the division roster and in standings, marked withdrawn, and
  retains any outcomes already recorded in completed or otherwise untouched rounds.
- Re-entry (`reinstate_player`) is status-only: it returns a withdrawn player to `active`
  without changing any round, restoring no removed board, and awarding no outcome.
  Completed rounds remain untouched. A future draft must include the now-active player
  before it can start.
- To bring a reinstated player into an older round, use `repair_round` explicitly with a
  new board or standalone outcome involving that active player. Repair adds the player to
  the round's participant snapshot and leaves any completed actual game locked; if the
  repair introduces an unresolved entry, the completed round becomes in progress again
  until that entry is resolved by ordinary game/no-show/standalone outcome entry.
- There is no automatic re-pairing on withdrawal or re-entry. A pairing removed by
  withdrawal is not restored automatically; explicit repair must recreate it before a
  game result can be entered.

## Tournament lifecycle, completion guard, and reopen

- Tournament statuses are `setup`, `in_progress`, and `completed`.
- During `setup`, tournament configuration (name, ruleset, planned rounds, default
  spreads), divisions, and roster are editable. Starting requires a non-empty ruleset
  reference and version, positive planned rounds, at least one division, and at least one
  player in every division. After starting, setup operations are refused with
  `TournamentNotInSetupError`.
- Completion requires the tournament to be in progress and every division to have every
  planned round `1..planned_rounds` present and containing only `completed` rounds. If
  any planned round is missing, draft, or in progress, `complete_tournament` raises
  `TournamentNotCompletableError` listing all reasons and changes nothing.
- While the tournament is `completed`, round operations, result entry/corrections,
  repairs, make-up/conversion operations, and withdrawal/re-entry are refused with
  `TournamentNotInProgressError`; setup changes remain refused. Completing an
  already-completed tournament raises `InvalidTransitionError`.
- `reopen_tournament` is allowed only from `completed` and moves the tournament back to
  `in_progress`. It preserves all rounds, participants, outcomes, and roster statuses,
  increments the state version, and records `tournament.reopen`. Corrections and
  event-day workflows are then allowed again; the full completion guard still applies
  when completing the tournament again.

## Standings and ranking

- Standings are derived per division on demand from the current tournament snapshot by
  the rules profile; there is no stored standings table or cached ranking. Querying
  standings does not change tournament state or audit history.
- Standings include every player in the division roster, including withdrawn players and
  players with no outcomes. Players without outcomes receive zero games, zero points,
  and zero spread.
- Round and outcome contribution:
  - draft rounds are skipped entirely;
  - in started or completed rounds, every recorded outcome counts immediately, even
    while other boards in the same round are unresolved;
  - unresolved boards contribute nothing for either player;
  - standalone outcomes count once the round has been started;
  - all divisions are independent and have separate standings.
- Each row tracks `wins`, `draws`, `losses`, `byes`, `forfeits`, `games_played`
  (`wins + draws + losses`), `points_half_units`, and signed cumulative `spread`.
  `points` is derived exactly as `Decimal(points_half_units) / Decimal(2)` so half points
  are exact.
- Sort order is:
  1. total points descending;
  2. cumulative spread descending;
  3. division display number ascending;
  4. stable player ID ascending as the final display fallback.
- Ranking uses standard competition ranking on equal points and spread: players equal on
  both points and spread share the same rank, and the next distinct record skips the
  occupied ranks (for example ranks `1, 2, 2, 4`). Display number and player ID only order
  the rows for display; they do not break the shared rank.
- Standings rows include rank, player ID, division display number, player name, player
  status, the counters above, half-point units, and spread.

## Deliberate limitations

- No prize ranking or prize categories are implemented; standings expose one competition
  ranking by points and cumulative spread only.
- No automatic re-pairing occurs after withdrawal, correction, repair, make-up, or
  conversion, and no pairing generation or pairing strategy is implemented. Boards are
  entered manually.
- No ratings are calculated, stored as results, or submitted; the roster rating field is
  informational only.
- Standings are derived on demand and are not stored. Tournament state, including
  rounds, boards, participants, and outcomes, is persisted in the tournament snapshot,
  and every successful change is recorded in the audit history.
- Only the `wespa 0.1` scoring profile is registered. Reports, simulations, and other
  rules profiles are outside this profile.
