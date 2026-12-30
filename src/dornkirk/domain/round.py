"""Round, board, outcome, and pairing-provenance value objects for division play."""

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from dornkirk.domain.errors import DuplicateError, InvalidValueError
from dornkirk.domain.ids import PlayerId

if TYPE_CHECKING:
    from dornkirk.domain.tournament import RulesetRef


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidValueError(field, "must be a positive integer")
    return value


def _integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidValueError(field, "must be an integer")
    return value


def _clean_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise InvalidValueError(field, "must be a non-empty string")
    cleaned = value.strip()
    if not cleaned:
        raise InvalidValueError(field, "must not be empty")
    return cleaned


class RoundStatus(StrEnum):
    """Derived lifecycle status of a round."""

    DRAFT = "draft"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class StandaloneOutcomeKind(StrEnum):
    """Non-game outcome assigned to an unpaired player."""

    BYE = "bye"
    FORFEIT = "forfeit"


@dataclass(frozen=True, slots=True)
class GameOutcome:
    """Scores of an actual game, aligned with the board's player order."""

    score_1: int
    score_2: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "score_1", _integer(self.score_1, "score_1"))
        object.__setattr__(self, "score_2", _integer(self.score_2, "score_2"))


@dataclass(frozen=True, slots=True)
class ByeForfeitOutcome:
    """A no-show-like result on a board: one player receives a bye, the other a forfeit."""

    bye_player_id: PlayerId
    bye_spread: int
    forfeit_spread: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "bye_spread", _integer(self.bye_spread, "bye_spread"))
        object.__setattr__(
            self,
            "forfeit_spread",
            _integer(self.forfeit_spread, "forfeit_spread"),
        )


type BoardOutcome = GameOutcome | ByeForfeitOutcome


@dataclass(frozen=True, slots=True)
class StandaloneOutcome:
    """A bye or forfeit assigned to a player who is not on a board."""

    player_id: PlayerId
    kind: StandaloneOutcomeKind
    spread: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "spread", _integer(self.spread, "spread"))


@dataclass(frozen=True, slots=True)
class PairingProvenance:
    """Immutable record of how a round's pairing plan was generated."""

    ruleset: "RulesetRef"
    strategy_identifier: str
    strategy_version: str
    input_snapshot: str
    seed: int | None = None

    def __post_init__(self) -> None:
        from dornkirk.domain.tournament import RulesetRef

        if not isinstance(self.ruleset, RulesetRef):
            raise InvalidValueError("ruleset", "must be a RulesetRef")
        object.__setattr__(
            self,
            "strategy_identifier",
            _clean_text(self.strategy_identifier, "strategy_identifier"),
        )
        object.__setattr__(
            self,
            "strategy_version",
            _clean_text(self.strategy_version, "strategy_version"),
        )
        if not isinstance(self.input_snapshot, str):
            raise InvalidValueError("input_snapshot", "must be a non-empty string")
        if not self.input_snapshot.strip():
            raise InvalidValueError("input_snapshot", "must not be empty")
        if self.seed is not None:
            object.__setattr__(self, "seed", _integer(self.seed, "seed"))


@dataclass(frozen=True, slots=True)
class Board:
    """One board in a round, optionally holding its outcome."""

    number: int
    players: tuple[PlayerId, PlayerId]
    first_player_id: PlayerId | None = None
    outcome: BoardOutcome | None = None

    def __post_init__(self) -> None:
        number = _positive_int(self.number, "board number")
        players = self.players
        if len(players) != 2:
            raise InvalidValueError("players", "a board must contain exactly two players")
        if players[0] == players[1]:
            raise InvalidValueError("players", "a board must contain two different players")
        if self.first_player_id is not None and self.first_player_id not in players:
            raise InvalidValueError("first_player_id", "must be one of the players on the board")
        if (
            isinstance(self.outcome, ByeForfeitOutcome)
            and self.outcome.bye_player_id not in players
        ):
            raise InvalidValueError("bye_player_id", "must be one of the players on the board")
        object.__setattr__(self, "number", number)


@dataclass(frozen=True, slots=True)
class Round:
    """An ordered set of boards and non-game outcomes within one division."""

    number: int
    boards: tuple[Board, ...] = ()
    standalone_outcomes: tuple[StandaloneOutcome, ...] = ()
    participants: tuple[PlayerId, ...] | None = None
    pairing_provenance: PairingProvenance | None = None

    def __post_init__(self) -> None:
        number = _positive_int(self.number, "round number")
        if self.pairing_provenance is not None and not isinstance(
            self.pairing_provenance, PairingProvenance
        ):
            raise InvalidValueError("pairing_provenance", "must be a PairingProvenance or None")
        boards = tuple(sorted(self.boards, key=lambda board: board.number))
        standalone = tuple(
            sorted(self.standalone_outcomes, key=lambda outcome: str(outcome.player_id))
        )

        seen_board_numbers: set[int] = set()
        seen_players: set[PlayerId] = set()
        for board in boards:
            if board.number in seen_board_numbers:
                raise DuplicateError(
                    f"Board number {board.number} appears more than once in round {number}."
                )
            seen_board_numbers.add(board.number)
            for player_id in board.players:
                if player_id in seen_players:
                    raise DuplicateError(
                        f"Player {player_id} appears more than once in round {number}."
                    )
                seen_players.add(player_id)

        standalone_players: set[PlayerId] = set()
        for outcome in standalone:
            if outcome.player_id in standalone_players:
                raise DuplicateError(
                    f"Player {outcome.player_id} has more than one standalone outcome "
                    f"in round {number}."
                )
            if outcome.player_id in seen_players:
                raise DuplicateError(
                    f"Player {outcome.player_id} appears both on a board and in a "
                    f"standalone outcome in round {number}."
                )
            standalone_players.add(outcome.player_id)
            seen_players.add(outcome.player_id)

        participants: tuple[PlayerId, ...] | None
        if self.participants is None:
            if any(board.outcome is not None for board in boards):
                raise InvalidValueError("boards", "a draft round cannot contain board outcomes")
            participants = None
        else:
            participants = tuple(sorted(self.participants, key=str))
            if len(set(participants)) != len(participants):
                raise DuplicateError(
                    f"A player appears more than once in the participants of round {number}."
                )
            participant_ids = set(participants)
            for player_id in seen_players:
                if player_id not in participant_ids:
                    raise InvalidValueError(
                        "participants",
                        f"player {player_id} has an entry but is not a round participant",
                    )

        object.__setattr__(self, "number", number)
        object.__setattr__(self, "boards", boards)
        object.__setattr__(self, "standalone_outcomes", standalone)
        object.__setattr__(self, "participants", participants)

    @property
    def entry_player_ids(self) -> frozenset[PlayerId]:
        """Players assigned to a board or standalone outcome."""
        players = {player_id for board in self.boards for player_id in board.players}
        players.update(outcome.player_id for outcome in self.standalone_outcomes)
        return frozenset(players)

    @property
    def resolved_player_ids(self) -> frozenset[PlayerId]:
        """Players whose outcome in this round is recorded."""
        players = {
            player_id
            for board in self.boards
            if board.outcome is not None
            for player_id in board.players
        }
        players.update(outcome.player_id for outcome in self.standalone_outcomes)
        return frozenset(players)

    @property
    def referenced_player_ids(self) -> frozenset[PlayerId]:
        """All players referenced by entries or the participant snapshot."""
        referenced = set(self.entry_player_ids)
        if self.participants is not None:
            referenced.update(self.participants)
        return frozenset(referenced)

    @property
    def unresolved_player_ids(self) -> frozenset[PlayerId]:
        """Participants without a recorded outcome."""
        if self.participants is None:
            return frozenset()
        return frozenset(self.participants) - self.resolved_player_ids

    @property
    def status(self) -> RoundStatus:
        """Derive draft, in-progress, or completed status."""
        if self.participants is None:
            return RoundStatus.DRAFT
        if not self.unresolved_player_ids:
            return RoundStatus.COMPLETED
        return RoundStatus.IN_PROGRESS
