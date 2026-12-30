"""Errors raised by rules profiles and scoring."""

from dornkirk.domain.tournament import RulesetRef


class RulesError(Exception):
    """Base class for errors raised while applying tournament rules."""


class UnsupportedRulesetError(RulesError):
    """No scoring or standings profile is registered for a ruleset reference."""

    def __init__(self, ruleset: RulesetRef) -> None:
        self.ruleset = ruleset
        super().__init__(
            f"No rules profile is registered for {ruleset.identifier} {ruleset.version}."
        )
