"""Application operations and queries for one opened tournament."""

import hashlib
from collections.abc import Sequence

from dornkirk.application.audit import AuditDetails, AuditEntry, AuditValue, RequestContext
from dornkirk.application.pairing import (
    PairingOptions,
    build_pairing_request,
    generate_pairing,
    translate_pairing_result,
)
from dornkirk.application.protocols import Clock, IdGenerator, SystemClock, Uuid4IdGenerator
from dornkirk.application.repository import TournamentRepository
from dornkirk.domain import (
    Board,
    BoardNotFoundError,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    DivisionNotFoundError,
    GameOutcome,
    InvalidValueError,
    PairingProvenance,
    Player,
    PlayerDetails,
    PlayerId,
    PlayerNotFoundError,
    Round,
    RoundNotFoundError,
    RoundStateError,
    RoundStatus,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
    TournamentNotInProgressError,
    TournamentStatus,
)
from dornkirk.pairing import StrategyRef, serialize_request
from dornkirk.rules import DivisionStandings, calculate_standings


class TournamentService:
    """Coordinate tournament changes, audit records, and storage transactions."""

    def __init__(
        self,
        repository: TournamentRepository,
        *,
        clock: Clock | None = None,
        id_generator: IdGenerator | None = None,
    ) -> None:
        self._repository = repository
        self._clock: Clock = SystemClock() if clock is None else clock
        self._id_generator: IdGenerator = (
            Uuid4IdGenerator() if id_generator is None else id_generator
        )

    def create_tournament(
        self,
        *,
        name: str,
        ruleset: RulesetRef,
        planned_rounds: int,
        context: RequestContext,
        default_bye_spread: int = 100,
        default_forfeit_spread: int = -100,
    ) -> Tournament:
        """Create a tournament at version 1 and record its creation."""
        tournament = Tournament.create(
            id=self._id_generator.new_tournament_id(),
            name=name,
            ruleset=ruleset,
            planned_rounds=planned_rounds,
            default_bye_spread=default_bye_spread,
            default_forfeit_spread=default_forfeit_spread,
        )
        details: AuditDetails = (
            ("name", tournament.name),
            ("ruleset_identifier", tournament.ruleset.identifier),
            ("ruleset_version", tournament.ruleset.version),
            ("planned_rounds", tournament.planned_rounds),
            ("default_bye_spread", tournament.default_bye_spread),
            ("default_forfeit_spread", tournament.default_forfeit_spread),
        )
        audit_entry = self._audit_entry(tournament, "tournament.create", context, details)
        self._repository.create(tournament, audit_entry)
        return tournament

    def reconfigure_tournament(
        self,
        *,
        context: RequestContext,
        name: str | None = None,
        ruleset: RulesetRef | None = None,
        planned_rounds: int | None = None,
        default_bye_spread: int | None = None,
        default_forfeit_spread: int | None = None,
    ) -> Tournament:
        """Change editable tournament configuration during setup."""
        current = self._repository.get()
        updated = current.reconfigure(
            name=name,
            ruleset=ruleset,
            planned_rounds=planned_rounds,
            default_bye_spread=default_bye_spread,
            default_forfeit_spread=default_forfeit_spread,
        )
        changed: list[tuple[str, AuditValue]] = []
        if name is not None:
            changed.append(("name", updated.name))
        if ruleset is not None:
            changed.append(("ruleset_identifier", updated.ruleset.identifier))
            changed.append(("ruleset_version", updated.ruleset.version))
        if planned_rounds is not None:
            changed.append(("planned_rounds", updated.planned_rounds))
        if default_bye_spread is not None:
            changed.append(("default_bye_spread", updated.default_bye_spread))
        if default_forfeit_spread is not None:
            changed.append(("default_forfeit_spread", updated.default_forfeit_spread))
        details: AuditDetails = tuple(changed)
        return self._commit(current, updated, "tournament.reconfigure", context, details)

    def add_division(self, name: str, *, context: RequestContext) -> Tournament:
        """Add a division during setup."""
        current = self._repository.get()
        division_id = self._id_generator.new_division_id()
        updated = current.add_division(division_id, name)
        division = self._find_division(updated, division_id)
        details: AuditDetails = (
            ("division_id", str(division.id)),
            ("name", division.name),
        )
        return self._commit(current, updated, "division.add", context, details)

    def rename_division(
        self,
        division_id: DivisionId,
        name: str,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Rename a division during setup."""
        current = self._repository.get()
        updated = current.rename_division(division_id, name)
        division = self._find_division(updated, division_id)
        details: AuditDetails = (
            ("division_id", str(division_id)),
            ("name", division.name),
        )
        return self._commit(current, updated, "division.rename", context, details)

    def remove_division(
        self,
        division_id: DivisionId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove an empty division during setup."""
        current = self._repository.get()
        updated = current.remove_division(division_id)
        details: AuditDetails = (("division_id", str(division_id)),)
        return self._commit(current, updated, "division.remove", context, details)

    def reorder_divisions(
        self,
        division_ids: Sequence[DivisionId],
        *,
        context: RequestContext,
    ) -> Tournament:
        """Set division display order."""
        current = self._repository.get()
        requested = tuple(division_ids)
        updated = current.reorder_divisions(requested)
        details: AuditDetails = (
            ("division_ids", tuple(str(division_id) for division_id in requested)),
        )
        return self._commit(current, updated, "division.reorder", context, details)

    def add_player(
        self,
        division_id: DivisionId,
        details: PlayerDetails,
        *,
        context: RequestContext,
        display_number: int | None = None,
    ) -> Tournament:
        """Add a player, assigning the lowest free number when omitted."""
        current = self._repository.get()
        division = self._find_division(current, division_id)
        number = self._next_available_number(division) if display_number is None else display_number
        player_id = self._id_generator.new_player_id()
        updated = current.add_player(division_id, player_id, number, details)
        audit_details: AuditDetails = (
            ("division_id", str(division_id)),
            ("player_id", str(player_id)),
            ("display_number", number),
            ("name", details.name),
            ("wespa_id", details.wespa_id),
            ("rating", details.rating),
            ("country", details.country),
        )
        return self._commit(current, updated, "player.add", context, audit_details)

    def update_player(
        self,
        player_id: PlayerId,
        details: PlayerDetails,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace a player's editable details during setup."""
        current = self._repository.get()
        updated = current.update_player(player_id, details)
        audit_details: AuditDetails = (
            ("player_id", str(player_id)),
            ("name", details.name),
            ("wespa_id", details.wespa_id),
            ("rating", details.rating),
            ("country", details.country),
        )
        return self._commit(current, updated, "player.update", context, audit_details)

    def move_player(
        self,
        player_id: PlayerId,
        target_division_id: DivisionId,
        *,
        context: RequestContext,
        display_number: int | None = None,
    ) -> Tournament:
        """Move a player between divisions, optionally auto-assigning a number."""
        current = self._repository.get()
        if display_number is None:
            self._find_player_division(current, player_id)
            target = self._find_division(current, target_division_id)
            number = self._next_available_number(target, exclude_player_id=player_id)
        else:
            number = display_number

        updated = current.move_player(player_id, target_division_id, number)
        source = self._find_player_division(current, player_id)
        audit_details: AuditDetails = (
            ("player_id", str(player_id)),
            ("from_division_id", str(source.id)),
            ("to_division_id", str(target_division_id)),
            ("display_number", number),
        )
        return self._commit(current, updated, "player.move", context, audit_details)

    def renumber_player(
        self,
        player_id: PlayerId,
        display_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Change a player's display number within their current division."""
        current = self._repository.get()
        updated = current.renumber_player(player_id, display_number)
        division = self._find_player_division(updated, player_id)
        details: AuditDetails = (
            ("player_id", str(player_id)),
            ("division_id", str(division.id)),
            ("display_number", display_number),
        )
        return self._commit(current, updated, "player.renumber", context, details)

    def remove_player(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a player during setup without renumbering others."""
        current = self._repository.get()
        updated = current.remove_player(player_id)
        division = self._find_player_division(current, player_id)
        details: AuditDetails = (
            ("player_id", str(player_id)),
            ("division_id", str(division.id)),
        )
        return self._commit(current, updated, "player.remove", context, details)

    def start_tournament(self, *, context: RequestContext) -> Tournament:
        """Start a ready tournament."""
        current = self._repository.get()
        updated = current.start()
        details: AuditDetails = (("status", updated.status.value),)
        return self._commit(current, updated, "tournament.start", context, details)

    def complete_tournament(self, *, context: RequestContext) -> Tournament:
        """Complete a tournament once every planned round is completed."""
        current = self._repository.get()
        updated = current.complete()
        details: AuditDetails = (("status", updated.status.value),)
        return self._commit(current, updated, "tournament.complete", context, details)

    def reopen_tournament(self, *, context: RequestContext) -> Tournament:
        """Reopen a completed tournament for corrections and event-day workflows."""
        current = self._repository.get()
        updated = current.reopen()
        details: AuditDetails = (
            ("before_status", current.status.value),
            ("after_status", updated.status.value),
        )
        return self._commit(current, updated, "tournament.reopen", context, details)

    def withdraw_player(
        self,
        player_id: PlayerId,
        *,
        opponents_get_bye: bool = True,
        context: RequestContext,
    ) -> Tournament:
        """Withdraw a player from unresolved entries, optionally awarding opponent byes."""
        current = self._repository.get()
        updated = current.withdraw_player(player_id, opponents_get_bye=opponents_get_bye)
        before_division = self._find_player_division(current, player_id)
        after_division = self._find_player_division(updated, player_id)
        before_player = _find_player(before_division, player_id)
        after_player = _find_player(after_division, player_id)
        (
            affected_rounds,
            removed_boards,
            removed_standalone_outcomes,
            awarded_byes,
        ) = _withdrawal_changes(before_division, after_division)
        details: AuditDetails = (
            ("player_id", str(player_id)),
            ("division_id", str(before_division.id)),
            ("before_status", before_player.status.value),
            ("after_status", after_player.status.value),
            ("opponents_get_bye", opponents_get_bye),
            ("affected_rounds", affected_rounds),
            ("removed_boards", removed_boards),
            ("removed_standalone_outcomes", removed_standalone_outcomes),
            ("awarded_byes", awarded_byes),
        )
        return self._commit(current, updated, "player.withdraw", context, details)

    def reinstate_player(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Make a withdrawn player active again for future pairings and repairs."""
        current = self._repository.get()
        updated = current.reinstate_player(player_id)
        before_division = self._find_player_division(current, player_id)
        after_division = self._find_player_division(updated, player_id)
        before_player = _find_player(before_division, player_id)
        after_player = _find_player(after_division, player_id)
        details: AuditDetails = (
            ("player_id", str(player_id)),
            ("division_id", str(before_division.id)),
            ("before_status", before_player.status.value),
            ("after_status", after_player.status.value),
        )
        return self._commit(current, updated, "player.reinstate", context, details)

    def create_round(
        self,
        division_id: DivisionId,
        *,
        context: RequestContext,
        round_number: int | None = None,
    ) -> Tournament:
        """Create the next draft round in a division."""
        current = self._repository.get()
        updated = current.create_round(division_id, round_number)
        after_round = self._require_round(
            updated, division_id, len(self._find_division(updated, division_id).rounds)
        )
        details = tuple(
            _round_transition_details(None, after_round, division_id, after_round.number)
        )
        return self._commit(current, updated, "round.create", context, details)

    def set_draft_round(
        self,
        division_id: DivisionId,
        round_number: int,
        boards: Sequence[Board],
        standalone_outcomes: Sequence[StandaloneOutcome] = (),
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace the complete pairing plan of a draft round."""
        current = self._repository.get()
        updated = current.set_draft_round(division_id, round_number, boards, standalone_outcomes)
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        details = tuple(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        return self._commit(current, updated, "round.draft.replace", context, details)

    def pair_round(
        self,
        division_id: DivisionId,
        round_number: int,
        strategy: StrategyRef,
        options: PairingOptions,
        *,
        context: RequestContext,
        seed: int | None = None,
    ) -> Tournament:
        """Generate, validate, and persist a draft pairing with provenance."""
        current = self._repository.get()
        if current.status is not TournamentStatus.IN_PROGRESS:
            raise TournamentNotInProgressError("pair a round", current.status.value)
        division = self._find_division(current, division_id)
        before_round = self._require_round(current, division_id, round_number)
        if before_round.status is not RoundStatus.DRAFT:
            raise RoundStateError("pair a round", before_round.number, before_round.status.value)

        request = build_pairing_request(
            current,
            division,
            before_round,
            strategy=strategy,
            options=options,
            seed=seed,
        )
        result = generate_pairing(request)
        input_snapshot = serialize_request(request)
        boards, standalone_outcomes = translate_pairing_result(
            result,
            division=division,
            default_bye_spread=current.default_bye_spread,
        )
        provenance = PairingProvenance(
            ruleset=current.ruleset,
            strategy_identifier=strategy.identifier,
            strategy_version=strategy.version,
            input_snapshot=input_snapshot,
            seed=seed,
        )
        updated = current.set_paired_draft_round(
            division_id,
            round_number,
            boards,
            standalone_outcomes,
            provenance,
        )
        after_round = self._require_round(updated, division_id, round_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("strategy_identifier", strategy.identifier),
                ("strategy_version", strategy.version),
                ("ruleset_identifier", current.ruleset.identifier),
                ("ruleset_version", current.ruleset.version),
                ("seed", seed),
                (
                    "input_snapshot_sha256",
                    hashlib.sha256(input_snapshot.encode("utf-8")).hexdigest(),
                ),
            )
        )
        return self._commit(current, updated, "round.pair", context, tuple(details))

    def add_draft_board(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        player_1_id: PlayerId,
        player_2_id: PlayerId,
        *,
        context: RequestContext,
        first_player_id: PlayerId | None = None,
    ) -> Tournament:
        """Add a board to a draft round."""
        current = self._repository.get()
        updated = current.add_draft_board(
            division_id,
            round_number,
            board_number,
            player_1_id,
            player_2_id,
            first_player_id=first_player_id,
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("board_number", board_number),
                ("player_1_id", str(player_1_id)),
                ("player_2_id", str(player_2_id)),
                (
                    "first_player_id",
                    None if first_player_id is None else str(first_player_id),
                ),
            )
        )
        return self._commit(current, updated, "round.board.add", context, tuple(details))

    def remove_draft_board(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a board from a draft round."""
        current = self._repository.get()
        updated = current.remove_draft_board(division_id, round_number, board_number)
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("board_number", board_number),
                ("player_1_id", str(before_board.players[0])),
                ("player_2_id", str(before_board.players[1])),
                (
                    "first_player_id",
                    (
                        None
                        if before_board.first_player_id is None
                        else str(before_board.first_player_id)
                    ),
                ),
            )
        )
        return self._commit(current, updated, "round.board.remove", context, tuple(details))

    def set_draft_board_players(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        player_1_id: PlayerId,
        player_2_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace the players on a draft board."""
        current = self._repository.get()
        updated = current.set_draft_board_players(
            division_id, round_number, board_number, player_1_id, player_2_id
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("board_number", board_number),
                (
                    "before_players",
                    (str(before_board.players[0]), str(before_board.players[1])),
                ),
                ("after_players", (str(after_board.players[0]), str(after_board.players[1]))),
                (
                    "before_first_player_id",
                    (
                        None
                        if before_board.first_player_id is None
                        else str(before_board.first_player_id)
                    ),
                ),
                (
                    "after_first_player_id",
                    (
                        None
                        if after_board.first_player_id is None
                        else str(after_board.first_player_id)
                    ),
                ),
            )
        )
        return self._commit(current, updated, "round.board.set_players", context, tuple(details))

    def set_draft_board_number(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        new_board_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Change a draft board's number."""
        current = self._repository.get()
        updated = current.set_draft_board_number(
            division_id, round_number, board_number, new_board_number
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("before_board_number", board_number),
                ("after_board_number", new_board_number),
            )
        )
        return self._commit(current, updated, "round.board.set_number", context, tuple(details))

    def set_draft_board_first_player(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        first_player_id: PlayerId | None,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Set or clear a draft board's optional first player."""
        current = self._repository.get()
        updated = current.set_draft_board_first_player(
            division_id, round_number, board_number, first_player_id
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("board_number", board_number),
                (
                    "players",
                    (str(after_board.players[0]), str(after_board.players[1])),
                ),
                (
                    "before_first_player_id",
                    (
                        None
                        if before_board.first_player_id is None
                        else str(before_board.first_player_id)
                    ),
                ),
                (
                    "after_first_player_id",
                    (
                        None
                        if after_board.first_player_id is None
                        else str(after_board.first_player_id)
                    ),
                ),
            )
        )
        return self._commit(
            current, updated, "round.board.set_first_player", context, tuple(details)
        )

    def add_draft_standalone_outcome(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
        kind: StandaloneOutcomeKind,
        *,
        context: RequestContext,
        spread: int | None = None,
    ) -> Tournament:
        """Add a standalone bye or forfeit to a draft round."""
        current = self._repository.get()
        updated = current.add_draft_standalone_outcome(
            division_id, round_number, player_id, kind, spread
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        after_outcome = _find_standalone_outcome(after_round, division_id, round_number, player_id)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("player_id", str(player_id)),
                ("kind", after_outcome.kind.value),
                ("before_spread", None),
                ("after_spread", after_outcome.spread),
            )
        )
        return self._commit(current, updated, "round.standalone.add", context, tuple(details))

    def remove_draft_standalone_outcome(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a standalone bye or forfeit from a draft round."""
        current = self._repository.get()
        updated = current.remove_draft_standalone_outcome(division_id, round_number, player_id)
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_outcome = _find_standalone_outcome(
            before_round, division_id, round_number, player_id
        )
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("player_id", str(player_id)),
                ("kind", before_outcome.kind.value),
                ("before_spread", before_outcome.spread),
                ("after_spread", None),
            )
        )
        return self._commit(current, updated, "round.standalone.remove", context, tuple(details))

    def start_round(
        self,
        division_id: DivisionId,
        round_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Start a draft round once it covers the active roster."""
        current = self._repository.get()
        updated = current.start_round(division_id, round_number)
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        details = tuple(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        return self._commit(current, updated, "round.start", context, details)

    def record_game_result(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        score_1: int,
        score_2: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Record an actual game result on an unresolved board."""
        current = self._repository.get()
        updated = current.record_game_result(
            division_id, round_number, board_number, score_1, score_2
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.append(("board_number", board_number))
        details.extend(_board_outcome_details("before", before_board))
        details.extend(_board_outcome_details("after", after_board))
        return self._commit(current, updated, "result.game.record", context, tuple(details))

    def record_no_show(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        absent_player_id: PlayerId,
        *,
        context: RequestContext,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
    ) -> Tournament:
        """Record a no-show as a bye/forfeit pair, optionally overriding spreads."""
        current = self._repository.get()
        updated = current.record_no_show(
            division_id,
            round_number,
            board_number,
            absent_player_id,
            bye_spread=bye_spread,
            forfeit_spread=forfeit_spread,
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        after_outcome = after_board.outcome
        if not isinstance(after_outcome, ByeForfeitOutcome):
            raise InvalidValueError(
                "board_number",
                f"board {board_number} does not contain a bye/forfeit result",
            )
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("board_number", board_number),
                ("absent_player_id", str(absent_player_id)),
                ("bye_player_id", str(after_outcome.bye_player_id)),
            )
        )
        details.extend(_board_outcome_details("before", before_board))
        details.extend(_board_outcome_details("after", after_board))
        return self._commit(current, updated, "result.no_show.record", context, tuple(details))

    def correct_game_result(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        score_1: int,
        score_2: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Correct an actual game's scores in a started or completed round."""
        current = self._repository.get()
        updated = current.correct_game_result(
            division_id, round_number, board_number, score_1, score_2
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.append(("board_number", board_number))
        details.extend(_board_outcome_details("before", before_board))
        details.extend(_board_outcome_details("after", after_board))
        return self._commit(current, updated, "result.game.correct", context, tuple(details))

    def correct_bye_forfeit_spread(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        *,
        context: RequestContext,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
    ) -> Tournament:
        """Correct one or both spreads of a board-level bye/forfeit outcome."""
        current = self._repository.get()
        updated = current.correct_bye_forfeit_spread(
            division_id,
            round_number,
            board_number,
            bye_spread=bye_spread,
            forfeit_spread=forfeit_spread,
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.append(("board_number", board_number))
        details.extend(_board_outcome_details("before", before_board))
        details.extend(_board_outcome_details("after", after_board))
        return self._commit(
            current, updated, "result.bye_forfeit.correct_spread", context, tuple(details)
        )

    def correct_standalone_outcome_spread(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
        spread: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Correct a standalone bye/forfeit spread in a started or completed round."""
        current = self._repository.get()
        updated = current.correct_standalone_outcome_spread(
            division_id, round_number, player_id, spread
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_outcome = _find_standalone_outcome(
            before_round, division_id, round_number, player_id
        )
        after_outcome = _find_standalone_outcome(after_round, division_id, round_number, player_id)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("player_id", str(player_id)),
                ("before_kind", before_outcome.kind.value),
                ("after_kind", after_outcome.kind.value),
                ("before_spread", before_outcome.spread),
                ("after_spread", after_outcome.spread),
            )
        )
        return self._commit(
            current, updated, "result.standalone.correct_spread", context, tuple(details)
        )

    def repair_round(
        self,
        division_id: DivisionId,
        round_number: int,
        boards: Sequence[Board],
        standalone_outcomes: Sequence[StandaloneOutcome] = (),
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace a started or completed round's non-game arrangements."""
        current = self._repository.get()
        updated = current.repair_round(division_id, round_number, boards, standalone_outcomes)
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        details = tuple(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        return self._commit(current, updated, "round.repair", context, details)

    def record_make_up_game(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        score_1: int,
        score_2: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace a board's bye/forfeit pair with the make-up game between its players."""
        current = self._repository.get()
        updated = current.replace_no_show_with_game(
            division_id, round_number, board_number, score_1, score_2
        )
        before_round = self._require_round(current, division_id, round_number)
        after_round = self._require_round(updated, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.append(("board_number", board_number))
        details.extend(_board_outcome_details("before", before_board))
        details.extend(_board_outcome_details("after", after_board))
        return self._commit(current, updated, "result.make_up.record", context, tuple(details))

    def convert_game_to_bye_forfeit(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        forfeiting_player_id: PlayerId,
        *,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
        context: RequestContext,
    ) -> Tournament:
        """Convert a recorded game to a bye/forfeit pair, preserving board identity."""
        current = self._repository.get()
        if current.status is not TournamentStatus.IN_PROGRESS:
            raise TournamentNotInProgressError(
                "convert a game to a bye/forfeit result", current.status.value
            )
        before_round = self._require_round(current, division_id, round_number)
        before_board = _find_board(before_round, division_id, round_number, board_number)
        if before_round.status is RoundStatus.DRAFT:
            raise RoundStateError(
                "convert a game to a bye/forfeit result",
                before_round.number,
                before_round.status.value,
            )
        if not isinstance(before_board.outcome, GameOutcome):
            raise InvalidValueError(
                "board_number",
                f"board {before_board.number} does not contain a recorded game result",
            )
        if forfeiting_player_id not in before_board.players:
            raise InvalidValueError(
                "forfeiting_player_id", "must be one of the players on the board"
            )
        bye_player_id = (
            before_board.players[1]
            if before_board.players[0] == forfeiting_player_id
            else before_board.players[0]
        )
        updated = current.replace_game_with_no_show(
            division_id,
            round_number,
            board_number,
            bye_player_id,
            bye_spread=bye_spread,
            forfeit_spread=forfeit_spread,
        )
        after_round = self._require_round(updated, division_id, round_number)
        after_board = _find_board(after_round, division_id, round_number, board_number)
        details = list(
            _round_transition_details(before_round, after_round, division_id, round_number)
        )
        details.extend(
            (
                ("board_number", board_number),
                ("forfeiting_player_id", str(forfeiting_player_id)),
                ("bye_player_id", str(bye_player_id)),
            )
        )
        details.extend(_board_outcome_details("before", before_board))
        details.extend(_board_outcome_details("after", after_board))
        return self._commit(
            current, updated, "result.game.convert_to_bye_forfeit", context, tuple(details)
        )

    def get_round(self, division_id: DivisionId, round_number: int) -> Round:
        """Return one round from a division."""
        tournament = self._repository.get()
        return self._require_round(tournament, division_id, round_number)

    def get_division_rounds(self, division_id: DivisionId) -> tuple[Round, ...]:
        """Return all rounds in a division in round order."""
        tournament = self._repository.get()
        return self._find_division(tournament, division_id).rounds

    def get_division_standings(self, division_id: DivisionId) -> DivisionStandings:
        """Compute current standings for one division through the rules profile."""
        tournament = self._repository.get()
        return calculate_standings(tournament, division_id)

    def get_tournament(self) -> Tournament:
        """Return the current immutable tournament snapshot."""
        return self._repository.get()

    def audit_history(self) -> tuple[AuditEntry, ...]:
        """Return audit entries in ascending version order."""
        return self._repository.audit_history()

    def _commit(
        self,
        current: Tournament,
        updated: Tournament,
        operation: str,
        context: RequestContext,
        details: AuditDetails,
    ) -> Tournament:
        audit_entry = self._audit_entry(updated, operation, context, details)
        self._repository.save(
            updated,
            expected_version=current.state_version,
            audit_entry=audit_entry,
        )
        return updated

    def _audit_entry(
        self,
        tournament: Tournament,
        operation: str,
        context: RequestContext,
        details: AuditDetails,
    ) -> AuditEntry:
        return AuditEntry(
            version=tournament.state_version,
            timestamp=self._clock.now(),
            operation=operation,
            actor=context.actor,
            source=context.source,
            details=details,
        )

    @staticmethod
    def _find_division(tournament: Tournament, division_id: DivisionId) -> Division:
        for division in tournament.divisions:
            if division.id == division_id:
                return division
        raise DivisionNotFoundError(division_id)

    @classmethod
    def _require_round(
        cls, tournament: Tournament, division_id: DivisionId, round_number: int
    ) -> Round:
        division = cls._find_division(tournament, division_id)
        for round_ in division.rounds:
            if round_.number == round_number:
                return round_
        raise RoundNotFoundError(division_id, round_number)

    @staticmethod
    def _find_player_division(tournament: Tournament, player_id: PlayerId) -> Division:
        for division in tournament.divisions:
            for player in division.players:
                if player.id == player_id:
                    return division
        raise PlayerNotFoundError(player_id)

    @staticmethod
    def _next_available_number(
        division: Division,
        *,
        exclude_player_id: PlayerId | None = None,
    ) -> int:
        used = {
            player.display_number for player in division.players if player.id != exclude_player_id
        }
        number = 1
        while number in used:
            number += 1
        return number


def _outcome_type(outcome: GameOutcome | ByeForfeitOutcome | None) -> str | None:
    if outcome is None:
        return None
    if isinstance(outcome, GameOutcome):
        return "game"
    return "bye_forfeit"


def _outcome_token(outcome: GameOutcome | ByeForfeitOutcome | None) -> str:
    if outcome is None:
        return "none"
    if isinstance(outcome, GameOutcome):
        return f"game:{outcome.score_1}-{outcome.score_2}"
    return f"bye_forfeit:{outcome.bye_player_id}:{outcome.bye_spread}:{outcome.forfeit_spread}"


def _board_token(board: Board) -> str:
    first_player = "none" if board.first_player_id is None else str(board.first_player_id)
    return (
        f"board={board.number};players={board.players[0]},{board.players[1]};"
        f"first={first_player};outcome={_outcome_token(board.outcome)}"
    )


def _standalone_token(outcome: StandaloneOutcome) -> str:
    return f"player={outcome.player_id};kind={outcome.kind.value};spread={outcome.spread}"


def _participants_value(round_: Round | None) -> tuple[str, ...] | None:
    if round_ is None or round_.participants is None:
        return None
    return tuple(str(player_id) for player_id in round_.participants)


def _participants_token(round_: Round) -> str:
    if round_.participants is None:
        return "none"
    return ",".join(str(player_id) for player_id in round_.participants)


def _withdrawal_changes(
    before: Division,
    after: Division,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    affected_rounds: list[str] = []
    removed_boards: list[str] = []
    removed_standalone_outcomes: list[str] = []
    awarded_byes: list[str] = []
    for before_round, after_round in zip(before.rounds, after.rounds, strict=True):
        if before_round == after_round:
            continue
        affected_rounds.append(
            f"round={before_round.number};"
            f"before_status={before_round.status.value};"
            f"after_status={after_round.status.value};"
            f"before_participants={_participants_token(before_round)};"
            f"after_participants={_participants_token(after_round)}"
        )
        after_boards = {board.number: board for board in after_round.boards}
        for board in before_round.boards:
            if after_boards.get(board.number) != board:
                removed_boards.append(f"round={before_round.number};{_board_token(board)}")
        after_standalone = set(after_round.standalone_outcomes)
        for outcome in before_round.standalone_outcomes:
            if outcome not in after_standalone:
                removed_standalone_outcomes.append(
                    f"round={before_round.number};{_standalone_token(outcome)}"
                )
        before_standalone = set(before_round.standalone_outcomes)
        for outcome in after_round.standalone_outcomes:
            if outcome not in before_standalone:
                awarded_byes.append(f"round={after_round.number};{_standalone_token(outcome)}")
    return (
        tuple(affected_rounds),
        tuple(removed_boards),
        tuple(removed_standalone_outcomes),
        tuple(awarded_byes),
    )


def _round_transition_details(
    before: Round | None,
    after: Round | None,
    division_id: DivisionId,
    round_number: int,
) -> list[tuple[str, AuditValue]]:
    return [
        ("division_id", str(division_id)),
        ("round_number", round_number),
        ("before_status", None if before is None else before.status.value),
        ("after_status", None if after is None else after.status.value),
        ("before_participants", _participants_value(before)),
        ("after_participants", _participants_value(after)),
        (
            "before_boards",
            () if before is None else tuple(_board_token(board) for board in before.boards),
        ),
        (
            "after_boards",
            () if after is None else tuple(_board_token(board) for board in after.boards),
        ),
        (
            "before_standalone_outcomes",
            (
                ()
                if before is None
                else tuple(_standalone_token(item) for item in before.standalone_outcomes)
            ),
        ),
        (
            "after_standalone_outcomes",
            (
                ()
                if after is None
                else tuple(_standalone_token(item) for item in after.standalone_outcomes)
            ),
        ),
    ]


def _board_outcome_details(prefix: str, board: Board) -> list[tuple[str, AuditValue]]:
    outcome = board.outcome
    game = outcome if isinstance(outcome, GameOutcome) else None
    bye_forfeit = outcome if isinstance(outcome, ByeForfeitOutcome) else None
    return [
        (f"{prefix}_outcome_type", _outcome_type(outcome)),
        (f"{prefix}_player_1_id", str(board.players[0])),
        (f"{prefix}_player_2_id", str(board.players[1])),
        (
            f"{prefix}_first_player_id",
            None if board.first_player_id is None else str(board.first_player_id),
        ),
        (f"{prefix}_score_1", None if game is None else game.score_1),
        (f"{prefix}_score_2", None if game is None else game.score_2),
        (
            f"{prefix}_bye_player_id",
            None if bye_forfeit is None else str(bye_forfeit.bye_player_id),
        ),
        (f"{prefix}_bye_spread", None if bye_forfeit is None else bye_forfeit.bye_spread),
        (
            f"{prefix}_forfeit_spread",
            None if bye_forfeit is None else bye_forfeit.forfeit_spread,
        ),
    ]


def _find_player(division: Division, player_id: PlayerId) -> Player:
    for player in division.players:
        if player.id == player_id:
            return player
    raise PlayerNotFoundError(player_id)


def _find_board(
    round_: Round,
    division_id: DivisionId,
    round_number: int,
    board_number: int,
) -> Board:
    for board in round_.boards:
        if board.number == board_number:
            return board
    raise BoardNotFoundError(division_id, round_number, board_number)


def _find_standalone_outcome(
    round_: Round,
    division_id: DivisionId,
    round_number: int,
    player_id: PlayerId,
) -> StandaloneOutcome:
    for outcome in round_.standalone_outcomes:
        if outcome.player_id == player_id:
            return outcome
    raise InvalidValueError(
        "player_id",
        f"player {player_id} has no standalone outcome in round {round_number} "
        f"of division {division_id}",
    )
