"""Errors raised by the deterministic simulation package."""


class SimulationError(Exception):
    """Base class for simulation scenario and runner errors."""


class ScenarioValidationError(SimulationError):
    """A semantic or structural simulation-scenario validation failure.

    ``path`` identifies the offending field or table in the authored scenario
    (for example ``scripted_results[1].board``) and ``message`` explains how to
    fix it.
    """

    path: str
    message: str

    def __init__(self, path: str, message: str) -> None:
        self.path = path
        self.message = message
        super().__init__(f"{path}: {message}")


class ScenarioParseError(ScenarioValidationError):
    """A syntax or duplicate-key error in TOML or JSON scenario text."""


class ScriptedResultTargetError(SimulationError):
    """A scripted result did not match the actual paired board.

    The target exists in the plan (division, round, board) but its optional
    player pair does not match the players paired on that board.
    """

    def __init__(
        self,
        *,
        division_key: str,
        round_number: int,
        board_number: int,
        expected_players: tuple[str, str],
        actual_players: tuple[str, str],
    ) -> None:
        self.division_key = division_key
        self.round_number = round_number
        self.board_number = board_number
        self.expected_players = expected_players
        self.actual_players = actual_players
        super().__init__(
            f"Scripted result for division {division_key!r} round {round_number} board "
            f"{board_number} expects players {expected_players!r} but the board has "
            f"{actual_players!r}."
        )


class ArtifactOutputError(SimulationError):
    """A simulation artifact output location could not be used safely.

    Raised before writing any artifact when a requested output directory is an
    existing non-empty path, an existing file, or otherwise unsafe to populate.
    """
