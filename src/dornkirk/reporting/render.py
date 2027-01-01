"""Self-contained HTML rendering for deterministic tournament reports."""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path

from dornkirk.reporting.models import (
    PairingRoundReport,
    PairingsDivisionReport,
    ReportBundle,
    ScorecardReport,
    StandingsDivisionReport,
)

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; margin: 0;
       color: #17202a; background: #f5f7f9; line-height: 1.4; }
main { max-width: 1100px; margin: 0 auto; padding: 1.5rem; }
header.page { margin-bottom: 1.25rem; }
h1, h2, h3 { margin: 0.4rem 0 0.7rem; line-height: 1.2; }
h2 { margin-top: 1.7rem; border-bottom: 2px solid #c9d2dc; padding-bottom: 0.25rem; }
h3 { margin-top: 1.2rem; }
.meta { color: #53606d; font-size: 0.92rem; }
nav { margin: 0.8rem 0 1.2rem; display: flex; gap: 0.7rem; flex-wrap: wrap; }
nav a, a { color: #155a9c; }
table { width: 100%; border-collapse: collapse; background: #fff; margin: 0.4rem 0 1rem; }
th, td { border: 1px solid #cbd4de; padding: 0.38rem 0.5rem; text-align: left;
         vertical-align: top; }
th { background: #e9eef4; font-weight: 650; }
td.num, th.num { text-align: right; white-space: nowrap; }
tr { break-inside: avoid; }
.card { background: #fff; border: 1px solid #cbd4de; border-radius: 0.4rem;
        padding: 0.8rem 1rem; margin: 0.8rem 0 1.2rem; break-inside: avoid; }
.card h3 { margin-top: 0; }
ul.plain { margin: 0.3rem 0 0.8rem; padding-left: 1.2rem; }
@media print {
  body { background: #fff; }
  main { max-width: none; padding: 0; }
  nav { display: none; }
  h2 { break-after: avoid; }
  h3 { break-after: avoid; }
  .scorecard { break-after: page; }
  .scorecard:last-child { break-after: auto; }
}
"""


@dataclass(frozen=True, slots=True)
class ReportPaths:
    """Files written for one report bundle."""

    output_directory: Path
    index: Path
    pairings: Path
    standings: Path
    scorecards: Path


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _page(title: str, tournament_name: str, ruleset: str, state_version: int, body: str) -> str:
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_e(title)} — {_e(tournament_name)}</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n<main>\n"
        f'<header class="page"><h1>{_e(title)}</h1>'
        f'<div class="meta">{_e(tournament_name)} &middot; '
        f"{_e(ruleset)} &middot; state version {state_version}</div></header>\n"
        f"{_nav()}\n{body}\n</main>\n</body>\n</html>\n"
    )


def _nav() -> str:
    return (
        '<nav><a href="index.html">Index</a> <a href="pairings.html">Pairings</a> '
        '<a href="standings.html">Standings</a> '
        '<a href="scorecards.html">Scorecards</a></nav>'
    )


def render_index(bundle: ReportBundle) -> str:
    """Render the report navigation page."""

    body = (
        '<h2>Reports</h2>\n<ul class="plain">\n'
        '<li><a href="pairings.html">Pairings by division and round</a></li>\n'
        '<li><a href="standings.html">Standings by division</a></li>\n'
        '<li><a href="scorecards.html">Printable player scorecards</a></li>\n'
        "</ul>\n"
    )
    return _page(
        "Tournament reports", bundle.tournament_name, bundle.ruleset, bundle.state_version, body
    )


def _render_pairings_division(division: PairingsDivisionReport) -> str:
    parts = [f"<h2>{_e(division.division_name)}</h2>\n"]
    if not division.rounds:
        parts.append("<p>No rounds have been created.</p>\n")
        return "".join(parts)
    for round_ in division.rounds:
        parts.append(_render_pairing_round(round_))
    return "".join(parts)


def _render_pairing_round(round_: PairingRoundReport) -> str:
    parts = [
        f'<h3>Round {round_.round_number} <span class="meta">({_e(round_.status)})</span></h3>\n'
    ]
    if round_.boards:
        parts.append(
            '<table><thead><tr><th class="num">Board</th><th>Player 1</th>'
            "<th>Player 2</th><th>First</th><th>Result</th></tr></thead><tbody>\n"
        )
        for board in round_.boards:
            parts.append(
                f'<tr><td class="num">{_e(board.board_number)}</td>'
                f"<td>{_e(board.player_1)}</td><td>{_e(board.player_2)}</td>"
                f"<td>{_e(board.first_player)}</td><td>{_e(board.result)}</td></tr>\n"
            )
        parts.append("</tbody></table>\n")
    if round_.standalone_outcomes:
        parts.append('<ul class="plain">\n')
        for entry in round_.standalone_outcomes:
            parts.append(f"<li>{_e(entry)}</li>\n")
        parts.append("</ul>\n")
    if not round_.boards and not round_.standalone_outcomes:
        parts.append("<p>No pairings have been recorded.</p>\n")
    return "".join(parts)


def render_pairings(bundle: ReportBundle) -> str:
    """Render all division pairing sheets."""

    if not bundle.pairings:
        body = "<h2>Pairings</h2>\n<p>There are no divisions.</p>\n"
    else:
        body = "".join(_render_pairings_division(division) for division in bundle.pairings)
    return _page("Pairings", bundle.tournament_name, bundle.ruleset, bundle.state_version, body)


def _render_standings_division(division: StandingsDivisionReport) -> str:
    parts = [f"<h2>{_e(division.division_name)}</h2>\n"]
    if not division.rows:
        parts.append("<p>No players are in this division.</p>\n")
        return "".join(parts)
    parts.append(
        '<table><thead><tr><th class="num">Rank</th><th>Player</th><th>Status</th>'
        '<th class="num">Pts</th><th class="num">Spread</th><th class="num">W</th>'
        '<th class="num">D</th><th class="num">L</th><th class="num">Byes</th>'
        '<th class="num">Forfeits</th><th class="num">Games</th></tr></thead><tbody>\n'
    )
    for row in division.rows:
        parts.append(
            f'<tr><td class="num">{row.rank}</td><td>{_e(row.player)}</td>'
            f'<td>{_e(row.status)}</td><td class="num">{_e(row.points)}</td>'
            f'<td class="num">{_e(row.spread)}</td><td class="num">{row.wins}</td>'
            f'<td class="num">{row.draws}</td><td class="num">{row.losses}</td>'
            f'<td class="num">{row.byes}</td><td class="num">{row.forfeits}</td>'
            f'<td class="num">{row.played}</td></tr>\n'
        )
    parts.append("</tbody></table>\n")
    return "".join(parts)


def render_standings(bundle: ReportBundle) -> str:
    """Render all division standings."""

    if not bundle.standings:
        body = "<h2>Standings</h2>\n<p>There are no divisions.</p>\n"
    else:
        body = "".join(_render_standings_division(division) for division in bundle.standings)
    return _page("Standings", bundle.tournament_name, bundle.ruleset, bundle.state_version, body)


def _render_scorecard(card: ScorecardReport) -> str:
    meta = [f"#{card.player_number} {card.player_name}"]
    if card.rating:
        meta.append(f"rating {card.rating}")
    if card.country:
        meta.append(card.country)
    if card.wespa_id:
        meta.append(f"WESPA {card.wespa_id}")
    if card.fixed_board:
        meta.append(f"fixed board {card.fixed_board}")
    meta.append(card.validation)
    parts = [
        f'<section class="card scorecard"><h3>{_e(card.division_name)} '
        f"&middot; {_e(card.player_name)}</h3>\n"
        f'<div class="meta">{_e(" · ".join(meta))}</div>\n'
        '<table><thead><tr><th class="num">Round</th><th>Opponent</th>'
        "<th>Result</th><th>Score</th></tr></thead><tbody>\n"
    ]
    for entry in card.rounds:
        parts.append(
            f'<tr><td class="num">{entry.round_number}</td><td>{_e(entry.opponent)}</td>'
            f"<td>{_e(entry.result)}</td><td>{_e(entry.score)}</td></tr>\n"
        )
    parts.append("</tbody></table></section>\n")
    return "".join(parts)


def render_scorecards(bundle: ReportBundle) -> str:
    """Render printable scorecards for every player."""

    if not bundle.scorecards:
        body = "<h2>Scorecards</h2>\n<p>There are no players.</p>\n"
    else:
        body = "".join(_render_scorecard(card) for card in bundle.scorecards)
    return _page("Scorecards", bundle.tournament_name, bundle.ruleset, bundle.state_version, body)


def write_report_bundle(bundle: ReportBundle, output_directory: Path) -> ReportPaths:
    """Write all report HTML files into ``output_directory``."""

    output_directory.mkdir(parents=True, exist_ok=True)
    index = output_directory / "index.html"
    pairings = output_directory / "pairings.html"
    standings = output_directory / "standings.html"
    scorecards = output_directory / "scorecards.html"
    index.write_text(render_index(bundle), encoding="utf-8", newline="\n")
    pairings.write_text(render_pairings(bundle), encoding="utf-8", newline="\n")
    standings.write_text(render_standings(bundle), encoding="utf-8", newline="\n")
    scorecards.write_text(render_scorecards(bundle), encoding="utf-8", newline="\n")
    return ReportPaths(
        output_directory=output_directory,
        index=index,
        pairings=pairings,
        standings=standings,
        scorecards=scorecards,
    )
