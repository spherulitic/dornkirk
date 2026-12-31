"""UI-agnostic controller/session boundary for the Dornkirk TUI.

The Textual widgets in :mod:`dornkirk.tui.app` only talk to
:class:`TournamentSession`. This module owns the SQLite repository lifecycle
through the public :class:`~dornkirk.storage.SqliteTournamentRepository`
adapter and reads/mutates tournament state only through the public
:class:`~dornkirk.application.TournamentService` API. It intentionally imports
no Textual, SQLite, or assistant-SDK modules so the controller can be tested
(and reused by another front end) without the optional TUI extra.

Standings, round statuses, pairings, outcomes, and roster values are taken
directly from the engine/application objects; the controller only formats them
for display and never recomputes tournament values.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from dornkirk.application import (
    Actor,
    ChangeSource,
    RequestContext,
    TournamentNotFoundError,
    TournamentService,
)
from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    DivisionId,
    GameOutcome,
    Player,
    PlayerDetails,
    PlayerId,
    Round,
    RoundStatus,
    RulesetRef,
    Tournament,
)
from dornkirk.storage import SqliteTournamentRepository, TournamentStorageError

VIEW_NAMES: tuple[str, ...] = ("roster", "pairings", "results", "standings")

TUI_ACTOR = Actor("tui-director", "Tournament Director")
TUI_CONTEXT = RequestContext(TUI_ACTOR, ChangeSource.HUMAN)


class SessionError(Exception):
    """A clear user-facing failure raised by the TUI session/controller."""


class AssistantGateway(Protocol):
    """Placeholder boundary for the future E8.2/E8.3 assistant integration."""

    @property
    def available(self) -> bool: ...

    @property
    def status_text(self) -> str: ...


class DisconnectedAssistant:
    """Default assistant placeholder that works without any provider or SDK."""

    @property
    def available(self) -> bool:
        return False

    @property
    def status_text(self) -> str:
        return (
            "Assistant disconnected (structured browsing works without it; "
            "E8.2/E8.3 will connect score entry and conversation)"
        )


@dataclass(frozen=True, slots=True)
class PlayerEntry:
    """One player parsed from the create-tournament form."""

    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None


def parse_player_lines(text: str) -> tuple[PlayerEntry, ...]:
    """Parse ``Name | rating | country | wespa_id`` lines from the create form.

    Only the name is required; blank fields and blank/comment lines are ignored.
    """

    entries: list[PlayerEntry] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) > 4:
            raise ValueError(
                f"line {line_number}: expected 'Name | rating | country | wespa_id' "
                "with at most four fields."
            )
        name = parts[0]
        if not name:
            raise ValueError(f"line {line_number}: player name must not be empty.")
        rating: int | None = None
        if len(parts) > 1 and parts[1]:
            try:
                rating = int(parts[1])
            except ValueError:
                raise ValueError(
                    f"line {line_number}: rating must be a non-negative integer."
                ) from None
            if rating < 0:
                raise ValueError(f"line {line_number}: rating must be a non-negative integer.")
        country = parts[2] if len(parts) > 2 and parts[2] else None
        wespa_id = parts[3] if len(parts) > 3 and parts[3] else None
        entries.append(PlayerEntry(name=name, wespa_id=wespa_id, rating=rating, country=country))
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class SessionHeader:
    """Current tournament/division/round context for the shell header."""

    path: str
    tournament_name: str
    status: str
    state_version: int
    ruleset: str
    planned_rounds: int
    division_name: str
    division_position: str
    round_label: str
    artifact_hint: str | None
    assistant_status: str
    assistant_available: bool


@dataclass(frozen=True, slots=True)
class DivisionView:
    """One division choice with direct engine counts."""

    index: int
    name: str
    player_count: int
    round_count: int


@dataclass(frozen=True, slots=True)
class RoundChoice:
    """One existing round in the selected division."""

    number: int
    status: str


@dataclass(frozen=True, slots=True)
class RosterRow:
    """Direct roster values rendered for one player."""

    display_number: int
    player_name: str
    details: str
    status: str


@dataclass(frozen=True, slots=True)
class RosterView:
    """Structured division roster plus an empty-state message."""

    division_name: str | None
    rows: tuple[RosterRow, ...]
    message: str


@dataclass(frozen=True, slots=True)
class BoardRow:
    """Direct board pairing/status values for one round."""

    board_number: int
    player_1: str
    player_2: str
    first: str
    outcome: str
    status: str


@dataclass(frozen=True, slots=True)
class StandaloneRow:
    """Direct standalone bye/forfeit row for one round."""

    kind: str
    player: str
    spread: str


@dataclass(frozen=True, slots=True)
class PairingView:
    """Structured pairings, standalone outcomes, and provenance for one round."""

    round_number: int | None
    round_status: str | None
    provenance: str
    boards: tuple[BoardRow, ...]
    standalone: tuple[StandaloneRow, ...]
    message: str


@dataclass(frozen=True, slots=True)
class RoundResultRow:
    """Results/status summary for one division round."""

    round_number: int
    status: str
    progress: str
    results: str


@dataclass(frozen=True, slots=True)
class ResultsView:
    """All division rounds with their engine-derived statuses/results."""

    rows: tuple[RoundResultRow, ...]
    message: str


@dataclass(frozen=True, slots=True)
class StandingRowView:
    """Direct rules-profile standings values for one player."""

    rank: int
    display_number: int
    player_name: str
    player_status: str
    points: str
    wins: int
    draws: int
    losses: int
    byes: int
    forfeits: int
    games_played: int
    spread: int


@dataclass(frozen=True, slots=True)
class StandingsView:
    """Derived standings rows plus ruleset/empty-state context."""

    ruleset: str
    rows: tuple[StandingRowView, ...]
    message: str


@dataclass(frozen=True, slots=True)
class RefreshResult:
    """Outcome of an explicit refresh from the current service snapshot."""

    version: int
    previous_version: int
    changed: bool
    message: str


def _optional_path(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return Path(text).expanduser()


def _remove_database_files(path: Path) -> None:
    for candidate in (
        path,
        Path(f"{path}-journal"),
        Path(f"{path}-wal"),
        Path(f"{path}-shm"),
    ):
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def _format_details(player: Player) -> str:
    details = player.details
    parts: list[str] = []
    if details.rating is not None:
        parts.append(f"Rating {details.rating}")
    if details.country is not None:
        parts.append(details.country)
    if details.wespa_id is not None:
        parts.append(f"WESPA {details.wespa_id}")
    return " · ".join(parts) if parts else "-"


def _player_label(player: Player) -> str:
    return f"{player.display_number} {player.details.name}"


def _format_spread(value: int) -> str:
    return f"{value:+d}"


def _format_provenance(round_: Round) -> str:
    provenance = round_.pairing_provenance
    if provenance is None:
        return "none (manual draft or unstarted round)"
    seed_label = str(provenance.seed) if provenance.seed is not None else "(none)"
    return (
        f"strategy {provenance.strategy_identifier} v{provenance.strategy_version}, "
        f"seed {seed_label}, "
        f"ruleset {provenance.ruleset.identifier} {provenance.ruleset.version}"
    )


def _board_outcome_text(
    board: Board,
    labels: Mapping[PlayerId, str],
    round_status: RoundStatus,
) -> tuple[str, str]:
    outcome = board.outcome
    if outcome is None:
        status = "draft" if round_status is RoundStatus.DRAFT else "unresolved"
        return "-", status
    player_1, player_2 = board.players
    label_1 = labels.get(player_1, str(player_1))
    label_2 = labels.get(player_2, str(player_2))
    if isinstance(outcome, GameOutcome):
        return f"{label_1} {outcome.score_1} - {outcome.score_2} {label_2}", "recorded"
    if isinstance(outcome, ByeForfeitOutcome):
        bye_id = outcome.bye_player_id
        forfeit_id = player_2 if bye_id == player_1 else player_1
        bye_label = labels.get(bye_id, str(bye_id))
        forfeit_label = labels.get(forfeit_id, str(forfeit_id))
        return (
            f"Bye: {bye_label} ({_format_spread(outcome.bye_spread)}); "
            f"Forfeit: {forfeit_label} ({_format_spread(outcome.forfeit_spread)})",
            "recorded",
        )


def _round_result_parts(round_: Round, labels: Mapping[PlayerId, str]) -> list[str]:
    parts: list[str] = []
    for board in round_.boards:
        outcome = board.outcome
        if outcome is None:
            continue
        player_1, player_2 = board.players
        label_1 = labels.get(player_1, str(player_1))
        label_2 = labels.get(player_2, str(player_2))
        if isinstance(outcome, GameOutcome):
            parts.append(
                f"Board {board.number}: {label_1} {outcome.score_1} - {outcome.score_2} {label_2}"
            )
        elif isinstance(outcome, ByeForfeitOutcome):
            bye_id = outcome.bye_player_id
            forfeit_id = player_2 if bye_id == player_1 else player_1
            bye_label = labels.get(bye_id, str(bye_id))
            forfeit_label = labels.get(forfeit_id, str(forfeit_id))
            parts.append(
                f"Board {board.number}: bye {bye_label} "
                f"({_format_spread(outcome.bye_spread)}), forfeit {forfeit_label} "
                f"({_format_spread(outcome.forfeit_spread)})"
            )
    for standalone in round_.standalone_outcomes:
        label = labels.get(standalone.player_id, str(standalone.player_id))
        parts.append(f"{label} {standalone.kind.value} ({_format_spread(standalone.spread)})")
    return parts


class TournamentSession:
    """Own one opened/created tournament repository and expose structured views."""

    def __init__(self, *, assistant: AssistantGateway | None = None) -> None:
        self._assistant: AssistantGateway = (
            DisconnectedAssistant() if assistant is None else assistant
        )
        self._repository: SqliteTournamentRepository | None = None
        self._service: TournamentService | None = None
        self._tournament: Tournament | None = None
        self._path: Path | None = None
        self._artifact_hint: Path | None = None
        self._division_index = 0
        self._round_number: int | None = None
        self._last_refresh_version: int | None = None
        self.status_note = "Ready."

    @property
    def assistant(self) -> AssistantGateway:
        """The injected assistant gateway (disconnected by default)."""

        return self._assistant

    @property
    def assistant_status(self) -> str:
        return self._assistant.status_text

    @property
    def assistant_available(self) -> bool:
        return self._assistant.available

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def artifact_hint(self) -> Path | None:
        return self._artifact_hint

    @property
    def is_open(self) -> bool:
        return self._service is not None and self._tournament is not None

    @property
    def tournament(self) -> Tournament:
        return self._require_tournament()

    @property
    def division_count(self) -> int:
        return len(self._require_tournament().divisions)

    @property
    def selected_division_index(self) -> int | None:
        if self._current_division() is None:
            return None
        return self._division_index

    @property
    def selected_division_name(self) -> str | None:
        division = self._current_division()
        return None if division is None else division.name

    @property
    def selected_round_number(self) -> int | None:
        return self._round_number

    @property
    def round_numbers(self) -> tuple[int, ...]:
        division = self._current_division()
        if division is None:
            return ()
        return tuple(round_.number for round_ in division.rounds)

    def _require_service(self) -> TournamentService:
        if self._service is None:
            raise SessionError("No tournament is open.")
        return self._service

    def _require_tournament(self) -> Tournament:
        if self._tournament is None:
            raise SessionError("No tournament is open.")
        return self._tournament

    def _current_division(self) -> Division | None:
        if self._tournament is None or not self._tournament.divisions:
            return None
        index = min(max(self._division_index, 0), len(self._tournament.divisions) - 1)
        return self._tournament.divisions[index]

    def _current_round(self) -> Round | None:
        division = self._current_division()
        if division is None or self._round_number is None:
            return None
        for round_ in division.rounds:
            if round_.number == self._round_number:
                return round_
        return None

    def _replace_loaded(
        self,
        repository: SqliteTournamentRepository,
        service: TournamentService,
        tournament: Tournament,
        path: Path,
        artifact_hint: Path | None,
    ) -> None:
        previous_repository = self._repository
        self._repository = repository
        self._service = service
        self._tournament = tournament
        self._path = path
        self._artifact_hint = artifact_hint
        self._division_index = 0
        self._round_number = None
        division = self._current_division()
        if division is not None and division.rounds:
            self._round_number = division.rounds[-1].number
        self._last_refresh_version = tournament.state_version
        if previous_repository is not None and previous_repository is not repository:
            previous_repository.close()

    def open_tournament(
        self,
        path: str | Path,
        *,
        artifact_hint: str | Path | None = None,
    ) -> None:
        """Open an existing tournament database through the public repository adapter."""

        raw_path = str(path).strip()
        if not raw_path:
            raise SessionError("Enter a tournament file path.")
        file_path = Path(raw_path).expanduser()
        repository: SqliteTournamentRepository | None = None
        try:
            repository = SqliteTournamentRepository.open(file_path)
            service = TournamentService(repository)
            tournament = service.get_tournament()
        except Exception as exc:
            if repository is not None:
                repository.close()
            if isinstance(exc, TournamentNotFoundError):
                raise SessionError(f"Tournament file contains no tournament: {file_path}") from exc
            if isinstance(exc, (TournamentStorageError, OSError)):
                raise SessionError(str(exc)) from exc
            raise SessionError(f"Could not open tournament file {file_path}: {exc}") from exc
        self._replace_loaded(
            repository,
            service,
            tournament,
            file_path,
            _optional_path(artifact_hint),
        )
        self.status_note = (
            f"Opened {tournament.name!r} from {file_path} (v{tournament.state_version})."
        )

    def create_tournament(
        self,
        path: str | Path,
        *,
        name: str,
        ruleset_identifier: str = "wespa",
        ruleset_version: str = "0.1",
        planned_rounds: int = 5,
        default_bye_spread: int = 100,
        default_forfeit_spread: int = -100,
        division_name: str = "Open",
        players: Sequence[PlayerEntry] = (),
        artifact_hint: str | Path | None = None,
    ) -> None:
        """Create a new tournament database through public application APIs."""

        raw_path = str(path).strip()
        if not raw_path:
            raise SessionError("Enter a path for the new tournament file.")
        file_path = Path(raw_path).expanduser()
        if file_path.exists() or file_path.is_symlink():
            raise SessionError(f"Refusing to overwrite existing tournament file: {file_path}")
        if not file_path.parent.is_dir():
            raise SessionError(f"Parent directory does not exist for tournament file: {file_path}")

        cleaned_name = name.strip()
        if not cleaned_name:
            raise SessionError("Tournament name must not be empty.")
        cleaned_division = division_name.strip()
        if not cleaned_division:
            raise SessionError("Division name must not be empty.")
        if isinstance(planned_rounds, bool) or planned_rounds <= 0:
            raise SessionError("Planned rounds must be a positive integer.")
        for field_name, value in (
            ("Default bye spread", default_bye_spread),
            ("Default forfeit spread", default_forfeit_spread),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise SessionError(f"{field_name} must be an integer.")
        try:
            ruleset = RulesetRef(ruleset_identifier, ruleset_version)
        except Exception as exc:
            raise SessionError(f"Invalid ruleset: {exc}") from exc
        try:
            player_details = tuple(
                PlayerDetails(
                    name=entry.name,
                    wespa_id=entry.wespa_id,
                    rating=entry.rating,
                    country=entry.country,
                )
                for entry in players
            )
        except Exception as exc:
            raise SessionError(f"Invalid player entry: {exc}") from exc

        repository: SqliteTournamentRepository | None = None
        created = False
        try:
            repository = SqliteTournamentRepository.create_file(file_path)
            created = True
            service = TournamentService(repository)
            service.create_tournament(
                name=cleaned_name,
                ruleset=ruleset,
                planned_rounds=planned_rounds,
                default_bye_spread=default_bye_spread,
                default_forfeit_spread=default_forfeit_spread,
                context=TUI_CONTEXT,
            )
            tournament = service.add_division(cleaned_division, context=TUI_CONTEXT)
            division_id = self._division_id_named(tournament, cleaned_division)
            for details in player_details:
                tournament = service.add_player(
                    division_id,
                    details,
                    context=TUI_CONTEXT,
                )
            tournament = service.get_tournament()
        except Exception as exc:
            if repository is not None:
                repository.close()
            if created:
                _remove_database_files(file_path)
            if isinstance(exc, SessionError):
                raise
            raise SessionError(f"Could not create tournament file {file_path}: {exc}") from exc

        self._replace_loaded(
            repository,
            service,
            tournament,
            file_path,
            _optional_path(artifact_hint),
        )
        self.status_note = (
            f"Created {tournament.name!r} in {file_path} (v{tournament.state_version})."
        )

    @staticmethod
    def _division_id_named(tournament: Tournament, name: str) -> DivisionId:
        for division in tournament.divisions:
            if division.name == name:
                return division.id
        raise SessionError(f"Created division {name!r} was not found in the tournament.")

    def refresh(self) -> RefreshResult:
        """Re-read the current service snapshot without mutating tournament state."""

        service = self._require_service()
        previous_snapshot = self._require_tournament()
        previous_version = previous_snapshot.state_version
        try:
            tournament = service.get_tournament()
        except Exception as exc:
            raise SessionError(f"Could not refresh tournament: {exc}") from exc
        self._tournament = tournament
        self._clamp_selection()
        self._last_refresh_version = tournament.state_version
        changed = tournament != previous_snapshot
        suffix = "state updated" if changed else "no changes"
        message = f"Refreshed to v{tournament.state_version} ({suffix})."
        self.status_note = message
        return RefreshResult(
            version=tournament.state_version,
            previous_version=previous_version,
            changed=changed,
            message=message,
        )

    def close(self) -> None:
        """Close the repository cleanly; safe to call more than once."""

        repository = self._repository
        self._repository = None
        self._service = None
        self._tournament = None
        self._path = None
        self._artifact_hint = None
        self._division_index = 0
        self._round_number = None
        self._last_refresh_version = None
        if repository is not None:
            repository.close()

    def _clamp_selection(self) -> None:
        tournament = self._tournament
        if tournament is None or not tournament.divisions:
            self._division_index = 0
            self._round_number = None
            return
        self._division_index = min(max(self._division_index, 0), len(tournament.divisions) - 1)
        division = tournament.divisions[self._division_index]
        numbers = [round_.number for round_ in division.rounds]
        if not numbers:
            self._round_number = None
        elif self._round_number not in numbers:
            self._round_number = numbers[-1]

    def select_division_index(self, index: int) -> bool:
        """Select a division by display index, preserving the round when available."""

        tournament = self._require_tournament()
        if not tournament.divisions:
            return False
        clamped = min(max(index, 0), len(tournament.divisions) - 1)
        if clamped == self._division_index:
            return False
        preferred_round = self._round_number
        self._division_index = clamped
        division = tournament.divisions[clamped]
        numbers = [round_.number for round_ in division.rounds]
        if not numbers:
            self._round_number = None
        elif preferred_round in numbers:
            self._round_number = preferred_round
        else:
            self._round_number = numbers[-1]
        return True

    def next_division(self) -> bool:
        """Move to the next division; returns False at the boundary."""

        tournament = self._require_tournament()
        if not tournament.divisions or self._division_index >= len(tournament.divisions) - 1:
            return False
        return self.select_division_index(self._division_index + 1)

    def previous_division(self) -> bool:
        """Move to the previous division; returns False at the boundary."""

        tournament = self._require_tournament()
        if not tournament.divisions or self._division_index <= 0:
            return False
        return self.select_division_index(self._division_index - 1)

    def select_round(self, number: int) -> bool:
        """Select an existing round number in the current division."""

        division = self._current_division()
        if division is None:
            return False
        if number not in {round_.number for round_ in division.rounds}:
            return False
        if number == self._round_number:
            return False
        self._round_number = number
        return True

    def next_round(self) -> bool:
        """Move to the next round in the division; returns False at the boundary."""

        numbers = self.round_numbers
        if not numbers:
            return False
        if self._round_number is None:
            self._round_number = numbers[0]
            return True
        try:
            position = numbers.index(self._round_number)
        except ValueError:
            self._round_number = numbers[-1]
            return True
        if position >= len(numbers) - 1:
            return False
        self._round_number = numbers[position + 1]
        return True

    def previous_round(self) -> bool:
        """Move to the previous round in the division; returns False at the boundary."""

        numbers = self.round_numbers
        if not numbers:
            return False
        if self._round_number is None:
            self._round_number = numbers[-1]
            return True
        try:
            position = numbers.index(self._round_number)
        except ValueError:
            self._round_number = numbers[-1]
            return True
        if position <= 0:
            return False
        self._round_number = numbers[position - 1]
        return True

    def division_choices(self) -> tuple[DivisionView, ...]:
        tournament = self._require_tournament()
        return tuple(
            DivisionView(
                index=index,
                name=division.name,
                player_count=len(division.players),
                round_count=len(division.rounds),
            )
            for index, division in enumerate(tournament.divisions)
        )

    def round_choices(self) -> tuple[RoundChoice, ...]:
        division = self._current_division()
        if division is None:
            return ()
        return tuple(
            RoundChoice(number=round_.number, status=round_.status.value)
            for round_ in division.rounds
        )

    def header(self) -> SessionHeader:
        """Build the shell's current context/status header values."""

        tournament = self._require_tournament()
        if self._path is None:
            raise SessionError("No tournament path is open.")
        division = self._current_division()
        if division is None:
            division_name = "No divisions"
            division_position = "-"
            round_label = "No division selected"
        else:
            division_name = division.name
            division_position = f"{self._division_index + 1}/{len(tournament.divisions)}"
            numbers = [round_.number for round_ in division.rounds]
            if not numbers:
                round_label = f"No rounds yet ({len(numbers)}/{tournament.planned_rounds} created)"
            elif self._round_number is None:
                round_label = "No round selected"
            else:
                round_ = self._current_round()
                if round_ is None:
                    round_label = "No round selected"
                else:
                    round_label = f"Round {round_.number}/{len(numbers)} ({round_.status.value})"
        return SessionHeader(
            path=str(self._path),
            tournament_name=tournament.name,
            status=tournament.status.value,
            state_version=tournament.state_version,
            ruleset=f"{tournament.ruleset.identifier} {tournament.ruleset.version}",
            planned_rounds=tournament.planned_rounds,
            division_name=division_name,
            division_position=division_position,
            round_label=round_label,
            artifact_hint=(str(self._artifact_hint) if self._artifact_hint is not None else None),
            assistant_status=self._assistant.status_text,
            assistant_available=self._assistant.available,
        )

    def roster_view(self) -> RosterView:
        """Return roster rows directly from the selected division snapshot."""

        self._require_service()
        division = self._current_division()
        if division is None:
            return RosterView(None, (), "No divisions in this tournament.")
        rows = tuple(
            RosterRow(
                display_number=player.display_number,
                player_name=player.details.name,
                details=_format_details(player),
                status=player.status.value,
            )
            for player in division.players
        )
        message = "" if rows else f"No players in division {division.name!r}."
        return RosterView(division.name, rows, message)

    def pairings_view(self) -> PairingView:
        """Return selected-round pairings/outcomes/provenance from the engine snapshot."""

        self._require_service()
        tournament = self._require_tournament()
        division = self._current_division()
        if division is None:
            return PairingView(None, None, "", (), (), "No divisions in this tournament.")
        if not division.rounds:
            return PairingView(
                None,
                None,
                "",
                (),
                (),
                f"No rounds yet in division {division.name!r} "
                f"(planned {tournament.planned_rounds}).",
            )
        round_ = self._current_round()
        if round_ is None:
            return PairingView(None, None, "", (), (), "No round selected.")
        labels = {player.id: _player_label(player) for player in division.players}
        boards: list[BoardRow] = []
        for board in round_.boards:
            outcome_text, status = _board_outcome_text(board, labels, round_.status)
            first = "-"
            if board.first_player_id is not None:
                first = labels.get(board.first_player_id, str(board.first_player_id))
            boards.append(
                BoardRow(
                    board_number=board.number,
                    player_1=labels.get(board.players[0], str(board.players[0])),
                    player_2=labels.get(board.players[1], str(board.players[1])),
                    first=first,
                    outcome=outcome_text,
                    status=status,
                )
            )
        standalone = tuple(
            StandaloneRow(
                kind=outcome.kind.value,
                player=labels.get(outcome.player_id, str(outcome.player_id)),
                spread=_format_spread(outcome.spread),
            )
            for outcome in round_.standalone_outcomes
        )
        message = ""
        if not boards and not standalone:
            if round_.status is RoundStatus.DRAFT:
                message = f"Draft round {round_.number} has no boards or standalone outcomes yet."
            else:
                message = f"Round {round_.number} has no boards or standalone outcomes."
        return PairingView(
            round_number=round_.number,
            round_status=round_.status.value,
            provenance=_format_provenance(round_),
            boards=tuple(boards),
            standalone=standalone,
            message=message,
        )

    def results_view(self) -> ResultsView:
        """Return status/result summaries for every round in the selected division."""

        self._require_service()
        division = self._current_division()
        if division is None:
            return ResultsView((), "No divisions in this tournament.")
        if not division.rounds:
            return ResultsView((), f"No rounds yet in division {division.name!r}.")
        labels = {player.id: _player_label(player) for player in division.players}
        rows: list[RoundResultRow] = []
        for round_ in division.rounds:
            if round_.participants is None:
                progress = "-"
            else:
                progress = f"{len(round_.resolved_player_ids)}/{len(round_.participants)} resolved"
            parts = _round_result_parts(round_, labels)
            results = "; ".join(parts) if parts else "No outcomes recorded"
            rows.append(
                RoundResultRow(
                    round_number=round_.number,
                    status=round_.status.value,
                    progress=progress,
                    results=results,
                )
            )
        return ResultsView(tuple(rows), "")

    def standings_view(self) -> StandingsView:
        """Return derived standings directly from the application/rules query."""

        service = self._require_service()
        tournament = self._require_tournament()
        division = self._current_division()
        ruleset_label = f"{tournament.ruleset.identifier} {tournament.ruleset.version}"
        if division is None:
            return StandingsView(ruleset_label, (), "No divisions in this tournament.")
        try:
            standings = service.get_division_standings(division.id)
        except Exception as exc:
            return StandingsView(
                ruleset_label,
                (),
                f"Standings unavailable: {exc}",
            )
        rows = tuple(
            StandingRowView(
                rank=row.rank,
                display_number=row.display_number,
                player_name=row.player_name,
                player_status=row.player_status.value,
                points=str(row.points),
                wins=row.wins,
                draws=row.draws,
                losses=row.losses,
                byes=row.byes,
                forfeits=row.forfeits,
                games_played=row.games_played,
                spread=row.spread,
            )
            for row in standings.rows
        )
        message = "" if rows else f"No players in division {division.name!r}."
        return StandingsView(
            f"{standings.ruleset.identifier} {standings.ruleset.version}",
            rows,
            message,
        )


__all__ = [
    "TUI_ACTOR",
    "TUI_CONTEXT",
    "VIEW_NAMES",
    "AssistantGateway",
    "BoardRow",
    "DisconnectedAssistant",
    "DivisionView",
    "PairingView",
    "PlayerEntry",
    "RefreshResult",
    "ResultsView",
    "RosterRow",
    "RosterView",
    "RoundChoice",
    "RoundResultRow",
    "SessionError",
    "SessionHeader",
    "StandaloneRow",
    "StandingRowView",
    "StandingsView",
    "TournamentSession",
    "parse_player_lines",
]
