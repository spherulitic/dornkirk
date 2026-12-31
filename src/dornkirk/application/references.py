"""Side-effect-free resolution of human-facing division and player references.

Resolution is exact and deterministic: names are compared after trimming surrounding
whitespace and casefolding (matching the domain's case-insensitive division-name
uniqueness), while display numbers are division-local exact integers. When a player
selector supplies both a name and a display number, both must match. Division scope
limits matches to one division. Ambiguous references raise with structured candidate
context ordered by tournament division order, display number, and player identifier.
"""

from dornkirk.application.errors import (
    AmbiguousReferenceError,
    DivisionCandidate,
    InvalidOperationInputError,
    PlayerCandidate,
    ReferenceCandidate,
    ReferenceKind,
    ReferenceNotFoundError,
)
from dornkirk.domain import Division, DivisionId, Player, Tournament


def _trimmed(value: str) -> str:
    return value.strip()


def _normalized_name(value: str) -> str:
    return _trimmed(value).casefold()


def _division_candidate(division: Division) -> DivisionCandidate:
    return DivisionCandidate(division_id=division.id, name=division.name)


def _player_candidate(division: Division, player: Player) -> PlayerCandidate:
    return PlayerCandidate(
        player_id=player.id,
        name=player.details.name,
        display_number=player.display_number,
        division_id=division.id,
        division_name=division.name,
    )


def resolve_division(tournament: Tournament, name: str) -> Division:
    """Resolve a division by case-insensitive exact name.

    Domain invariants make division names unique case-insensitively, so a valid
    snapshot has at most one match; the ambiguity path remains defensive for
    snapshots supplied from outside normal domain construction.
    """
    if not isinstance(name, str):
        raise InvalidOperationInputError("resolve_division", "name must be a string", field="name")
    normalized = _normalized_name(name)
    matches = (
        tuple(
            division
            for division in tournament.divisions
            if _normalized_name(division.name) == normalized
        )
        if normalized
        else ()
    )
    if not matches:
        raise ReferenceNotFoundError(ReferenceKind.DIVISION, name)
    if len(matches) > 1:
        ordered = sorted(matches, key=lambda division: (division.name.casefold(), str(division.id)))
        candidates: tuple[ReferenceCandidate, ...] = tuple(
            _division_candidate(division) for division in ordered
        )
        raise AmbiguousReferenceError(ReferenceKind.DIVISION, name, candidates)
    return matches[0]


def _resolve_scope(
    tournament: Tournament,
    *,
    division_id: DivisionId | None,
    division_name: str | None,
) -> Division | None:
    scope: Division | None = None
    if division_name is not None:
        scope = resolve_division(tournament, division_name)
    if division_id is not None:
        by_id = next(
            (division for division in tournament.divisions if division.id == division_id),
            None,
        )
        if by_id is None:
            raise ReferenceNotFoundError(ReferenceKind.DIVISION, str(division_id))
        if scope is not None and scope.id != by_id.id:
            raise InvalidOperationInputError(
                "resolve_player",
                "division_id and division_name refer to different divisions",
                field="division_name",
            )
        scope = by_id
    return scope


def _player_query(
    *,
    name: str | None,
    display_number: int | None,
    scope: Division | None,
) -> str:
    parts: list[str] = []
    if name is not None:
        parts.append(f"name={name!r}")
    if display_number is not None:
        parts.append(f"display_number={display_number}")
    if scope is not None:
        parts.append(f"division={scope.name!r} ({scope.id})")
    return ", ".join(parts)


def resolve_player(
    tournament: Tournament,
    *,
    name: str | None = None,
    display_number: int | None = None,
    division_id: DivisionId | None = None,
    division_name: str | None = None,
) -> Player:
    """Resolve one player by exact name and/or division-local display number.

    At least one of ``name`` or ``display_number`` is required. Optional
    ``division_id``/``division_name`` scope restricts matches to one division; if both
    are supplied they must identify the same division. Name matching is trimmed and
    case-insensitive. Supplying both selectors requires both to match.
    """
    if name is None and display_number is None:
        raise InvalidOperationInputError(
            "resolve_player", "provide at least one of name or display_number"
        )
    if name is not None and not isinstance(name, str):
        raise InvalidOperationInputError("resolve_player", "name must be a string", field="name")
    if display_number is not None and (
        isinstance(display_number, bool) or not isinstance(display_number, int)
    ):
        raise InvalidOperationInputError(
            "resolve_player",
            "display_number must be an integer",
            field="display_number",
        )

    scope = _resolve_scope(
        tournament,
        division_id=division_id,
        division_name=division_name,
    )
    normalized = None if name is None else _normalized_name(name)

    ordered_matches: list[tuple[int, Division, Player]] = []
    for division_index, division in enumerate(tournament.divisions):
        if scope is not None and division.id != scope.id:
            continue
        for player in division.players:
            if normalized is not None and _normalized_name(player.details.name) != normalized:
                continue
            if display_number is not None and player.display_number != display_number:
                continue
            ordered_matches.append((division_index, division, player))

    ordered_matches.sort(key=lambda item: (item[0], item[2].display_number, str(item[2].id)))
    query = _player_query(name=name, display_number=display_number, scope=scope)
    if not ordered_matches:
        raise ReferenceNotFoundError(ReferenceKind.PLAYER, query)
    if len(ordered_matches) > 1:
        candidates: tuple[ReferenceCandidate, ...] = tuple(
            _player_candidate(division, player) for _, division, player in ordered_matches
        )
        raise AmbiguousReferenceError(ReferenceKind.PLAYER, query, candidates)
    return ordered_matches[0][2]


def division_candidates(tournament: Tournament) -> tuple[DivisionCandidate, ...]:
    """Return structured candidates for every division in display order."""
    return tuple(_division_candidate(division) for division in tournament.divisions)


def player_candidates(
    tournament: Tournament,
    *,
    division_id: DivisionId | None = None,
) -> tuple[PlayerCandidate, ...]:
    """Return structured player candidates in deterministic tournament order."""
    candidates: list[PlayerCandidate] = []
    for division in tournament.divisions:
        if division_id is not None and division.id != division_id:
            continue
        candidates.extend(_player_candidate(division, player) for player in division.players)
    return tuple(candidates)


__all__ = [
    "division_candidates",
    "player_candidates",
    "resolve_division",
    "resolve_player",
]
