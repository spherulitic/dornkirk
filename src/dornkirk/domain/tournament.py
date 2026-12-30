"""Tournament, division, and roster model with setup-lifecycle transitions."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from dornkirk.domain.errors import (
    DivisionNotEmptyError,
    DivisionNotFoundError,
    DuplicateError,
    InvalidTransitionError,
    InvalidValueError,
    PlayerNotFoundError,
    TournamentNotInSetupError,
    TournamentNotReadyError,
)
from dornkirk.domain.ids import DivisionId, PlayerId, TournamentId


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


class TournamentStatus(StrEnum):
    """Lifecycle status of a tournament."""

    SETUP = "setup"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class RulesetRef:
    """Opaque identity and version of the rules governing a tournament."""

    identifier: str
    version: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "identifier", _clean_text(self.identifier, "ruleset identifier"))
        object.__setattr__(self, "version", _clean_text(self.version, "ruleset version"))


@dataclass(frozen=True, slots=True)
class PlayerDetails:
    """Editable roster information for a player."""

    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean_text(self.name, "name"))
        object.__setattr__(self, "wespa_id", _clean_optional_text(self.wespa_id, "wespa_id"))
        object.__setattr__(self, "rating", _clean_rating(self.rating))
        object.__setattr__(self, "country", _clean_optional_text(self.country, "country"))


@dataclass(frozen=True, slots=True)
class Player:
    """A player entered in one division."""

    id: PlayerId
    display_number: int
    details: PlayerDetails

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "display_number",
            _positive_int(self.display_number, "display_number"),
        )


@dataclass(frozen=True, slots=True)
class Division:
    """An ordered roster of players within a tournament."""

    id: DivisionId
    name: str
    players: tuple[Player, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean_text(self.name, "division name"))
        players = tuple(sorted(self.players, key=lambda player: player.display_number))
        player_ids: set[PlayerId] = set()
        display_numbers: set[int] = set()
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
        object.__setattr__(self, "players", players)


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
    divisions: tuple[Division, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _clean_text(self.name, "tournament name"))
        object.__setattr__(
            self, "planned_rounds", _positive_int(self.planned_rounds, "planned_rounds")
        )
        object.__setattr__(
            self, "state_version", _positive_int(self.state_version, "state_version")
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
    ) -> "Tournament":
        """Create a new tournament in setup at state version 1."""
        return cls(
            id=id,
            name=name,
            ruleset=ruleset,
            planned_rounds=planned_rounds,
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
    ) -> "Tournament":
        """Change editable tournament configuration during setup."""
        self._require_setup("reconfigure the tournament")
        if name is None and ruleset is None and planned_rounds is None:
            raise InvalidValueError(
                "tournament", "at least one configuration value must be provided"
            )
        return replace(
            self,
            name=self.name if name is None else name,
            ruleset=self.ruleset if ruleset is None else ruleset,
            planned_rounds=(self.planned_rounds if planned_rounds is None else planned_rounds),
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
        renamed = Division(id=division.id, name=name, players=division.players)
        return self._replace_division(division_index, renamed)

    def remove_division(self, division_id: DivisionId) -> "Tournament":
        """Remove an empty division during setup."""
        self._require_setup("remove a division")
        division_index = self._division_index(division_id)
        if self.divisions[division_index].players:
            raise DivisionNotEmptyError(division_id)
        divisions = self.divisions[:division_index] + self.divisions[division_index + 1 :]
        return replace(
            self,
            divisions=divisions,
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

    def remove_player(self, player_id: PlayerId) -> "Tournament":
        """Remove a player during setup without renumbering anyone else."""
        self._require_setup("remove a player")
        division_index, player = self._locate_player(player_id)
        division = self.divisions[division_index]
        remaining = tuple(existing for existing in division.players if existing.id != player.id)
        updated = Division(id=division.id, name=division.name, players=remaining)
        return self._replace_division(division_index, updated)

    def start(self) -> "Tournament":
        """Move a ready tournament from setup to in progress."""
        if self.status is not TournamentStatus.SETUP:
            raise InvalidTransitionError("start the tournament", self.status.value)
        issues = self.readiness_issues()
        if issues:
            raise TournamentNotReadyError(issues)
        return replace(
            self,
            status=TournamentStatus.IN_PROGRESS,
            state_version=self.state_version + 1,
        )

    def complete(self) -> "Tournament":
        """Move a tournament in progress to completed."""
        if self.status is not TournamentStatus.IN_PROGRESS:
            raise InvalidTransitionError("complete the tournament", self.status.value)
        return replace(
            self,
            status=TournamentStatus.COMPLETED,
            state_version=self.state_version + 1,
        )

    def _require_setup(self, operation: str) -> None:
        if self.status is not TournamentStatus.SETUP:
            raise TournamentNotInSetupError(operation, self.status.value)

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
        updated = Division(id=division.id, name=division.name, players=players)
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
        )
        divisions = list(self.divisions)
        if source_index == target_index:
            players = (
                *(existing for existing in target.players if existing.id != player.id),
                moved,
            )
            divisions[target_index] = Division(id=target.id, name=target.name, players=players)
        else:
            source = self.divisions[source_index]
            source_players = tuple(
                existing for existing in source.players if existing.id != player.id
            )
            divisions[source_index] = Division(
                id=source.id, name=source.name, players=source_players
            )
            divisions[target_index] = Division(
                id=target.id,
                name=target.name,
                players=(*target.players, moved),
            )
        return replace(
            self,
            divisions=tuple(divisions),
            state_version=self.state_version + 1,
        )
