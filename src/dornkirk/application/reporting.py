"""Build deterministic report view models from an official tournament snapshot."""

from __future__ import annotations

from pathlib import Path

from dornkirk.application.errors import ArtifactOutputError
from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    GameOutcome,
    Player,
    PlayerId,
    Round,
    StandaloneOutcomeKind,
    Tournament,
)
from dornkirk.reporting import (
    PairingBoardReport,
    PairingRoundReport,
    PairingsDivisionReport,
    ReportBundle,
    ReportPaths,
    ScorecardReport,
    ScorecardRoundReport,
    StandingsDivisionReport,
    StandingsRowReport,
    write_report_bundle,
)
from dornkirk.rules import calculate_standings


def _player_names(division: Division) -> dict[PlayerId, str]:
    return {
        player.id: f"#{player.display_number} {player.details.name}" for player in division.players
    }


def _outcome_text(board: Board, names: dict[PlayerId, str]) -> str:
    outcome = board.outcome
    if outcome is None:
        return "Not played"
    player_1, player_2 = board.players
    if isinstance(outcome, GameOutcome):
        return f"{names[player_1]} {outcome.score_1}-{outcome.score_2} {names[player_2]}"
    bye_player = outcome.bye_player_id
    forfeit_player = player_2 if bye_player == player_1 else player_1
    return (
        f"{names[bye_player]} bye ({outcome.bye_spread:+d}); "
        f"{names[forfeit_player]} forfeit ({outcome.forfeit_spread:+d})"
    )


def _pairing_round(round_: Round, names: dict[PlayerId, str]) -> PairingRoundReport:
    boards = tuple(
        PairingBoardReport(
            board_number=str(board.number),
            player_1=names[board.players[0]],
            player_2=names[board.players[1]],
            first_player=(
                names[board.first_player_id] if board.first_player_id is not None else "—"
            ),
            result=_outcome_text(board, names),
        )
        for board in round_.boards
    )
    standalone = tuple(
        f"{names[outcome.player_id]}: {outcome.kind.value} ({outcome.spread:+d})"
        for outcome in round_.standalone_outcomes
    )
    return PairingRoundReport(
        round_number=round_.number,
        status=round_.status.value,
        boards=boards,
        standalone_outcomes=standalone,
    )


def _pairings_division(division: Division) -> PairingsDivisionReport:
    names = _player_names(division)
    return PairingsDivisionReport(
        division_name=division.name,
        rounds=tuple(_pairing_round(round_, names) for round_ in division.rounds),
    )


def _points(half_units: int) -> str:
    if half_units % 2 == 0:
        return str(half_units // 2)
    return f"{half_units // 2}.5"


def _standings_division(tournament: Tournament, division: Division) -> StandingsDivisionReport:
    standings = calculate_standings(tournament, division.id)
    rows = tuple(
        StandingsRowReport(
            rank=row.rank,
            player=f"#{row.display_number} {row.player_name}",
            status=row.player_status.value,
            played=row.games_played,
            wins=row.wins,
            draws=row.draws,
            losses=row.losses,
            byes=row.byes,
            forfeits=row.forfeits,
            points=_points(row.points_half_units),
            spread=f"{row.spread:+d}",
        )
        for row in standings.rows
    )
    return StandingsDivisionReport(division_name=division.name, rows=rows)


def _find_player_board(round_: Round, player_id: PlayerId) -> Board | None:
    for board in round_.boards:
        if player_id in board.players:
            return board
    return None


def _scorecard_round(
    round_: Round,
    player: Player,
    names: dict[PlayerId, str],
) -> ScorecardRoundReport:
    board = _find_player_board(round_, player.id)
    if board is None:
        for standalone in round_.standalone_outcomes:
            if standalone.player_id != player.id:
                continue
            label = "Bye" if standalone.kind is StandaloneOutcomeKind.BYE else "Forfeit"
            return ScorecardRoundReport(
                round_number=round_.number,
                opponent="—",
                result=label,
                score=f"{standalone.spread:+d}",
            )
        return ScorecardRoundReport(
            round_number=round_.number,
            opponent="—",
            result="No result" if player.status.value == "withdrawn" else "—",
            score="—",
        )

    other_id = board.players[1] if board.players[0] == player.id else board.players[0]
    board_outcome = board.outcome
    if isinstance(board_outcome, GameOutcome):
        own = board_outcome.score_1 if board.players[0] == player.id else board_outcome.score_2
        other = board_outcome.score_2 if board.players[0] == player.id else board_outcome.score_1
        if own > other:
            result = "Win"
        elif own < other:
            result = "Loss"
        else:
            result = "Draw"
        return ScorecardRoundReport(
            round_number=round_.number,
            opponent=names[other_id],
            result=result,
            score=f"{own}-{other}",
        )
    if isinstance(board_outcome, ByeForfeitOutcome):
        if board_outcome.bye_player_id == player.id:
            return ScorecardRoundReport(
                round_number=round_.number,
                opponent=names[other_id],
                result="Bye",
                score=f"{board_outcome.bye_spread:+d}",
            )
        return ScorecardRoundReport(
            round_number=round_.number,
            opponent=names[other_id],
            result="Forfeit",
            score=f"{board_outcome.forfeit_spread:+d}",
        )
    return ScorecardRoundReport(
        round_number=round_.number,
        opponent=names[other_id],
        result="No result" if player.status.value == "withdrawn" else "—",
        score="—",
    )


def _scorecards(division: Division) -> tuple[ScorecardReport, ...]:
    names = _player_names(division)
    cards: list[ScorecardReport] = []
    for player in division.players:
        details = player.details
        cards.append(
            ScorecardReport(
                division_name=division.name,
                player_number=player.display_number,
                player_name=details.name,
                rating="" if details.rating is None else str(details.rating),
                country=details.country or "",
                wespa_id=details.wespa_id or "",
                validation=details.wespa_validation.status.value,
                rounds=tuple(_scorecard_round(round_, player, names) for round_ in division.rounds),
                fixed_board=(
                    "" if player.fixed_board_number is None else str(player.fixed_board_number)
                ),
            )
        )
    return tuple(cards)


def build_report_bundle(tournament: Tournament) -> ReportBundle:
    """Build report view models using the rules profile's official standings."""

    return ReportBundle(
        tournament_name=tournament.name,
        ruleset=f"{tournament.ruleset.identifier} {tournament.ruleset.version}",
        state_version=tournament.state_version,
        pairings=tuple(_pairings_division(division) for division in tournament.divisions),
        standings=tuple(
            _standings_division(tournament, division) for division in tournament.divisions
        ),
        scorecards=tuple(
            card for division in tournament.divisions for card in _scorecards(division)
        ),
    )


def write_tournament_reports(tournament: Tournament, output_directory: Path) -> ReportPaths:
    """Build and write deterministic reports for one tournament snapshot."""

    return write_report_bundle(build_report_bundle(tournament), output_directory)


class HtmlReportWriter:
    """Write deterministic HTML report artifacts into one authorized directory."""

    def __init__(self, output_directory: Path) -> None:
        self._output_directory = Path(output_directory).expanduser().resolve()

    @property
    def output_directory(self) -> Path:
        """The resolved directory all report files are confined to."""
        return self._output_directory

    def write(self, tournament: Tournament) -> ReportPaths:
        """Write the split report bundle, overwriting matching files in place."""
        if self._output_directory.exists() and not self._output_directory.is_dir():
            raise ArtifactOutputError(
                f"Artifact output path is not a directory: {self._output_directory}"
            )
        try:
            return write_tournament_reports(tournament, self._output_directory)
        except OSError as exc:
            raise ArtifactOutputError(
                f"Could not write HTML artifacts to {self._output_directory}: {exc}"
            ) from exc
