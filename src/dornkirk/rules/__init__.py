"""Pure, versioned tournament rules profiles and derived standings."""

from dornkirk.rules.errors import RulesError, UnsupportedRulesetError
from dornkirk.rules.models import DivisionStandings, StandingsRow
from dornkirk.rules.profiles import (
    WESPA_0_1,
    RulesProfile,
    Wespa01Profile,
    calculate_standings,
    get_profile,
    registered_rulesets,
)

__all__ = [
    "WESPA_0_1",
    "DivisionStandings",
    "RulesError",
    "RulesProfile",
    "StandingsRow",
    "UnsupportedRulesetError",
    "Wespa01Profile",
    "calculate_standings",
    "get_profile",
    "registered_rulesets",
]
