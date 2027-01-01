"""Self-contained HTML rendering for deterministic tournament reports."""

from __future__ import annotations

import html
import os
import tempfile
import unicodedata
from collections import Counter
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
    pairings: tuple[Path, ...]
    standings: tuple[Path, ...]
    scorecards: tuple[Path, ...]
    overwritten: tuple[Path, ...] = ()

    @property
    def files(self) -> tuple[Path, ...]:
        """All generated files with the index first, in deterministic order."""
        return (self.index, *self.pairings, *self.standings, *self.scorecards)


@dataclass(frozen=True, slots=True)
class _PairingPage:
    division: PairingsDivisionReport
    round: PairingRoundReport
    filename: str


@dataclass(frozen=True, slots=True)
class _StandingsPage:
    division: StandingsDivisionReport
    filename: str


@dataclass(frozen=True, slots=True)
class _ScorecardPage:
    card: ScorecardReport
    filename: str


@dataclass(frozen=True, slots=True)
class _DivisionLayout:
    name: str
    slug: str
    pairings: tuple[_PairingPage, ...]
    standings: _StandingsPage
    scorecards: tuple[_ScorecardPage, ...]


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _slug(value: str, fallback: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = "".join(character for character in ascii_text.lower() if character.isalnum())
    return slug or fallback


def _unique_slug(base: str, ordinal: int, used: set[str]) -> str:
    slug = base
    if slug in used:
        slug = f"{base}-{ordinal}"
        suffix = ordinal
        while slug in used:
            suffix += 1
            slug = f"{base}-{suffix}"
    used.add(slug)
    return slug


def _build_layout(bundle: ReportBundle) -> tuple[_DivisionLayout, ...]:
    standings_by_name = {division.division_name: division for division in bundle.standings}
    cards_by_division: dict[str, list[ScorecardReport]] = {}
    for card in bundle.scorecards:
        cards_by_division.setdefault(card.division_name, []).append(card)

    layouts: list[_DivisionLayout] = []
    used_division_slugs: set[str] = set()
    for ordinal, division in enumerate(bundle.pairings, start=1):
        slug = _unique_slug(
            _slug(division.division_name, f"division-{ordinal}"),
            ordinal,
            used_division_slugs,
        )
        standings = standings_by_name.get(
            division.division_name,
            StandingsDivisionReport(division_name=division.division_name, rows=()),
        )
        pairing_pages = tuple(
            _PairingPage(
                division=division,
                round=round_,
                filename=f"pairings-{slug}-{round_.round_number:02d}.html",
            )
            for round_ in division.rounds
        )
        cards = cards_by_division.get(division.division_name, [])
        card_bases = [_slug(card.player_name, f"player-{card.player_number}") for card in cards]
        counts = Counter(card_bases)
        used_card_slugs: set[str] = set()
        card_pages: list[_ScorecardPage] = []
        for card, base in zip(cards, card_bases, strict=True):
            player_slug = f"{base}-{card.player_number}" if counts[base] > 1 else base
            player_slug = _unique_slug(player_slug, card.player_number, used_card_slugs)
            card_pages.append(
                _ScorecardPage(
                    card=card,
                    filename=f"scorecard-{slug}-{player_slug}.html",
                )
            )
        layouts.append(
            _DivisionLayout(
                name=division.division_name,
                slug=slug,
                pairings=pairing_pages,
                standings=_StandingsPage(
                    division=standings,
                    filename=f"standings-{slug}.html",
                ),
                scorecards=tuple(card_pages),
            )
        )
    return tuple(layouts)


def _page(
    title: str,
    tournament_name: str,
    ruleset: str,
    state_version: int,
    body: str,
    *,
    include_nav: bool = True,
) -> str:
    nav = f"{_nav()}\n" if include_nav else ""
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_e(title)} — {_e(tournament_name)}</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n<main>\n"
        f'<header class="page"><h1>{_e(title)}</h1>'
        f'<div class="meta">{_e(tournament_name)} &middot; '
        f"{_e(ruleset)} &middot; state version {state_version}</div></header>\n"
        f"{nav}{body}\n</main>\n</body>\n</html>\n"
    )


def _nav() -> str:
    return '<nav><a href="index.html">Index</a></nav>'


def _render_index_layout(bundle: ReportBundle, layout: tuple[_DivisionLayout, ...]) -> str:
    if not layout:
        body = "<h2>Reports</h2>\n<p>There are no divisions.</p>\n"
    else:
        parts = ["<h2>Reports</h2>\n"]
        for division in layout:
            parts.append(f'<h2>{_e(division.name)}</h2>\n<ul class="plain">\n')
            standings = division.standings.filename
            parts.append(
                f'<li><a href="{_e(standings)}">Standings — {_e(division.name)}</a></li>\n'
            )
            if division.pairings:
                parts.append('<li>Pairings:\n<ul class="plain">\n')
                for pairing in division.pairings:
                    parts.append(
                        f'<li><a href="{_e(pairing.filename)}">Round '
                        f"{pairing.round.round_number} ({_e(pairing.round.status)})</a></li>\n"
                    )
                parts.append("</ul>\n</li>\n")
            else:
                parts.append("<li>Pairings: no rounds have been created.</li>\n")
            if division.scorecards:
                parts.append('<li>Scorecards:\n<ul class="plain">\n')
                for scorecard in division.scorecards:
                    card = scorecard.card
                    label = f"#{card.player_number} {card.player_name}"
                    parts.append(f'<li><a href="{_e(scorecard.filename)}">{_e(label)}</a></li>\n')
                parts.append("</ul>\n</li>\n")
            else:
                parts.append("<li>Scorecards: no players are in this division.</li>\n")
            parts.append("</ul>\n")
        body = "".join(parts)
    return _page(
        "Tournament reports",
        bundle.tournament_name,
        bundle.ruleset,
        bundle.state_version,
        body,
        include_nav=False,
    )


def render_index(bundle: ReportBundle) -> str:
    """Render the report navigation page."""

    return _render_index_layout(bundle, _build_layout(bundle))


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
    """Render all division pairing sheets in one page."""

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
    """Render all division standings in one page."""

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
    """Render printable scorecards for every player in one page."""

    if not bundle.scorecards:
        body = "<h2>Scorecards</h2>\n<p>There are no players.</p>\n"
    else:
        body = "".join(_render_scorecard(card) for card in bundle.scorecards)
    return _page("Scorecards", bundle.tournament_name, bundle.ruleset, bundle.state_version, body)


def _render_pages(
    bundle: ReportBundle,
) -> tuple[
    list[tuple[str, str]],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    layout = _build_layout(bundle)
    pages: list[tuple[str, str]] = [("index.html", _render_index_layout(bundle, layout))]
    pairings: list[str] = []
    standings: list[str] = []
    scorecards: list[str] = []
    for division in layout:
        for pairing in division.pairings:
            pages.append(
                (
                    pairing.filename,
                    _page(
                        f"Pairings — {division.name} — Round {pairing.round.round_number}",
                        bundle.tournament_name,
                        bundle.ruleset,
                        bundle.state_version,
                        _render_pairing_round(pairing.round),
                    ),
                )
            )
            pairings.append(pairing.filename)
        pages.append(
            (
                division.standings.filename,
                _page(
                    f"Standings — {division.name}",
                    bundle.tournament_name,
                    bundle.ruleset,
                    bundle.state_version,
                    _render_standings_division(division.standings.division),
                ),
            )
        )
        standings.append(division.standings.filename)
        for scorecard in division.scorecards:
            pages.append(
                (
                    scorecard.filename,
                    _page(
                        f"Scorecard — {scorecard.card.player_name}",
                        bundle.tournament_name,
                        bundle.ruleset,
                        bundle.state_version,
                        _render_scorecard(scorecard.card),
                    ),
                )
            )
            scorecards.append(scorecard.filename)
    return pages, tuple(pairings), tuple(standings), tuple(scorecards)


def write_report_bundle(bundle: ReportBundle, output_directory: Path) -> ReportPaths:
    """Write deterministic split report HTML files, overwriting matching files."""

    output_directory = Path(output_directory)
    if output_directory.exists() and not output_directory.is_dir():
        raise NotADirectoryError(f"Report output path is not a directory: {output_directory}")
    output_directory.mkdir(parents=True, exist_ok=True)
    page_texts, pairings, standings, scorecards = _render_pages(bundle)
    targets = [(output_directory / filename, content) for filename, content in page_texts]
    for target, _content in targets:
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f"Report target is a directory: {target}")
    overwritten = tuple(target for target, _content in targets if target.exists())
    staged: list[tuple[Path, Path]] = []
    try:
        for target, content in targets:
            handle_fd, temporary = tempfile.mkstemp(
                prefix=".dornkirk-report-",
                suffix=".tmp",
                dir=output_directory,
            )
            temporary_path = Path(temporary)
            try:
                with os.fdopen(handle_fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(content)
            except BaseException:
                temporary_path.unlink(missing_ok=True)
                raise
            staged.append((temporary_path, target))
        for temporary_path, target in staged:
            os.replace(temporary_path, target)
    except BaseException:
        for temporary_path, _target in staged:
            temporary_path.unlink(missing_ok=True)
        raise
    return ReportPaths(
        output_directory=output_directory,
        index=output_directory / "index.html",
        pairings=tuple(output_directory / filename for filename in pairings),
        standings=tuple(output_directory / filename for filename in standings),
        scorecards=tuple(output_directory / filename for filename in scorecards),
        overwritten=overwritten,
    )
