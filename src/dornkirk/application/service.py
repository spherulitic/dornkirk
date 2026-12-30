"""Application operations and queries for one opened tournament."""

from collections.abc import Sequence

from dornkirk.application.audit import AuditDetails, AuditEntry, AuditValue, RequestContext
from dornkirk.application.protocols import Clock, IdGenerator, SystemClock, Uuid4IdGenerator
from dornkirk.application.repository import TournamentRepository
from dornkirk.domain import (
    Division,
    DivisionId,
    DivisionNotFoundError,
    PlayerDetails,
    PlayerId,
    PlayerNotFoundError,
    RulesetRef,
    Tournament,
)


class TournamentService:
    """Coordinate tournament changes, audit records, and storage transactions."""

    def __init__(
        self,
        repository: TournamentRepository,
        *,
        clock: Clock | None = None,
        id_generator: IdGenerator | None = None,
    ) -> None:
        self._repository = repository
        self._clock: Clock = SystemClock() if clock is None else clock
        self._id_generator: IdGenerator = (
            Uuid4IdGenerator() if id_generator is None else id_generator
        )

    def create_tournament(
        self,
        *,
        name: str,
        ruleset: RulesetRef,
        planned_rounds: int,
        context: RequestContext,
    ) -> Tournament:
        """Create a tournament at version 1 and record its creation."""
        tournament = Tournament.create(
            id=self._id_generator.new_tournament_id(),
            name=name,
            ruleset=ruleset,
            planned_rounds=planned_rounds,
        )
        details: AuditDetails = (
            ("name", tournament.name),
            ("ruleset_identifier", tournament.ruleset.identifier),
            ("ruleset_version", tournament.ruleset.version),
            ("planned_rounds", tournament.planned_rounds),
        )
        audit_entry = self._audit_entry(tournament, "tournament.create", context, details)
        self._repository.create(tournament, audit_entry)
        return tournament

    def reconfigure_tournament(
        self,
        *,
        context: RequestContext,
        name: str | None = None,
        ruleset: RulesetRef | None = None,
        planned_rounds: int | None = None,
    ) -> Tournament:
        """Change editable tournament configuration during setup."""
        current = self._repository.get()
        updated = current.reconfigure(
            name=name,
            ruleset=ruleset,
            planned_rounds=planned_rounds,
        )
        changed: list[tuple[str, AuditValue]] = []
        if name is not None:
            changed.append(("name", updated.name))
        if ruleset is not None:
            changed.append(("ruleset_identifier", updated.ruleset.identifier))
            changed.append(("ruleset_version", updated.ruleset.version))
        if planned_rounds is not None:
            changed.append(("planned_rounds", updated.planned_rounds))
        details: AuditDetails = tuple(changed)
        return self._commit(current, updated, "tournament.reconfigure", context, details)

    def add_division(self, name: str, *, context: RequestContext) -> Tournament:
        """Add a division during setup."""
        current = self._repository.get()
        division_id = self._id_generator.new_division_id()
        updated = current.add_division(division_id, name)
        division = self._find_division(updated, division_id)
        details: AuditDetails = (
            ("division_id", str(division.id)),
            ("name", division.name),
        )
        return self._commit(current, updated, "division.add", context, details)

    def rename_division(
        self,
        division_id: DivisionId,
        name: str,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Rename a division during setup."""
        current = self._repository.get()
        updated = current.rename_division(division_id, name)
        division = self._find_division(updated, division_id)
        details: AuditDetails = (
            ("division_id", str(division_id)),
            ("name", division.name),
        )
        return self._commit(current, updated, "division.rename", context, details)

    def remove_division(
        self,
        division_id: DivisionId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove an empty division during setup."""
        current = self._repository.get()
        updated = current.remove_division(division_id)
        details: AuditDetails = (("division_id", str(division_id)),)
        return self._commit(current, updated, "division.remove", context, details)

    def reorder_divisions(
        self,
        division_ids: Sequence[DivisionId],
        *,
        context: RequestContext,
    ) -> Tournament:
        """Set division display order."""
        current = self._repository.get()
        requested = tuple(division_ids)
        updated = current.reorder_divisions(requested)
        details: AuditDetails = (
            ("division_ids", tuple(str(division_id) for division_id in requested)),
        )
        return self._commit(current, updated, "division.reorder", context, details)

    def add_player(
        self,
        division_id: DivisionId,
        details: PlayerDetails,
        *,
        context: RequestContext,
        display_number: int | None = None,
    ) -> Tournament:
        """Add a player, assigning the lowest free number when omitted."""
        current = self._repository.get()
        division = self._find_division(current, division_id)
        number = self._next_available_number(division) if display_number is None else display_number
        player_id = self._id_generator.new_player_id()
        updated = current.add_player(division_id, player_id, number, details)
        audit_details: AuditDetails = (
            ("division_id", str(division_id)),
            ("player_id", str(player_id)),
            ("display_number", number),
            ("name", details.name),
            ("wespa_id", details.wespa_id),
            ("rating", details.rating),
            ("country", details.country),
        )
        return self._commit(current, updated, "player.add", context, audit_details)

    def update_player(
        self,
        player_id: PlayerId,
        details: PlayerDetails,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Replace a player's editable details during setup."""
        current = self._repository.get()
        updated = current.update_player(player_id, details)
        audit_details: AuditDetails = (
            ("player_id", str(player_id)),
            ("name", details.name),
            ("wespa_id", details.wespa_id),
            ("rating", details.rating),
            ("country", details.country),
        )
        return self._commit(current, updated, "player.update", context, audit_details)

    def move_player(
        self,
        player_id: PlayerId,
        target_division_id: DivisionId,
        *,
        context: RequestContext,
        display_number: int | None = None,
    ) -> Tournament:
        """Move a player between divisions, optionally auto-assigning a number."""
        current = self._repository.get()
        if display_number is None:
            self._find_player_division(current, player_id)
            target = self._find_division(current, target_division_id)
            number = self._next_available_number(target, exclude_player_id=player_id)
        else:
            number = display_number

        updated = current.move_player(player_id, target_division_id, number)
        source = self._find_player_division(current, player_id)
        audit_details: AuditDetails = (
            ("player_id", str(player_id)),
            ("from_division_id", str(source.id)),
            ("to_division_id", str(target_division_id)),
            ("display_number", number),
        )
        return self._commit(current, updated, "player.move", context, audit_details)

    def renumber_player(
        self,
        player_id: PlayerId,
        display_number: int,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Change a player's display number within their current division."""
        current = self._repository.get()
        updated = current.renumber_player(player_id, display_number)
        division = self._find_player_division(updated, player_id)
        details: AuditDetails = (
            ("player_id", str(player_id)),
            ("division_id", str(division.id)),
            ("display_number", display_number),
        )
        return self._commit(current, updated, "player.renumber", context, details)

    def remove_player(
        self,
        player_id: PlayerId,
        *,
        context: RequestContext,
    ) -> Tournament:
        """Remove a player during setup without renumbering others."""
        current = self._repository.get()
        updated = current.remove_player(player_id)
        division = self._find_player_division(current, player_id)
        details: AuditDetails = (
            ("player_id", str(player_id)),
            ("division_id", str(division.id)),
        )
        return self._commit(current, updated, "player.remove", context, details)

    def start_tournament(self, *, context: RequestContext) -> Tournament:
        """Start a ready tournament."""
        current = self._repository.get()
        updated = current.start()
        details: AuditDetails = (("status", updated.status.value),)
        return self._commit(current, updated, "tournament.start", context, details)

    def complete_tournament(self, *, context: RequestContext) -> Tournament:
        """Complete a tournament that is in progress."""
        current = self._repository.get()
        updated = current.complete()
        details: AuditDetails = (("status", updated.status.value),)
        return self._commit(current, updated, "tournament.complete", context, details)

    def get_tournament(self) -> Tournament:
        """Return the current immutable tournament snapshot."""
        return self._repository.get()

    def audit_history(self) -> tuple[AuditEntry, ...]:
        """Return audit entries in ascending version order."""
        return self._repository.audit_history()

    def _commit(
        self,
        current: Tournament,
        updated: Tournament,
        operation: str,
        context: RequestContext,
        details: AuditDetails,
    ) -> Tournament:
        audit_entry = self._audit_entry(updated, operation, context, details)
        self._repository.save(
            updated,
            expected_version=current.state_version,
            audit_entry=audit_entry,
        )
        return updated

    def _audit_entry(
        self,
        tournament: Tournament,
        operation: str,
        context: RequestContext,
        details: AuditDetails,
    ) -> AuditEntry:
        return AuditEntry(
            version=tournament.state_version,
            timestamp=self._clock.now(),
            operation=operation,
            actor=context.actor,
            source=context.source,
            details=details,
        )

    @staticmethod
    def _find_division(tournament: Tournament, division_id: DivisionId) -> Division:
        for division in tournament.divisions:
            if division.id == division_id:
                return division
        raise DivisionNotFoundError(division_id)

    @staticmethod
    def _find_player_division(tournament: Tournament, player_id: PlayerId) -> Division:
        for division in tournament.divisions:
            for player in division.players:
                if player.id == player_id:
                    return division
        raise PlayerNotFoundError(player_id)

    @staticmethod
    def _next_available_number(
        division: Division,
        *,
        exclude_player_id: PlayerId | None = None,
    ) -> int:
        used = {
            player.display_number for player in division.players if player.id != exclude_player_id
        }
        number = 1
        while number in used:
            number += 1
        return number
