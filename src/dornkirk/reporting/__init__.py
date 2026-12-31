"""Deterministic, self-contained printable tournament reports."""

from dornkirk.reporting.models import (
    PairingBoardReport,
    PairingRoundReport,
    PairingsDivisionReport,
    ReportBundle,
    ScorecardReport,
    ScorecardRoundReport,
    StandingsDivisionReport,
    StandingsRowReport,
)
from dornkirk.reporting.render import (
    ReportPaths,
    render_index,
    render_pairings,
    render_scorecards,
    render_standings,
    write_report_bundle,
)

__all__ = [
    "PairingBoardReport",
    "PairingRoundReport",
    "PairingsDivisionReport",
    "ReportBundle",
    "ReportPaths",
    "ScorecardReport",
    "ScorecardRoundReport",
    "StandingsDivisionReport",
    "StandingsRowReport",
    "render_index",
    "render_pairings",
    "render_scorecards",
    "render_standings",
    "write_report_bundle",
]
