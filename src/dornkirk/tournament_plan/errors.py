"""Actionable errors raised for invalid tournament plans."""

from __future__ import annotations


class PlanError(Exception):
    """Base class for all tournament-plan errors."""


class PlanValidationError(PlanError):
    """A semantic or structural plan validation failure with field context.

    ``path`` identifies the offending field or table in the authored plan
    (for example ``schedule[1].rounds``) and ``message`` explains how to fix it.
    """

    path: str
    message: str

    def __init__(self, path: str, message: str) -> None:
        self.path = path
        self.message = message
        super().__init__(f"{path}: {message}")


class PlanParseError(PlanValidationError):
    """A syntax error in TOML or JSON plan text."""
