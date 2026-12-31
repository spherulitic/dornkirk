"""Deterministic WESPA/tsh ``.TOU`` tournament-file export.

The encoding is round-indexed: each player row has exactly one cell per submitted
round. Make-up games fill their original round's cell; entry or audit order never
changes column order.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dornkirk.domain import (
    Board,
    ByeForfeitOutcome,
    Division,
    GameOutcome,
    Player,
    PlayerId,
    Round,
    RoundStatus,
    StandaloneOutcomeKind,
    Tournament,
    WespaValidationStatus,
)


class TouExportError(Exception):
    """Preflight failure for one or more divisions; nothing has been written."""

    def __init__(self, issues: tuple[str, ...]) -> None:
        self.issues = issues
        super().__init__("; ".join(issues))


@dataclass(frozen=True, slots=True)
class TouFile:
    """One rendered division submission file."""

    division_name: str
    division_label: str
    file_name: str
    content: str


@dataclass(frozen=True, slots=True)
class TouExportBundle:
    """All division files for one tournament snapshot and event date."""

    event_date: date
    files: tuple[TouFile, ...]


@dataclass(frozen=True, slots=True)
class _Cell:
    opponent: int
    score: int | str
    first: bool = False


def _label(division_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", division_name.strip()).strip("_").upper()
    return cleaned or "DIVISION"


def _clean_name(name: str) -> str:
    return " ".join(name.split())


def _score_token(score: int | str) -> str:
    if isinstance(score, str):
        return score
    return str(score)


def _board_cells(
    board: Board,
    numbers: dict[PlayerId, int],
) -> dict[PlayerId, _Cell]:
    outcome = board.outcome
    if isinstance(outcome, GameOutcome):
        player_1, player_2 = board.players
        score_1, score_2 = outcome.score_1, outcome.score_2
        if score_1 > score_2:
            encoded_1, encoded_2 = score_1 + 2000, score_2
        elif score_1 < score_2:
            encoded_1, encoded_2 = score_1, score_2 + 2000
        else:
            encoded_1, encoded_2 = score_1 + 1000, score_2 + 1000
        return {
            player_1: _Cell(
                opponent=numbers[player_2],
                score=encoded_1,
                first=board.first_player_id == player_1,
            ),
            player_2: _Cell(
                opponent=numbers[player_1],
                score=encoded_2,
                first=board.first_player_id == player_2,
            ),
        }
    if isinstance(outcome, ByeForfeitOutcome):
        player_1, player_2 = board.players
        forfeit_player = player_2 if outcome.bye_player_id == player_1 else player_1
        return {
            outcome.bye_player_id: _Cell(
                opponent=numbers[outcome.bye_player_id],
                score=2000 + outcome.bye_spread,
            ),
            forfeit_player: _Cell(
                opponent=numbers[forfeit_player],
                score="0000",
            ),
        }
    return {}


def _round_cells(
    round_: Round,
    players: tuple[Player, ...],
    numbers: dict[PlayerId, int],
    division_name: str,
    issues: list[str],
) -> dict[PlayerId, _Cell]:
    cells: dict[PlayerId, _Cell] = {}
    for board in round_.boards:
        for player_id, cell in _board_cells(board, numbers).items():
            if player_id in cells:
                issues.append(
                    f"{division_name} round {round_.number}: player {player_id} has two results"
                )
                continue
            cells[player_id] = cell
    for outcome in round_.standalone_outcomes:
        if outcome.player_id in cells:
            issues.append(
                f"{division_name} round {round_.number}: player {outcome.player_id} has two results"
            )
            continue
        cells[outcome.player_id] = _Cell(
            opponent=numbers[outcome.player_id],
            score=(2000 + outcome.spread if outcome.kind is StandaloneOutcomeKind.BYE else "0000"),
        )

    for player in players:
        if player.id in cells:
            continue
        if player.status.value == "withdrawn":
            cells[player.id] = _Cell(opponent=numbers[player.id], score="0000")
        else:
            issues.append(
                f"{division_name} round {round_.number}: player #{player.display_number} "
                f"{player.details.name} has no result (resolve it, or withdraw the player "
                "for 0000 padding)"
            )
    return cells


def _render_player_line(
    player: Player,
    round_cells: tuple[_Cell, ...],
    name_width: int,
) -> str:
    rating = 0 if player.details.rating is None else player.details.rating
    parts = [f"{_clean_name(player.details.name):<{name_width}} {rating:04d}"]
    for cell in round_cells:
        opponent = f"+{cell.opponent}" if cell.first else str(cell.opponent)
        parts.append(f"{opponent:>5} {_score_token(cell.score):>4}")
    return "".join(parts)


def _render_division(
    tournament_name: str,
    event_date: date,
    division: Division,
    issues: list[str],
) -> TouFile | None:
    if not division.players:
        issues.append(f"{division.name}: division has no players")
        return None
    if not division.rounds:
        issues.append(f"{division.name}: division has no rounds to export")
        return None

    for player in division.players:
        details = player.details
        status = details.wespa_validation.status
        if status not in (
            WespaValidationStatus.VERIFIED,
            WespaValidationStatus.CONFIRMED_NEW,
        ):
            issues.append(
                f"{division.name}: player #{player.display_number} {details.name} "
                "is unverified; import a WESPA record or confirm a new unrated player"
            )
        if "\n" in details.name or "\r" in details.name or "\t" in details.name:
            issues.append(
                f"{division.name}: player #{player.display_number} name contains control whitespace"
            )

    completed_rounds: list[Round] = []
    for round_ in division.rounds:
        if round_.status is not RoundStatus.COMPLETED:
            issues.append(
                f"{division.name}: round {round_.number} is {round_.status.value}, not completed"
            )
        else:
            completed_rounds.append(round_)
    if len(completed_rounds) != len(division.rounds):
        return None

    players = division.players
    numbers = {player.id: index for index, player in enumerate(players, start=1)}
    cells_by_round = [
        _round_cells(round_, players, numbers, division.name, issues) for round_ in division.rounds
    ]
    if issues and any(issue.startswith(f"{division.name} round ") for issue in issues):
        return None

    label = _label(division.name)
    name_width = max(20, max(len(_clean_name(player.details.name)) for player in players))
    lines = [
        f"*M{event_date:%d.%m.%Y} {tournament_name}",
        f"*{label}",
        " " * 39 + "0",
    ]
    for player in players:
        row_cells = tuple(cells[player.id] for cells in cells_by_round)
        lines.append(_render_player_line(player, row_cells, name_width))
    lines.append("*** END OF FILE ***")
    return TouFile(
        division_name=division.name,
        division_label=label,
        file_name=f"{label}.TOU",
        content="\n".join(lines) + "\n",
    )


def build_tou_export(
    tournament: Tournament,
    *,
    event_date: date,
) -> TouExportBundle:
    """Validate and render one ``.TOU`` file per division without writing files."""

    issues: list[str] = []
    files: list[TouFile] = []
    labels: dict[str, str] = {}
    for division in tournament.divisions:
        label = _label(division.name)
        if label in labels:
            issues.append(
                f"division labels collide: {division.name!r} and {labels[label]!r} "
                f"both become {label}"
            )
        labels[label] = division.name
        file = _render_division(tournament.name, event_date, division, issues)
        if file is not None:
            files.append(file)
    if issues:
        raise TouExportError(tuple(issues))
    return TouExportBundle(event_date=event_date, files=tuple(files))


def write_tou_export(bundle: TouExportBundle, output_directory: Path) -> tuple[Path, ...]:
    """Write all preflighted ``.TOU`` files into ``output_directory``."""

    output_directory.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for file in bundle.files:
        path = output_directory / file.file_name
        path.write_text(file.content, encoding="utf-8", newline="\n")
        paths.append(path)
    return tuple(paths)
