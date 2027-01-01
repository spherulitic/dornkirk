"""Application operations and queries for one opened tournament."""

from collections.abc import Sequence
from datetime import datetime

from dornkirk.application.audit import AuditDetails, AuditEntry, RequestContext
from dornkirk.application.errors import TournamentNotFoundError
from dornkirk.application.pairing import PairingOptions
from dornkirk.application.plan import TournamentPlanView, derive_tournament_plan_view
from dornkirk.application.planning import (
    MutationPlan,
    commit_mutation_plan,
    find_division,
    plan_mutation,
    require_round,
)
from dornkirk.application.protocols import Clock, IdGenerator, SystemClock, Uuid4IdGenerator
from dornkirk.application.registry import (
    AddDivisionInput,
    AddDraftBoardInput,
    AddDraftStandaloneOutcomeInput,
    AddPlayerInput,
    AddWespaPlayerInput,
    ApplyWespaPlayerRecordInput,
    AssignPlayerBoardInput,
    ClearPlayerBoardInput,
    CompleteTournamentInput,
    ConvertGameToByeForfeitInput,
    CorrectByeForfeitSpreadInput,
    CorrectGameResultInput,
    CorrectStandaloneOutcomeSpreadInput,
    CreateRoundInput,
    CreateTournamentInput,
    MarkPlayerNewUnratedInput,
    MovePlayerInput,
    PairRoundInput,
    PrepareTournamentInput,
    ReconfigureTournamentInput,
    RecordGameResultInput,
    RecordMakeUpGameInput,
    RecordNoShowInput,
    ReinstatePlayerInput,
    RemoveDivisionInput,
    RemoveDraftBoardInput,
    RemoveDraftStandaloneOutcomeInput,
    RemovePlayerInput,
    RenameDivisionInput,
    RenumberPlayerInput,
    ReopenTournamentInput,
    ReorderDivisionsInput,
    RepairRoundInput,
    SetDraftBoardFirstPlayerInput,
    SetDraftBoardNumberInput,
    SetDraftBoardPlayersInput,
    SetDraftRoundInput,
    StartRoundInput,
    StartTournamentInput,
    UpdatePlayerInput,
    WithdrawPlayerInput,
)
from dornkirk.application.repository import TournamentRepository
from dornkirk.domain import (
    Board,
    DivisionId,
    PlayerDetails,
    PlayerId,
    Round,
    RulesetRef,
    StandaloneOutcome,
    StandaloneOutcomeKind,
    Tournament,
)
from dornkirk.pairing import StrategyRef
from dornkirk.rules import DivisionStandings, calculate_standings
from dornkirk.tournament_plan import TournamentPlan
from dornkirk.wespa import WespaPlayerRecord


class TournamentService:
    """Coordinate tournament changes, audit records, and storage transactions.

    Direct mutation methods plan the change through the same pure planners used by
    registry-backed previews, then commit the stored plan through one shared
    expected-version commit path.
    """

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
        return self._execute(
            "create_tournament",
            CreateTournamentInput(
                name=name,
                ruleset=ruleset,
                planned_rounds=planned_rounds,
                default_bye_spread=default_bye_spread,
                default_forfeit_spread=default_forfeit_spread,
            ),
            context,
        )

    def prepare_tournament(
        self,
        plan: TournamentPlan,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Create a setup-stage tournament at version 1 from a validated plan."""
        return self._execute(
            "prepare_tournament",
            PrepareTournamentInput(plan=plan),
            context,
        )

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
        return self._execute(
            "reconfigure_tournament",
            ReconfigureTournamentInput(
                name=name,
                ruleset=ruleset,
                planned_rounds=planned_rounds,
                default_bye_spread=default_bye_spread,
                default_forfeit_spread=default_forfeit_spread,
            ),
            context,
        )

    def add_division(self, name: str, *, context: RequestContext) -> Tournament:
        """Add a division during setup."""
        return self._execute("add_division", AddDivisionInput(name=name), context)

    def rename_division(
        self,
        division_id: DivisionId,
        name: str,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Rename a division during setup."""
        return self._execute(
            "rename_division",
            RenameDivisionInput(division_id=division_id, name=name),
            context,
        )

    def remove_division(
        self,
        division_id: DivisionId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove an empty division during setup."""
        return self._execute(
            "remove_division",
            RemoveDivisionInput(division_id=division_id),
            context,
        )

    def reorder_divisions(
        self,
        division_ids: Sequence[DivisionId],
        *,
        context: RequestContext,
    ) -> Tournament:
        """Set division display order."""
        return self._execute(
            "reorder_divisions",
            ReorderDivisionsInput(division_ids=tuple(division_ids)),
            context,
        )

    def add_player(
        self,
        division_id: DivisionId,
        details: PlayerDetails,
        *,
        context: RequestContext,
        display_number: int | None = None,
    ) -> Tournament:
        """Add a player, assigning the lowest free number when omitted."""
        return self._execute(
            "add_player",
            AddPlayerInput(
                division_id=division_id,
                details=details,
                display_number=display_number,
            ),
            context,
        )

    def add_wespa_player(
        self,
        division_id: DivisionId,
        record: WespaPlayerRecord,
        *,
        context: RequestContext,
        retrieved_at: datetime,
        display_number: int | None = None,
    ) -> Tournament:
        """Add a setup-stage player with verified WESPA identity provenance."""

        return self._execute(
            "add_wespa_player",
            AddWespaPlayerInput(
                division_id=division_id,
                record=record,
                retrieved_at=retrieved_at,
                display_number=display_number,
            ),
            context,
        )

    def update_player(
        self,
        player_id: PlayerId,
        details: PlayerDetails,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace a player's editable details during setup."""
        return self._execute(
            "update_player",
            UpdatePlayerInput(player_id=player_id, details=details),
            context,
        )

    def apply_wespa_player_record(
        self,
        player_id: PlayerId,
        record: WespaPlayerRecord,
        *,
        context: RequestContext,
        retrieved_at: datetime,
    ) -> Tournament:
        """Validate a player against an explicitly selected WESPA directory record."""

        return self._execute(
            "apply_wespa_player_record",
            ApplyWespaPlayerRecordInput(
                player_id=player_id,
                record=record,
                retrieved_at=retrieved_at,
            ),
            context,
        )

    def mark_player_new_unrated(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Record operator confirmation that a player has no WESPA record yet."""

        return self._execute(
            "mark_player_new_unrated",
            MarkPlayerNewUnratedInput(player_id=player_id),
            context,
        )

    def move_player(
        self,
        player_id: PlayerId,
        target_division_id: DivisionId,
        *,
        context: RequestContext,
        display_number: int | None = None,
    ) -> Tournament:
        """Move a player between divisions, optionally auto-assigning a number."""
        return self._execute(
            "move_player",
            MovePlayerInput(
                player_id=player_id,
                target_division_id=target_division_id,
                display_number=display_number,
            ),
            context,
        )

    def renumber_player(
        self,
        player_id: PlayerId,
        display_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Change a player's display number within their current division."""
        return self._execute(
            "renumber_player",
            RenumberPlayerInput(player_id=player_id, display_number=display_number),
            context,
        )

    def assign_player_board(
        self,
        player_id: PlayerId,
        board_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Assign a player an unchanging board number for the tournament."""
        return self._execute(
            "assign_player_board",
            AssignPlayerBoardInput(player_id=player_id, board_number=board_number),
            context,
        )

    def clear_player_board(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a player's fixed board assignment."""
        return self._execute(
            "clear_player_board",
            ClearPlayerBoardInput(player_id=player_id),
            context,
        )

    def remove_player(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a player during setup without renumbering others."""
        return self._execute(
            "remove_player",
            RemovePlayerInput(player_id=player_id),
            context,
        )

    def start_tournament(self, *, context: RequestContext) -> Tournament:
        """Start a ready tournament."""
        return self._execute("start_tournament", StartTournamentInput(), context)

    def complete_tournament(self, *, context: RequestContext) -> Tournament:
        """Complete a tournament once every planned round is completed."""
        return self._execute("complete_tournament", CompleteTournamentInput(), context)

    def reopen_tournament(self, *, context: RequestContext) -> Tournament:
        """Reopen a completed tournament for corrections and event-day workflows."""
        return self._execute("reopen_tournament", ReopenTournamentInput(), context)

    def withdraw_player(
        self,
        player_id: PlayerId,
        *,
        opponents_get_bye: bool = True,
        context: RequestContext,
    ) -> Tournament:
        """Withdraw a player from unresolved entries, optionally awarding opponent byes."""
        return self._execute(
            "withdraw_player",
            WithdrawPlayerInput(player_id=player_id, opponents_get_bye=opponents_get_bye),
            context,
        )

    def reinstate_player(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Make a withdrawn player active again for future pairings and repairs."""
        return self._execute(
            "reinstate_player",
            ReinstatePlayerInput(player_id=player_id),
            context,
        )

    def create_round(
        self,
        division_id: DivisionId,
        *,
        context: RequestContext,
        round_number: int | None = None,
    ) -> Tournament:
        """Create the next draft round in a division."""
        return self._execute(
            "create_round",
            CreateRoundInput(division_id=division_id, round_number=round_number),
            context,
        )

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
        return self._execute(
            "set_draft_round",
            SetDraftRoundInput(
                division_id=division_id,
                round_number=round_number,
                boards=tuple(boards),
                standalone_outcomes=tuple(standalone_outcomes),
            ),
            context,
        )

    def pair_round(
        self,
        division_id: DivisionId,
        round_number: int,
        strategy: StrategyRef,
        options: PairingOptions,
        *,
        context: RequestContext,
        seed: int | None = None,
        as_of_round: int | None = None,
    ) -> Tournament:
        """Generate, validate, and persist a draft pairing with provenance.

        Ranking-based strategies snapshot standings through ``as_of_round`` and
        default to ``round_number - 1`` (round 1 defaults to pre-tournament
        seeding at round 0). Quartile forms fixed three-round blocks: a fresh
        block starts at the target round, continuation rounds require
        ``QuartileOptions(block_start_round=s)`` and reuse the block-start
        snapshot and roster, and unfinished blocks cannot be restarted or
        switched without an explicit refusal. Generated byes can be reassigned
        with the existing draft board/standalone operations; any direct draft
        edit clears pairing provenance per E3 semantics, after which further
        continuation of that block refuses rather than regrouping.
        """
        return self._execute(
            "pair_round",
            PairRoundInput(
                division_id=division_id,
                round_number=round_number,
                strategy=strategy,
                options=options,
                seed=seed,
                as_of_round=as_of_round,
            ),
            context,
        )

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
        return self._execute(
            "add_draft_board",
            AddDraftBoardInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                player_1_id=player_1_id,
                player_2_id=player_2_id,
                first_player_id=first_player_id,
            ),
            context,
        )

    def remove_draft_board(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a board from a draft round."""
        return self._execute(
            "remove_draft_board",
            RemoveDraftBoardInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
            ),
            context,
        )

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
        return self._execute(
            "set_draft_board_players",
            SetDraftBoardPlayersInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                player_1_id=player_1_id,
                player_2_id=player_2_id,
            ),
            context,
        )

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
        return self._execute(
            "set_draft_board_number",
            SetDraftBoardNumberInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                new_board_number=new_board_number,
            ),
            context,
        )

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
        return self._execute(
            "set_draft_board_first_player",
            SetDraftBoardFirstPlayerInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                first_player_id=first_player_id,
            ),
            context,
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
        return self._execute(
            "add_draft_standalone_outcome",
            AddDraftStandaloneOutcomeInput(
                division_id=division_id,
                round_number=round_number,
                player_id=player_id,
                kind=kind,
                spread=spread,
            ),
            context,
        )

    def remove_draft_standalone_outcome(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a standalone bye or forfeit from a draft round."""
        return self._execute(
            "remove_draft_standalone_outcome",
            RemoveDraftStandaloneOutcomeInput(
                division_id=division_id,
                round_number=round_number,
                player_id=player_id,
            ),
            context,
        )

    def start_round(
        self,
        division_id: DivisionId,
        round_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Start a draft round once it covers the active roster."""
        return self._execute(
            "start_round",
            StartRoundInput(
                division_id=division_id,
                round_number=round_number,
            ),
            context,
        )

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
        return self._execute(
            "record_game_result",
            RecordGameResultInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                score_1=score_1,
                score_2=score_2,
            ),
            context,
        )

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
        return self._execute(
            "record_no_show",
            RecordNoShowInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                absent_player_id=absent_player_id,
                bye_spread=bye_spread,
                forfeit_spread=forfeit_spread,
            ),
            context,
        )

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
        return self._execute(
            "correct_game_result",
            CorrectGameResultInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                score_1=score_1,
                score_2=score_2,
            ),
            context,
        )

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
        return self._execute(
            "correct_bye_forfeit_spread",
            CorrectByeForfeitSpreadInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                bye_spread=bye_spread,
                forfeit_spread=forfeit_spread,
            ),
            context,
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
        return self._execute(
            "correct_standalone_outcome_spread",
            CorrectStandaloneOutcomeSpreadInput(
                division_id=division_id,
                round_number=round_number,
                player_id=player_id,
                spread=spread,
            ),
            context,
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
        return self._execute(
            "repair_round",
            RepairRoundInput(
                division_id=division_id,
                round_number=round_number,
                boards=tuple(boards),
                standalone_outcomes=tuple(standalone_outcomes),
            ),
            context,
        )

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
        return self._execute(
            "record_make_up_game",
            RecordMakeUpGameInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                score_1=score_1,
                score_2=score_2,
            ),
            context,
        )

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
        return self._execute(
            "convert_game_to_bye_forfeit",
            ConvertGameToByeForfeitInput(
                division_id=division_id,
                round_number=round_number,
                board_number=board_number,
                forfeiting_player_id=forfeiting_player_id,
                bye_spread=bye_spread,
                forfeit_spread=forfeit_spread,
            ),
            context,
        )

    def get_round(self, division_id: DivisionId, round_number: int) -> Round:
        """Return one round from a division."""
        tournament = self._repository.get()
        return require_round(tournament, division_id, round_number)

    def get_division_rounds(self, division_id: DivisionId) -> tuple[Round, ...]:
        """Return all rounds in a division in round order."""
        tournament = self._repository.get()
        return find_division(tournament, division_id).rounds

    def get_division_standings(self, division_id: DivisionId) -> DivisionStandings:
        """Compute current standings for one division through the rules profile."""
        tournament = self._repository.get()
        return calculate_standings(tournament, division_id)

    def get_tournament(self) -> Tournament:
        """Return the current immutable tournament snapshot."""
        return self._repository.get()

    def get_tournament_plan(self) -> TournamentPlanView:
        """Return prepared provenance and the effective current plan/schedule view."""
        return derive_tournament_plan_view(self._repository.get())

    def audit_history(self) -> tuple[AuditEntry, ...]:
        """Return audit entries in ascending version order."""
        return self._repository.audit_history()

    def _execute(
        self,
        operation: str,
        arguments: object,
        context: RequestContext,
    ) -> Tournament:
        plan = self._plan_for(operation, arguments)
        return self._commit_plan(plan, context)

    def _plan_for(self, operation: str, arguments: object) -> MutationPlan:
        try:
            base: Tournament | None = self._repository.get()
        except TournamentNotFoundError:
            base = None
        return self._plan_against(operation, arguments, base=base)

    def _plan_against(
        self,
        operation: str,
        arguments: object,
        *,
        base: Tournament | None,
    ) -> MutationPlan:
        return plan_mutation(
            operation,
            arguments,
            base=base,
            id_generator=self._id_generator,
        )

    def _commit_plan(
        self,
        plan: MutationPlan,
        context: RequestContext,
        *,
        extra_details: AuditDetails = (),
    ) -> Tournament:
        return commit_mutation_plan(
            plan,
            repository=self._repository,
            clock=self._clock,
            context=context,
            extra_details=extra_details,
        )
