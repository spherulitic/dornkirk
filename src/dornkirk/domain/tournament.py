"""Tournament, division, and roster model with setup-lifecycle transitions."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from dornkirk.domain.errors import (
    BoardNotFoundError,
    CompletedGameLockedError,
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    PlayerNotActiveError,
    PlayerNotFoundError,
    PlayerStatusError,
    RoundNotFoundError,
    RoundNotReadyError,
    RoundStateError,
    TournamentNotCompletableError,
    TournamentNotInProgressError,
    TournamentNotInSetupError,
    TournamentNotReadyError,
)
from dornkirk.domain.ids import DivisionId, PlayerId, TournamentId
from dornkirk.domain.plan import DivisionPairingSchedule, PreparedPlan
from dornkirk.domain.round import (
    Board,
    ByeForfeitOutcome,
    GameOutcome,
    PairingProvenance,
    Round,
    RoundStatus,
    StandaloneOutcome,
    StandaloneOutcomeKind,
)


def _clean_text(value: str, field: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise InvalidValueError(field, "must not be empty")
    return cleaned


def _clean_optional_text(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    return _clean_text(value, field)


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidValueError(field, "must be a positive integer")
    return value


def _clean_rating(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or value < 0:
        raise InvalidValueError("rating", "must be a non-negative integer")
    return value


def _integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidValueError(field, "must be an integer")
    return value


class TournamentStatus(StrEnum):
    """Lifecycle status of a tournament."""

    SETUP = "setup"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class PlayerStatus(StrEnum):
    """Eligibility of a player for new pairings and outcomes."""

    ACTIVE = "active"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True, slots=True)
class RulesetRef:
    """Opaque identity and version of the rules governing a tournament."""

    identifier: str
    version: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "identifier", _clean_text(self.identifier, "ruleset identifier"))
        object.__setattr__(self, "version", _clean_text(self.version, "ruleset version"))


class WespaValidationStatus(StrEnum):
    """Whether a player's WESPA identity has been checked or explicitly waived."""

    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    CONFIRMED_NEW = "confirmed_new"


@dataclass(frozen=True, slots=True)
class WespaValidation:
    """Durable result of checking a player against the WESPA player directory."""

    status: WespaValidationStatus = WespaValidationStatus.UNVERIFIED
    source_url: str | None = None
    retrieved_at: datetime | None = None
    snapshot_digest: str | None = None

    def __post_init__(self) -> None:
        metadata = (self.source_url, self.retrieved_at, self.snapshot_digest)
        if self.status is WespaValidationStatus.VERIFIED:
            if any(value is None for value in metadata):
                raise InvalidValueError(
                    "wespa_validation",
                    "verified players require source_url, retrieved_at, and snapshot_digest",
                )
            assert self.source_url is not None
            assert self.retrieved_at is not None
            assert self.snapshot_digest is not None
            object.__setattr__(self, "source_url", _clean_text(self.source_url, "wespa source_url"))
            if self.retrieved_at.tzinfo is None or self.retrieved_at.utcoffset() is None:
                raise InvalidValueError("wespa retrieved_at", "must be timezone-aware")
            digest = self.snapshot_digest.strip().lower()
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise InvalidValueError(
                    "wespa snapshot_digest", "must be 64 hexadecimal characters"
                )
            object.__setattr__(self, "snapshot_digest", digest)
        elif any(value is not None for value in metadata):
            raise InvalidValueError(
                "wespa_validation",
                "unverified or confirmed-new players cannot carry WESPA snapshot metadata",
            )


@dataclass(frozen=True, slots=True)
class PlayerDetails:
    """Editable roster information for a player."""

    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None
    wespa_validation: WespaValidation = WespaValidation()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean_text(self.name, "name"))
        object.__setattr__(self, "wespa_id", _clean_optional_text(self.wespa_id, "wespa_id"))
        object.__setattr__(self, "rating", _clean_rating(self.rating))
        object.__setattr__(self, "country", _clean_optional_text(self.country, "country"))
        if not isinstance(self.wespa_validation, WespaValidation):
            raise InvalidValueError("wespa_validation", "must be a WespaValidation")
        if self.wespa_validation.status is WespaValidationStatus.VERIFIED and self.wespa_id is None:
            raise InvalidValueError("wespa_id", "is required for a verified WESPA player")
        if (
            self.wespa_validation.status is WespaValidationStatus.CONFIRMED_NEW
            and self.wespa_id is not None
        ):
            raise InvalidValueError("wespa_id", "must be empty for a confirmed-new player")


@dataclass(frozen=True, slots=True)
class Player:
    """A player entered in one division."""

    id: PlayerId
    display_number: int
    details: PlayerDetails
    status: PlayerStatus = PlayerStatus.ACTIVE
    fixed_board_number: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "display_number",
            _positive_int(self.display_number, "display_number"),
        )
        if self.fixed_board_number is not None:
            object.__setattr__(
                self,
                "fixed_board_number",
                _positive_int(self.fixed_board_number, "fixed_board_number"),
            )


@dataclass(frozen=True, slots=True)
class Division:
    """An ordered roster of players within a tournament."""

    id: DivisionId
    name: str
    players: tuple[Player, ...] = ()
    rounds: tuple[Round, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean_text(self.name, "division name"))
        players = tuple(sorted(self.players, key=lambda player: player.display_number))
        player_ids: set[PlayerId] = set()
        display_numbers: set[int] = set()
        fixed_board_numbers: set[int] = set()
        for player in players:
            if player.id in player_ids:
                raise DuplicateError(
                    f"Player id {player.id} appears more than once in division {self.id}."
                )
            if player.display_number in display_numbers:
                raise DuplicateError(
                    f"Display number {player.display_number} appears more than once "
                    f"in division {self.id}."
                )
            player_ids.add(player.id)
            display_numbers.add(player.display_number)
            if player.status is PlayerStatus.ACTIVE and player.fixed_board_number is not None:
                if player.fixed_board_number in fixed_board_numbers:
                    raise DuplicateError(
                        f"Fixed board number {player.fixed_board_number} appears more than once "
                        f"among active players in division {self.id}."
                    )
                fixed_board_numbers.add(player.fixed_board_number)
        object.__setattr__(self, "players", players)

        rounds = tuple(sorted(self.rounds, key=lambda round_: round_.number))
        if [round_.number for round_ in rounds] != list(range(1, len(rounds) + 1)):
            raise InvalidValueError("rounds", "must be numbered consecutively starting at 1")
        for round_ in rounds:
            unknown_players = round_.referenced_player_ids - player_ids
            if unknown_players:
                raise InvalidValueError(
                    "rounds",
                    f"round {round_.number} references players outside the division",
                )
        object.__setattr__(self, "rounds", rounds)


def _active_fixed_board_map(players: Sequence[Player]) -> dict[PlayerId, int]:
    return {
        player.id: player.fixed_board_number
        for player in players
        if player.status is PlayerStatus.ACTIVE and player.fixed_board_number is not None
    }


def _second_player_id(board: Board) -> PlayerId:
    player_1, player_2 = board.players
    if board.first_player_id == player_1:
        return player_2
    if board.first_player_id == player_2:
        return player_1
    return player_2


def _validate_fixed_board_number(
    players: Sequence[Player],
    board_number: int,
    player_ids: Sequence[PlayerId],
    *,
    field: str,
) -> None:
    fixed = _active_fixed_board_map(players)
    allowed = {fixed[player_id] for player_id in player_ids if player_id in fixed}
    if allowed:
        if board_number not in allowed:
            assigned = ", ".join(str(number) for number in sorted(allowed))
            raise InvalidValueError(
                field,
                f"player(s) on this board are assigned to fixed board {assigned}; "
                f"board number must be {assigned}",
            )
        return
    reserved = set(fixed.values())
    if board_number in reserved:
        raise InvalidValueError(
            field,
            f"board number {board_number} is reserved by a player's fixed board assignment",
        )


@dataclass(frozen=True, slots=True)
class Tournament:
    """Immutable tournament aggregate.

    Successful transitions return a new tournament with the next state version.
    Invalid transitions raise a domain error and leave the existing object untouched.
    """

    id: TournamentId
    name: str
    ruleset: RulesetRef
    planned_rounds: int
    status: TournamentStatus = TournamentStatus.SETUP
    state_version: int = 1
    default_bye_spread: int = 100
    default_forfeit_spread: int = -100
    divisions: tuple[Division, ...] = ()
    prepared_plan: PreparedPlan | None = None
    pairing_schedule: tuple[DivisionPairingSchedule, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean_text(self.name, "tournament name"))
        object.__setattr__(
            self, "planned_rounds", _positive_int(self.planned_rounds, "planned_rounds")
        )
        object.__setattr__(
            self, "state_version", _positive_int(self.state_version, "state_version")
        )
        object.__setattr__(
            self,
            "default_bye_spread",
            _integer(self.default_bye_spread, "default_bye_spread"),
        )
        object.__setattr__(
            self,
            "default_forfeit_spread",
            _integer(self.default_forfeit_spread, "default_forfeit_spread"),
        )

        divisions = tuple(self.divisions)
        division_ids: set[DivisionId] = set()
        division_names: set[str] = set()
        player_ids: set[PlayerId] = set()
        wespa_ids: set[str] = set()
        for division in divisions:
            if division.id in division_ids:
                raise DuplicateError(f"Division id {division.id} appears more than once.")
            division_ids.add(division.id)

            normalized_name = division.name.casefold()
            if normalized_name in division_names:
                raise DuplicateError(f"Division name '{division.name}' appears more than once.")
            division_names.add(normalized_name)

            for player in division.players:
                if player.id in player_ids:
                    raise DuplicateError(f"Player id {player.id} appears more than once.")
                player_ids.add(player.id)

                wespa_id = player.details.wespa_id
                if wespa_id is not None:
                    if wespa_id in wespa_ids:
                        raise DuplicateError(f"WESPA id '{wespa_id}' appears more than once.")
                    wespa_ids.add(wespa_id)
        object.__setattr__(self, "divisions", divisions)

        if self.prepared_plan is not None and not isinstance(self.prepared_plan, PreparedPlan):
            raise InvalidValueError("prepared_plan", "must be a PreparedPlan or None")
        schedule_entries = tuple(self.pairing_schedule)
        scheduled_division_ids: set[DivisionId] = set()
        for schedule in schedule_entries:
            if not isinstance(schedule, DivisionPairingSchedule):
                raise InvalidValueError(
                    "pairing_schedule",
                    "must contain DivisionPairingSchedule entries",
                )
            if schedule.division_id in scheduled_division_ids:
                raise DuplicateError(
                    f"Division schedule {schedule.division_id} appears more than once."
                )
            if schedule.division_id not in division_ids:
                raise InvalidValueError(
                    "pairing_schedule",
                    f"schedule references missing division {schedule.division_id}",
                )
            scheduled_division_ids.add(schedule.division_id)
        object.__setattr__(
            self,
            "pairing_schedule",
            tuple(sorted(schedule_entries, key=lambda item: str(item.division_id))),
        )

        for division in divisions:
            if len(division.rounds) > self.planned_rounds:
                raise InvalidValueError(
                    "planned_rounds",
                    f"cannot be less than the {len(division.rounds)} existing rounds "
                    f"in division '{division.name}'",
                )
            statuses = {player.id: player.status for player in division.players}
            for round_ in division.rounds:
                if round_.participants is None:
                    for player_id in round_.entry_player_ids:
                        if statuses[player_id] is PlayerStatus.WITHDRAWN:
                            raise PlayerNotActiveError(player_id)
                else:
                    resolved = round_.resolved_player_ids
                    for player_id in round_.participants:
                        if (
                            statuses[player_id] is PlayerStatus.WITHDRAWN
                            and player_id not in resolved
                        ):
                            raise InvalidValueError(
                                "rounds",
                                f"withdrawn player {player_id} has no outcome in "
                                f"round {round_.number} of division '{division.name}'",
                            )

        if self.status is not TournamentStatus.SETUP:
            issues = self.readiness_issues()
            if issues:
                raise TournamentNotReadyError(issues)

    @classmethod
    def create(
        cls,
        *,
        id: TournamentId,
        name: str,
        ruleset: RulesetRef,
        planned_rounds: int,
        default_bye_spread: int = 100,
        default_forfeit_spread: int = -100,
    ) -> "Tournament":
        """Create a new tournament in setup at state version 1."""
        return cls(
            id=id,
            name=name,
            ruleset=ruleset,
            planned_rounds=planned_rounds,
            default_bye_spread=default_bye_spread,
            default_forfeit_spread=default_forfeit_spread,
        )

    def readiness_issues(self) -> tuple[str, ...]:
        """Return the reasons the tournament cannot start yet."""
        issues: list[str] = []
        if not self.ruleset.identifier or not self.ruleset.version:
            issues.append("a ruleset identifier and version are required")
        if self.planned_rounds < 1:
            issues.append("the planned round count must be positive")
        if not self.divisions:
            issues.append("at least one division is required")
        for division in self.divisions:
            if not division.players:
                issues.append(f"division '{division.name}' has no players")
        return tuple(issues)

    def reconfigure(
        self,
        *,
        name: str | None = None,
        ruleset: RulesetRef | None = None,
        planned_rounds: int | None = None,
        default_bye_spread: int | None = None,
        default_forfeit_spread: int | None = None,
    ) -> "Tournament":
        """Change editable tournament configuration during setup."""
        self._require_setup("reconfigure the tournament")
        if (
            name is None
            and ruleset is None
            and planned_rounds is None
            and default_bye_spread is None
            and default_forfeit_spread is None
        ):
            raise InvalidValueError(
                "tournament", "at least one configuration value must be provided"
            )
        return replace(
            self,
            name=self.name if name is None else name,
            ruleset=self.ruleset if ruleset is None else ruleset,
            planned_rounds=(self.planned_rounds if planned_rounds is None else planned_rounds),
            default_bye_spread=(
                self.default_bye_spread if default_bye_spread is None else default_bye_spread
            ),
            default_forfeit_spread=(
                self.default_forfeit_spread
                if default_forfeit_spread is None
                else default_forfeit_spread
            ),
            state_version=self.state_version + 1,
        )

    def add_division(self, division_id: DivisionId, name: str) -> "Tournament":
        """Append a new empty division during setup."""
        self._require_setup("add a division")
        division = Division(id=division_id, name=name)
        return replace(
            self,
            divisions=(*self.divisions, division),
            state_version=self.state_version + 1,
        )

    def rename_division(self, division_id: DivisionId, name: str) -> "Tournament":
        """Rename a division during setup."""
        self._require_setup("rename a division")
        division_index = self._division_index(division_id)
        division = self.divisions[division_index]
        renamed = Division(
            id=division.id,
            name=name,
            players=division.players,
            rounds=division.rounds,
        )
        return self._replace_division(division_index, renamed)

    def remove_division(self, division_id: DivisionId) -> "Tournament":
        """Remove an empty division during setup."""
        self._require_setup("remove a division")
        division_index = self._division_index(division_id)
        if self.divisions[division_index].players:
            raise DivisionNotEmptyError(division_id)
        divisions = self.divisions[:division_index] + self.divisions[division_index + 1 :]
        schedule = tuple(
            entry for entry in self.pairing_schedule if entry.division_id != division_id
        )
        return replace(
            self,
            divisions=divisions,
            pairing_schedule=schedule,
            state_version=self.state_version + 1,
        )

    def reorder_divisions(self, division_ids: Sequence[DivisionId]) -> "Tournament":
        """Set division display order to exactly the supplied division IDs."""
        self._require_setup("reorder divisions")
        requested = tuple(division_ids)
        divisions_by_id = {division.id: division for division in self.divisions}
        if (
            len(requested) != len(self.divisions)
            or len(set(requested)) != len(requested)
            or any(division_id not in divisions_by_id for division_id in requested)
        ):
            raise InvalidValueError("division_ids", "must contain every division exactly once")
        reordered = tuple(divisions_by_id[division_id] for division_id in requested)
        return replace(
            self,
            divisions=reordered,
            state_version=self.state_version + 1,
        )

    def add_player(
        self,
        division_id: DivisionId,
        player_id: PlayerId,
        display_number: int,
        details: PlayerDetails,
    ) -> "Tournament":
        """Add a player to a division during setup."""
        self._require_setup("add a player")
        division_index = self._division_index(division_id)
        division = self.divisions[division_index]
        player = Player(id=player_id, display_number=display_number, details=details)
        updated = Division(
            id=division.id,
            name=division.name,
            players=(*division.players, player),
            rounds=division.rounds,
        )
        return self._replace_division(division_index, updated)

    def update_player(self, player_id: PlayerId, details: PlayerDetails) -> "Tournament":
        """Replace a player's editable details during setup."""
        self._require_setup("update a player")
        division_index, player = self._locate_player(player_id)
        updated_player = Player(
            id=player.id,
            display_number=player.display_number,
            details=details,
            status=player.status,
            fixed_board_number=player.fixed_board_number,
        )
        return self._replace_player(division_index, player.id, updated_player)

    def move_player(
        self,
        player_id: PlayerId,
        target_division_id: DivisionId,
        display_number: int,
    ) -> "Tournament":
        """Move a player to another division with a new display number."""
        return self._move_player("move a player", player_id, target_division_id, display_number)

    def renumber_player(self, player_id: PlayerId, display_number: int) -> "Tournament":
        """Change a player's display number without changing their division."""
        self._require_setup("renumber a player")
        division_index, _ = self._locate_player(player_id)
        return self._move_player(
            "renumber a player",
            player_id,
            self.divisions[division_index].id,
            display_number,
        )

    def assign_player_board(self, player_id: PlayerId, board_number: int) -> "Tournament":
        """Assign a player an unchanging board number for the tournament."""
        if self.status is TournamentStatus.COMPLETED:
            raise InvalidTransitionError("assign a player board", self.status.value)
        number = _positive_int(board_number, "fixed_board_number")
        division_index, player = self._locate_player(player_id)
        division = self.divisions[division_index]
        if player.status is PlayerStatus.ACTIVE:
            for other in division.players:
                if (
                    other.id != player.id
                    and other.status is PlayerStatus.ACTIVE
                    and other.fixed_board_number == number
                ):
                    raise DuplicateError(
                        f"Fixed board number {number} is already assigned to "
                        f"player {other.details.name} in division {division.id}."
                    )
        updated_player = replace(player, fixed_board_number=number)
        players = tuple(
            updated_player if existing.id == player.id else existing
            for existing in division.players
        )
        rounds = self._reflow_draft_rounds(players, division.rounds)
        updated = Division(
            id=division.id,
            name=division.name,
            players=players,
            rounds=rounds,
        )
        return self._replace_division(division_index, updated)

    def clear_player_board(self, player_id: PlayerId) -> "Tournament":
        """Remove a player's fixed board assignment."""
        if self.status is TournamentStatus.COMPLETED:
            raise InvalidTransitionError("clear a player board", self.status.value)
        division_index, player = self._locate_player(player_id)
        if player.fixed_board_number is None:
            raise InvalidValueError(
                "fixed_board_number",
                f"player {player.details.name} has no fixed board assignment",
            )
        division = self.divisions[division_index]
        updated_player = replace(player, fixed_board_number=None)
        players = tuple(
            updated_player if existing.id == player.id else existing
            for existing in division.players
        )
        rounds = self._reflow_draft_rounds(players, division.rounds)
        updated = Division(
            id=division.id,
            name=division.name,
            players=players,
            rounds=rounds,
        )
        return self._replace_division(division_index, updated)

    def remove_player(self, player_id: PlayerId) -> "Tournament":
        """Remove a player during setup without renumbering anyone else."""
        self._require_setup("remove a player")
        division_index, player = self._locate_player(player_id)
        division = self.divisions[division_index]
        remaining = tuple(existing for existing in division.players if existing.id != player.id)
        updated = Division(
            id=division.id,
            name=division.name,
            players=remaining,
            rounds=division.rounds,
        )
        return self._replace_division(division_index, updated)

    def start_issues(self) -> tuple[str, ...]:
        """Return all reasons the setup-stage tournament cannot start yet."""

        issues = list(self.readiness_issues())
        for division in self.divisions:
            for player in division.players:
                status = player.details.wespa_validation.status
                if status in (WespaValidationStatus.VERIFIED, WespaValidationStatus.CONFIRMED_NEW):
                    continue
                issues.append(
                    f"player '{player.details.name}' in division '{division.name}' is "
                    "unverified; verify against WESPA or explicitly confirm the player as "
                    "new/unrated before starting"
                )
        return tuple(issues)

    def start(self) -> "Tournament":
        """Move a ready tournament from setup to in progress."""
        if self.status is not TournamentStatus.SETUP:
            raise InvalidTransitionError("start the tournament", self.status.value)
        issues = self.start_issues()
        if issues:
            raise TournamentNotReadyError(issues)
        return replace(
            self,
            status=TournamentStatus.IN_PROGRESS,
            state_version=self.state_version + 1,
        )

    def completion_issues(self) -> tuple[str, ...]:
        """Return the reasons the tournament cannot complete yet."""
        issues: list[str] = []
        for division in self.divisions:
            present_numbers = {round_.number for round_ in division.rounds}
            missing_numbers = [
                number
                for number in range(1, self.planned_rounds + 1)
                if number not in present_numbers
            ]
            if missing_numbers:
                label = "round" if len(missing_numbers) == 1 else "rounds"
                numbers = ", ".join(str(number) for number in missing_numbers)
                issues.append(
                    f"division '{division.name}' is missing {label} {numbers} of "
                    f"{self.planned_rounds} planned rounds"
                )
            for round_ in division.rounds:
                if round_.status is not RoundStatus.COMPLETED:
                    issues.append(
                        f"division '{division.name}' round {round_.number} is {round_.status.value}"
                    )
        return tuple(issues)

    def complete(self) -> "Tournament":
        """Move a tournament in progress to completed once all rounds are done."""
        if self.status is not TournamentStatus.IN_PROGRESS:
            raise InvalidTransitionError("complete the tournament", self.status.value)
        issues = self.completion_issues()
        if issues:
            raise TournamentNotCompletableError(issues)
        return replace(
            self,
            status=TournamentStatus.COMPLETED,
            state_version=self.state_version + 1,
        )

    def reopen(self) -> "Tournament":
        """Reopen a completed tournament for corrections and further operations."""
        if self.status is not TournamentStatus.COMPLETED:
            raise InvalidTransitionError("reopen the tournament", self.status.value)
        return replace(
            self,
            status=TournamentStatus.IN_PROGRESS,
            state_version=self.state_version + 1,
        )

    def create_round(
        self, division_id: DivisionId, round_number: int | None = None
    ) -> "Tournament":
        """Create the next draft round in a division."""
        self._require_in_progress("create a round")
        division_index = self._division_index(division_id)
        division = self.divisions[division_index]
        next_number = len(division.rounds) + 1
        number = (
            next_number if round_number is None else _positive_int(round_number, "round_number")
        )
        if number != next_number:
            raise InvalidValueError("round_number", "rounds must be created in consecutive order")
        if number > self.planned_rounds:
            raise InvalidValueError(
                "round_number",
                f"round {number} exceeds the planned count of {self.planned_rounds}",
            )
        round_ = Round(number=number)
        updated = Division(
            id=division.id,
            name=division.name,
            players=division.players,
            rounds=(*division.rounds, round_),
        )
        divisions = (
            *self.divisions[:division_index],
            updated,
            *self.divisions[division_index + 1 :],
        )
        return replace(self, divisions=divisions, state_version=self.state_version + 1)

    def set_draft_round(
        self,
        division_id: DivisionId,
        round_number: int,
        boards: Sequence[Board],
        standalone_outcomes: Sequence[StandaloneOutcome] = (),
    ) -> "Tournament":
        """Replace the complete pairing plan of a draft round."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        if round_.status is not RoundStatus.DRAFT:
            raise RoundStateError("change a draft round", round_.number, round_.status.value)
        new_round = Round(
            number=round_.number,
            boards=tuple(boards),
            standalone_outcomes=tuple(standalone_outcomes),
            participants=None,
            pairing_provenance=None,
        )
        for board in new_round.boards:
            _validate_fixed_board_number(
                division.players,
                board.number,
                board.players,
                field="boards",
            )
        self._require_entries_active(division, new_round)
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def set_paired_draft_round(
        self,
        division_id: DivisionId,
        round_number: int,
        boards: Sequence[Board],
        standalone_outcomes: Sequence[StandaloneOutcome],
        pairing_provenance: PairingProvenance,
    ) -> "Tournament":
        """Replace a draft round plan and attach pairing provenance atomically."""
        self._require_in_progress("pair a round")
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        if round_.status is not RoundStatus.DRAFT:
            raise RoundStateError("pair a round", round_.number, round_.status.value)
        new_round = Round(
            number=round_.number,
            boards=tuple(boards),
            standalone_outcomes=tuple(standalone_outcomes),
            participants=None,
            pairing_provenance=pairing_provenance,
        )
        self._require_entries_active(division, new_round)
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def add_draft_board(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        player_1_id: PlayerId,
        player_2_id: PlayerId,
        *,
        first_player_id: PlayerId | None = None,
    ) -> "Tournament":
        """Add a board to a draft round."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "add a board to a draft round", division_id, round_number
        )
        _validate_fixed_board_number(
            division.players,
            board_number,
            (player_1_id, player_2_id),
            field="board_number",
        )
        board = Board(
            board_number,
            (player_1_id, player_2_id),
            first_player_id=first_player_id,
        )
        new_round = self._replace_draft_plan(
            round_,
            boards=(*round_.boards, board),
            standalone_outcomes=round_.standalone_outcomes,
        )
        self._require_entries_active(division, new_round)
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def remove_draft_board(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
    ) -> "Tournament":
        """Remove a board from a draft round."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "remove a board from a draft round", division_id, round_number
        )
        board_index = self._board_index(division_id, round_number, round_, board_number)
        boards = round_.boards[:board_index] + round_.boards[board_index + 1 :]
        new_round = self._replace_draft_plan(
            round_,
            boards=boards,
            standalone_outcomes=round_.standalone_outcomes,
        )
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def set_draft_board_players(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        player_1_id: PlayerId,
        player_2_id: PlayerId,
    ) -> "Tournament":
        """Replace the two players on a draft board, preserving valid orientation."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "replace board players in a draft round", division_id, round_number
        )
        board_index = self._board_index(division_id, round_number, round_, board_number)
        board = round_.boards[board_index]
        _validate_fixed_board_number(
            division.players,
            board.number,
            (player_1_id, player_2_id),
            field="board_number",
        )
        first_player_id = (
            board.first_player_id if board.first_player_id in (player_1_id, player_2_id) else None
        )
        updated_board = replace(
            board,
            players=(player_1_id, player_2_id),
            first_player_id=first_player_id,
        )
        boards = (
            *round_.boards[:board_index],
            updated_board,
            *round_.boards[board_index + 1 :],
        )
        new_round = self._replace_draft_plan(
            round_,
            boards=boards,
            standalone_outcomes=round_.standalone_outcomes,
        )
        self._require_entries_active(division, new_round)
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def set_draft_board_number(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        new_board_number: int,
    ) -> "Tournament":
        """Change a draft board's number."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "renumber a board in a draft round", division_id, round_number
        )
        board_index = self._board_index(division_id, round_number, round_, board_number)
        existing_board = round_.boards[board_index]
        _validate_fixed_board_number(
            division.players,
            new_board_number,
            existing_board.players,
            field="new_board_number",
        )
        updated_board = replace(existing_board, number=new_board_number)
        boards = (
            *round_.boards[:board_index],
            updated_board,
            *round_.boards[board_index + 1 :],
        )
        new_round = self._replace_draft_plan(
            round_,
            boards=boards,
            standalone_outcomes=round_.standalone_outcomes,
        )
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def set_draft_board_first_player(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        first_player_id: PlayerId | None,
    ) -> "Tournament":
        """Set or clear the optional first player on a draft board."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "set board first player in a draft round", division_id, round_number
        )
        board_index = self._board_index(division_id, round_number, round_, board_number)
        updated_board = replace(
            round_.boards[board_index],
            first_player_id=first_player_id,
        )
        boards = (
            *round_.boards[:board_index],
            updated_board,
            *round_.boards[board_index + 1 :],
        )
        new_round = self._replace_draft_plan(
            round_,
            boards=boards,
            standalone_outcomes=round_.standalone_outcomes,
        )
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def add_draft_standalone_outcome(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
        kind: StandaloneOutcomeKind,
        spread: int | None = None,
    ) -> "Tournament":
        """Add a standalone bye or forfeit to a draft round."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "add a standalone outcome to a draft round", division_id, round_number
        )
        if spread is None:
            spread = (
                self.default_bye_spread
                if kind == StandaloneOutcomeKind.BYE
                else self.default_forfeit_spread
            )
        outcome = StandaloneOutcome(player_id, kind, spread)
        new_round = self._replace_draft_plan(
            round_,
            boards=round_.boards,
            standalone_outcomes=(*round_.standalone_outcomes, outcome),
        )
        self._require_entries_active(division, new_round)
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def remove_draft_standalone_outcome(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
    ) -> "Tournament":
        """Remove a player's standalone bye or forfeit from a draft round."""
        self._require_in_progress("change a draft round")
        division_index, round_index, division, round_ = self._locate_draft_round(
            "remove a standalone outcome from a draft round", division_id, round_number
        )
        for outcome_index, outcome in enumerate(round_.standalone_outcomes):
            if outcome.player_id == player_id:
                outcomes = (
                    round_.standalone_outcomes[:outcome_index]
                    + round_.standalone_outcomes[outcome_index + 1 :]
                )
                new_round = self._replace_draft_plan(
                    round_,
                    boards=round_.boards,
                    standalone_outcomes=outcomes,
                )
                return self._with_replaced_round(division_index, round_index, division, new_round)
        raise InvalidValueError(
            "player_id",
            f"player {player_id} has no standalone outcome in round {round_.number}",
        )

    def start_round(self, division_id: DivisionId, round_number: int) -> "Tournament":
        """Freeze the active roster as participants and start a draft round."""
        self._require_in_progress("start a round")
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        if round_.status is not RoundStatus.DRAFT:
            raise RoundStateError("start a round", round_.number, round_.status.value)

        active_ids = {
            player.id for player in division.players if player.status is PlayerStatus.ACTIVE
        }
        assigned_ids = set(round_.entry_player_ids)

        def player_sort_key(player_id: PlayerId) -> tuple[int, str]:
            for player in division.players:
                if player.id == player_id:
                    return player.display_number, str(player_id)
            return 1_000_000_000, str(player_id)

        def describe(player_id: PlayerId) -> str:
            for player in division.players:
                if player.id == player_id:
                    return f"#{player.display_number} {player.details.name} ({player_id})"
            return str(player_id)

        missing = sorted(active_ids - assigned_ids, key=player_sort_key)
        extra = sorted(assigned_ids - active_ids, key=player_sort_key)
        reasons: list[str] = []
        if missing:
            reasons.append(
                "active players without a board or bye/forfeit: "
                + ", ".join(describe(player_id) for player_id in missing)
            )
        if extra:
            reasons.append(
                "assigned players who are not active: "
                + ", ".join(describe(player_id) for player_id in extra)
            )
        if reasons:
            raise RoundNotReadyError(round_.number, tuple(reasons))

        new_round = Round(
            number=round_.number,
            boards=round_.boards,
            standalone_outcomes=round_.standalone_outcomes,
            participants=tuple(sorted(active_ids, key=str)),
            pairing_provenance=round_.pairing_provenance,
        )
        return self._with_replaced_round(division_index, round_index, division, new_round)

    def record_game_result(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        score_1: int,
        score_2: int,
    ) -> "Tournament":
        """Record the first actual-game result on an unresolved board."""
        self._require_in_progress("record a game result")
        (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            board,
        ) = self._locate_board(division_id, round_number, board_number)
        if round_.status is not RoundStatus.IN_PROGRESS:
            raise RoundStateError("record a game result", round_.number, round_.status.value)
        if board.outcome is not None:
            raise InvalidValueError(
                "board_number",
                f"board {board.number} already has an outcome; use an explicit correction",
            )
        return self._replace_board_outcome(
            division_index,
            round_index,
            division,
            round_,
            board_index,
            GameOutcome(score_1, score_2),
        )

    def record_no_show(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        absent_player_id: PlayerId,
        *,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
    ) -> "Tournament":
        """Record a no-show as a bye for the present player and forfeit for the absent one."""
        self._require_in_progress("record a no-show")
        (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            board,
        ) = self._locate_board(division_id, round_number, board_number)
        if round_.status is not RoundStatus.IN_PROGRESS:
            raise RoundStateError("record a no-show", round_.number, round_.status.value)
        if board.outcome is not None:
            raise InvalidValueError(
                "board_number",
                f"board {board.number} already has an outcome; use an explicit correction",
            )
        if absent_player_id not in board.players:
            raise InvalidValueError("absent_player_id", "must be one of the players on the board")
        present_player_id = (
            board.players[1] if board.players[0] == absent_player_id else board.players[0]
        )
        outcome = ByeForfeitOutcome(
            bye_player_id=present_player_id,
            bye_spread=(self.default_bye_spread if bye_spread is None else bye_spread),
            forfeit_spread=(
                self.default_forfeit_spread if forfeit_spread is None else forfeit_spread
            ),
        )
        return self._replace_board_outcome(
            division_index, round_index, division, round_, board_index, outcome
        )

    def correct_game_result(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        score_1: int,
        score_2: int,
    ) -> "Tournament":
        """Correct the scores of a recorded actual game, even in a completed round."""
        self._require_in_progress("correct a game result")
        (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            board,
        ) = self._locate_board(division_id, round_number, board_number)
        if round_.status is RoundStatus.DRAFT:
            raise RoundStateError("correct a game result", round_.number, round_.status.value)
        if not isinstance(board.outcome, GameOutcome):
            raise InvalidValueError(
                "board_number",
                f"board {board.number} does not contain a recorded game result",
            )
        return self._replace_board_outcome(
            division_index,
            round_index,
            division,
            round_,
            board_index,
            GameOutcome(score_1, score_2),
        )

    def correct_bye_forfeit_spread(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        *,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
    ) -> "Tournament":
        """Correct one or both spreads of a board's bye/forfeit outcome."""
        self._require_in_progress("correct a bye/forfeit spread")
        if bye_spread is None and forfeit_spread is None:
            raise InvalidValueError(
                "spread", "at least one of bye_spread or forfeit_spread must be provided"
            )
        (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            board,
        ) = self._locate_board(division_id, round_number, board_number)
        if round_.status is RoundStatus.DRAFT:
            raise RoundStateError(
                "correct a bye/forfeit spread", round_.number, round_.status.value
            )
        if not isinstance(board.outcome, ByeForfeitOutcome):
            raise InvalidValueError(
                "board_number",
                f"board {board.number} does not contain a bye/forfeit result",
            )
        outcome = replace(
            board.outcome,
            bye_spread=board.outcome.bye_spread if bye_spread is None else bye_spread,
            forfeit_spread=(
                board.outcome.forfeit_spread if forfeit_spread is None else forfeit_spread
            ),
        )
        return self._replace_board_outcome(
            division_index, round_index, division, round_, board_index, outcome
        )

    def correct_standalone_outcome_spread(
        self,
        division_id: DivisionId,
        round_number: int,
        player_id: PlayerId,
        spread: int,
    ) -> "Tournament":
        """Correct the spread of a player's standalone bye/forfeit outcome."""
        self._require_in_progress("correct a standalone outcome spread")
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        if round_.status is RoundStatus.DRAFT:
            raise RoundStateError(
                "correct a standalone outcome spread", round_.number, round_.status.value
            )
        for outcome_index, outcome in enumerate(round_.standalone_outcomes):
            if outcome.player_id == player_id:
                updated_outcome = replace(outcome, spread=spread)
                outcomes = (
                    *round_.standalone_outcomes[:outcome_index],
                    updated_outcome,
                    *round_.standalone_outcomes[outcome_index + 1 :],
                )
                updated_round = Round(
                    number=round_.number,
                    boards=round_.boards,
                    standalone_outcomes=outcomes,
                    participants=round_.participants,
                    pairing_provenance=round_.pairing_provenance,
                )
                return self._with_replaced_round(
                    division_index, round_index, division, updated_round
                )
        raise InvalidValueError(
            "player_id",
            f"player {player_id} has no standalone outcome in round {round_.number}",
        )

    def replace_game_with_no_show(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        bye_player_id: PlayerId,
        *,
        bye_spread: int | None = None,
        forfeit_spread: int | None = None,
    ) -> "Tournament":
        """Convert a recorded game into a bye/forfeit pair without changing its players."""
        self._require_in_progress("convert a game to a bye/forfeit result")
        (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            board,
        ) = self._locate_board(division_id, round_number, board_number)
        if round_.status is RoundStatus.DRAFT:
            raise RoundStateError(
                "convert a game to a bye/forfeit result",
                round_.number,
                round_.status.value,
            )
        if not isinstance(board.outcome, GameOutcome):
            raise InvalidValueError(
                "board_number",
                f"board {board.number} does not contain a recorded game result",
            )
        if bye_player_id not in board.players:
            raise InvalidValueError("bye_player_id", "must be one of the players on the board")
        outcome = ByeForfeitOutcome(
            bye_player_id=bye_player_id,
            bye_spread=(self.default_bye_spread if bye_spread is None else bye_spread),
            forfeit_spread=(
                self.default_forfeit_spread if forfeit_spread is None else forfeit_spread
            ),
        )
        return self._replace_board_outcome(
            division_index, round_index, division, round_, board_index, outcome
        )

    def replace_no_show_with_game(
        self,
        division_id: DivisionId,
        round_number: int,
        board_number: int,
        score_1: int,
        score_2: int,
    ) -> "Tournament":
        """Replace a bye/forfeit pair with the make-up game between the same players."""
        self._require_in_progress("record a make-up game")
        (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            board,
        ) = self._locate_board(division_id, round_number, board_number)
        if round_.status is RoundStatus.DRAFT:
            raise RoundStateError("record a make-up game", round_.number, round_.status.value)
        if not isinstance(board.outcome, ByeForfeitOutcome):
            raise InvalidValueError(
                "board_number",
                f"board {board.number} does not contain a bye/forfeit result",
            )
        return self._replace_board_outcome(
            division_index,
            round_index,
            division,
            round_,
            board_index,
            GameOutcome(score_1, score_2),
        )

    def repair_round(
        self,
        division_id: DivisionId,
        round_number: int,
        boards: Sequence[Board],
        standalone_outcomes: Sequence[StandaloneOutcome] = (),
    ) -> "Tournament":
        """Explicitly replace non-game arrangements in a started or completed round."""
        self._require_in_progress("repair a round")
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        if round_.participants is None:
            raise RoundStateError("repair a round", round_.number, round_.status.value)

        supplied_boards = tuple(boards)
        supplied_outcomes = tuple(standalone_outcomes)
        existing_participants = set(round_.participants)
        supplied_entry_players = {
            player_id for board in supplied_boards for player_id in board.players
        }
        supplied_entry_players.update(outcome.player_id for outcome in supplied_outcomes)
        statuses = {player.id: player.status for player in division.players}
        for player_id in sorted(supplied_entry_players - existing_participants, key=str):
            if player_id not in statuses:
                raise InvalidValueError("rounds", f"player {player_id} is not in the division")
            if statuses[player_id] is not PlayerStatus.ACTIVE:
                raise PlayerNotActiveError(player_id)

        new_participants = tuple(sorted(existing_participants | supplied_entry_players, key=str))
        new_round = Round(
            number=round_.number,
            boards=supplied_boards,
            standalone_outcomes=supplied_outcomes,
            participants=new_participants,
            pairing_provenance=round_.pairing_provenance,
        )

        existing_completed = {
            board.number: board for board in round_.boards if isinstance(board.outcome, GameOutcome)
        }
        supplied_by_number = {board.number: board for board in new_round.boards}
        for board_number, existing_board in existing_completed.items():
            if supplied_by_number.get(board_number) != existing_board:
                raise CompletedGameLockedError(board_number)
        for board in new_round.boards:
            if (
                isinstance(board.outcome, GameOutcome)
                and existing_completed.get(board.number) != board
            ):
                raise InvalidValueError(
                    "boards",
                    f"repair cannot introduce a game result on board {board.number}",
                )

        return self._with_replaced_round(division_index, round_index, division, new_round)

    def withdraw_player(
        self, player_id: PlayerId, *, opponents_get_bye: bool = True
    ) -> "Tournament":
        """Withdraw a player from unresolved entries without erasing played results."""
        self._require_in_progress("withdraw a player")
        division_index, player = self._locate_player(player_id)
        if player.status is PlayerStatus.WITHDRAWN:
            raise PlayerStatusError(player_id, "withdraw an already withdrawn")
        division = self.divisions[division_index]
        new_rounds = tuple(
            self._withdraw_from_round(
                round_,
                player_id,
                bye_spread=self.default_bye_spread,
                opponents_get_bye=opponents_get_bye,
            )
            for round_ in division.rounds
        )
        withdrawn_player = replace(player, status=PlayerStatus.WITHDRAWN)
        players = tuple(
            withdrawn_player if existing.id == player_id else existing
            for existing in division.players
        )
        updated = Division(
            id=division.id,
            name=division.name,
            players=players,
            rounds=new_rounds,
        )
        return self._replace_division(division_index, updated)

    def reinstate_player(self, player_id: PlayerId) -> "Tournament":
        """Return a withdrawn player to active eligibility for future pairings."""
        self._require_in_progress("reinstate a player")
        division_index, player = self._locate_player(player_id)
        if player.status is not PlayerStatus.WITHDRAWN:
            raise PlayerStatusError(player_id, "reinstate an active")
        active_player = replace(player, status=PlayerStatus.ACTIVE)
        return self._replace_player(division_index, player_id, active_player)

    def _require_setup(self, operation: str) -> None:
        if self.status is not TournamentStatus.SETUP:
            raise TournamentNotInSetupError(operation, self.status.value)

    def _require_in_progress(self, operation: str) -> None:
        if self.status is not TournamentStatus.IN_PROGRESS:
            raise TournamentNotInProgressError(operation, self.status.value)

    def _division_index(self, division_id: DivisionId) -> int:
        for index, division in enumerate(self.divisions):
            if division.id == division_id:
                return index
        raise DivisionNotFoundError(division_id)

    def _locate_player(self, player_id: PlayerId) -> tuple[int, Player]:
        for division_index, division in enumerate(self.divisions):
            for player in division.players:
                if player.id == player_id:
                    return division_index, player
        raise PlayerNotFoundError(player_id)

    def _locate_round(
        self, division_id: DivisionId, round_number: int
    ) -> tuple[int, int, Division, Round]:
        division_index = self._division_index(division_id)
        division = self.divisions[division_index]
        for round_index, round_ in enumerate(division.rounds):
            if round_.number == round_number:
                return division_index, round_index, division, round_
        raise RoundNotFoundError(division_id, round_number)

    def _locate_board(
        self, division_id: DivisionId, round_number: int, board_number: int
    ) -> tuple[int, int, Division, Round, int, Board]:
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        board_index = self._board_index(division_id, round_number, round_, board_number)
        return (
            division_index,
            round_index,
            division,
            round_,
            board_index,
            round_.boards[board_index],
        )

    def _locate_draft_round(
        self, operation: str, division_id: DivisionId, round_number: int
    ) -> tuple[int, int, Division, Round]:
        division_index, round_index, division, round_ = self._locate_round(
            division_id, round_number
        )
        if round_.status is not RoundStatus.DRAFT:
            raise RoundStateError(operation, round_.number, round_.status.value)
        return division_index, round_index, division, round_

    @staticmethod
    def _board_index(
        division_id: DivisionId, round_number: int, round_: Round, board_number: int
    ) -> int:
        for board_index, board in enumerate(round_.boards):
            if board.number == board_number:
                return board_index
        raise BoardNotFoundError(division_id, round_number, board_number)

    @staticmethod
    def _replace_draft_plan(
        round_: Round,
        *,
        boards: Sequence[Board],
        standalone_outcomes: Sequence[StandaloneOutcome],
    ) -> Round:
        return Round(
            number=round_.number,
            boards=tuple(boards),
            standalone_outcomes=tuple(standalone_outcomes),
            participants=None,
            pairing_provenance=None,
        )

    def _with_replaced_round(
        self,
        division_index: int,
        round_index: int,
        division: Division,
        replacement: Round,
    ) -> "Tournament":
        rounds = (
            *division.rounds[:round_index],
            replacement,
            *division.rounds[round_index + 1 :],
        )
        updated_division = Division(
            id=division.id,
            name=division.name,
            players=division.players,
            rounds=rounds,
        )
        divisions = (
            *self.divisions[:division_index],
            updated_division,
            *self.divisions[division_index + 1 :],
        )
        return replace(self, divisions=divisions, state_version=self.state_version + 1)

    def _replace_board_outcome(
        self,
        division_index: int,
        round_index: int,
        division: Division,
        round_: Round,
        board_index: int,
        outcome: GameOutcome | ByeForfeitOutcome,
    ) -> "Tournament":
        board = round_.boards[board_index]
        updated_board = replace(board, outcome=outcome)
        boards = (
            *round_.boards[:board_index],
            updated_board,
            *round_.boards[board_index + 1 :],
        )
        updated_round = Round(
            number=round_.number,
            boards=boards,
            standalone_outcomes=round_.standalone_outcomes,
            participants=round_.participants,
            pairing_provenance=round_.pairing_provenance,
        )
        return self._with_replaced_round(division_index, round_index, division, updated_round)

    @staticmethod
    def _require_entries_active(division: Division, round_: Round) -> None:
        statuses = {player.id: player.status for player in division.players}
        for player_id in sorted(round_.entry_player_ids, key=str):
            status = statuses.get(player_id)
            if status is None:
                raise InvalidValueError("rounds", f"player {player_id} is not in the division")
            if status is not PlayerStatus.ACTIVE:
                raise PlayerNotActiveError(player_id)

    @staticmethod
    def _withdraw_from_round(
        round_: Round,
        player_id: PlayerId,
        *,
        bye_spread: int,
        opponents_get_bye: bool,
    ) -> Round:
        if round_.status is RoundStatus.COMPLETED:
            return round_
        if round_.participants is None:
            new_boards: list[Board] = []
            new_outcomes = [
                outcome for outcome in round_.standalone_outcomes if outcome.player_id != player_id
            ]
            for board in round_.boards:
                if player_id not in board.players:
                    new_boards.append(board)
                    continue
                opponent_id = (
                    board.players[1] if board.players[0] == player_id else board.players[0]
                )
                if opponents_get_bye:
                    new_outcomes.append(
                        StandaloneOutcome(opponent_id, StandaloneOutcomeKind.BYE, bye_spread)
                    )
            return Round(
                number=round_.number,
                boards=tuple(new_boards),
                standalone_outcomes=tuple(new_outcomes),
                participants=None,
                pairing_provenance=round_.pairing_provenance,
            )

        if player_id not in round_.participants:
            return round_
        for board in round_.boards:
            if player_id in board.players and board.outcome is not None:
                return round_

        new_participants = tuple(
            participant for participant in round_.participants if participant != player_id
        )
        new_outcomes = [
            outcome for outcome in round_.standalone_outcomes if outcome.player_id != player_id
        ]
        new_boards = []
        for board in round_.boards:
            if player_id not in board.players:
                new_boards.append(board)
                continue
            opponent_id = board.players[1] if board.players[0] == player_id else board.players[0]
            if opponents_get_bye:
                new_outcomes.append(
                    StandaloneOutcome(opponent_id, StandaloneOutcomeKind.BYE, bye_spread)
                )
        return Round(
            number=round_.number,
            boards=tuple(new_boards),
            standalone_outcomes=tuple(new_outcomes),
            participants=new_participants,
            pairing_provenance=round_.pairing_provenance,
        )

    @staticmethod
    def _reflow_draft_rounds(
        players: Sequence[Player],
        rounds: Sequence[Round],
    ) -> tuple[Round, ...]:
        """Renumber draft boards to respect fixed assignments without touching play."""
        fixed = _active_fixed_board_map(players)
        if not fixed:
            return tuple(rounds)
        reserved = set(fixed.values())
        updated_rounds: list[Round] = []
        for round_ in rounds:
            if round_.status is not RoundStatus.DRAFT or not round_.boards:
                updated_rounds.append(round_)
                continue
            assignments: dict[int, int] = {}
            unassigned: list[int] = []
            fixed_used: set[int] = set()
            for index, board in enumerate(round_.boards):
                numbers = [fixed[player_id] for player_id in board.players if player_id in fixed]
                if not numbers:
                    unassigned.append(index)
                    continue
                if len(numbers) == 2 and numbers[0] != numbers[1]:
                    second = _second_player_id(board)
                    default = fixed.get(second, numbers[0])
                    desired = board.number if board.number in set(numbers) else default
                else:
                    desired = numbers[0]
                assignments[index] = desired
                fixed_used.add(desired)
            taken = set(reserved) | fixed_used
            for index in unassigned:
                current = round_.boards[index].number
                if current not in taken:
                    desired = current
                else:
                    desired = 1
                    while desired in taken:
                        desired += 1
                assignments[index] = desired
                taken.add(desired)
            if all(assignments[index] == board.number for index, board in enumerate(round_.boards)):
                updated_rounds.append(round_)
                continue
            boards = tuple(
                replace(board, number=assignments[index])
                for index, board in enumerate(round_.boards)
            )
            updated_rounds.append(
                Round(
                    number=round_.number,
                    boards=boards,
                    standalone_outcomes=round_.standalone_outcomes,
                    participants=None,
                    pairing_provenance=round_.pairing_provenance,
                )
            )
        return tuple(updated_rounds)

    def _replace_division(self, index: int, division: Division) -> "Tournament":
        divisions = (*self.divisions[:index], division, *self.divisions[index + 1 :])
        return replace(
            self,
            divisions=divisions,
            state_version=self.state_version + 1,
        )

    def _replace_player(
        self, division_index: int, player_id: PlayerId, replacement: Player
    ) -> "Tournament":
        division = self.divisions[division_index]
        players = tuple(
            replacement if player.id == player_id else player for player in division.players
        )
        updated = Division(
            id=division.id,
            name=division.name,
            players=players,
            rounds=division.rounds,
        )
        return self._replace_division(division_index, updated)

    def _move_player(
        self,
        operation: str,
        player_id: PlayerId,
        target_division_id: DivisionId,
        display_number: int,
    ) -> "Tournament":
        self._require_setup(operation)
        source_index, player = self._locate_player(player_id)
        target_index = self._division_index(target_division_id)
        target = self.divisions[target_index]

        for other in target.players:
            if other.id != player.id and other.display_number == display_number:
                raise DuplicateError(
                    f"Display number {display_number} already exists in division {target.id}."
                )

        moved = Player(
            id=player.id,
            display_number=display_number,
            details=player.details,
            status=player.status,
            fixed_board_number=player.fixed_board_number,
        )
        divisions = list(self.divisions)
        if source_index == target_index:
            players = (
                *(existing for existing in target.players if existing.id != player.id),
                moved,
            )
            divisions[target_index] = Division(
                id=target.id,
                name=target.name,
                players=players,
                rounds=target.rounds,
            )
        else:
            source = self.divisions[source_index]
            source_players = tuple(
                existing for existing in source.players if existing.id != player.id
            )
            divisions[source_index] = Division(
                id=source.id,
                name=source.name,
                players=source_players,
                rounds=source.rounds,
            )
            divisions[target_index] = Division(
                id=target.id,
                name=target.name,
                players=(*target.players, moved),
                rounds=target.rounds,
            )
        return replace(
            self,
            divisions=tuple(divisions),
            state_version=self.state_version + 1,
        )
