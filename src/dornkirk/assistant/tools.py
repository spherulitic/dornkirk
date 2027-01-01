"""Registry-derived assistant tool catalog and deterministic reference tools.

Every registered E6 query becomes one read-only ``query_<operation>`` tool and
most registered mutations become one ``propose_<operation>`` tool that creates a
pending proposal only. The roster mutations ``add_player`` and
``apply_wespa_player_record`` are hidden and replaced by immediate WESPA-first setup
workflows; ``start_tournament`` is hidden and replaced by an immediate non-destructive
start workflow. There is deliberately no general confirm/execute, raw SQL, filesystem,
shell, or arbitrary network tool. Tool names,
ordering, descriptions, and input schemas are deterministic functions of the
registry and shared schemas.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from dornkirk.application.registry import (
    OPERATION_REGISTRY,
    AddDraftBoardInput,
    AddDraftStandaloneOutcomeInput,
    AssignPlayerBoardInput,
    ClearPlayerBoardInput,
    CreateRoundInput,
    OperationEntry,
    OperationKind,
    OperationRegistry,
    PairRoundInput,
    RecordGameResultInput,
    RecordNoShowInput,
    RemoveDraftBoardInput,
    RemoveDraftStandaloneOutcomeInput,
    SetDraftBoardFirstPlayerInput,
    SetDraftBoardNumberInput,
    SetDraftBoardPlayersInput,
    SetDraftRoundInput,
    StartTournamentInput,
)
from dornkirk.application.schemas import input_schema, schema_for_type
from dornkirk.assistant.errors import UnknownToolError
from dornkirk.assistant.protocol import ToolDefinition, ToolKind
from dornkirk.domain.ids import DivisionId, PlayerId

RESOLVE_DIVISION_TOOL = "resolve_division"
RESOLVE_PLAYER_TOOL = "resolve_player"
LIST_DIVISION_CANDIDATES_TOOL = "list_division_candidates"
LIST_PLAYER_CANDIDATES_TOOL = "list_player_candidates"
FOCUS_HUD_TOOL = "focus_hud"
ADD_PLAYER_WITH_WESPA_TOOL = "add_player_with_wespa"
VERIFY_PLAYER_WITH_WESPA_TOOL = "verify_player_with_wespa"
START_TOURNAMENT_TOOL = "start_tournament"
CREATE_ROUND_TOOL = "create_round"
PAIR_ROUND_TOOL = "pair_round"
RECORD_GAME_RESULT_TOOL = "record_game_result"
RECORD_NO_SHOW_TOOL = "record_no_show"
SET_DRAFT_ROUND_TOOL = "set_draft_round"
ADD_DRAFT_BOARD_TOOL = "add_draft_board"
REMOVE_DRAFT_BOARD_TOOL = "remove_draft_board"
SET_DRAFT_BOARD_PLAYERS_TOOL = "set_draft_board_players"
SET_DRAFT_BOARD_NUMBER_TOOL = "set_draft_board_number"
SET_DRAFT_BOARD_FIRST_PLAYER_TOOL = "set_draft_board_first_player"
ADD_DRAFT_STANDALONE_OUTCOME_TOOL = "add_draft_standalone_outcome"
REMOVE_DRAFT_STANDALONE_OUTCOME_TOOL = "remove_draft_standalone_outcome"
ASSIGN_PLAYER_BOARD_TOOL = "assign_player_board"
CLEAR_PLAYER_BOARD_TOOL = "clear_player_board"
WRITE_HTML_ARTIFACTS_TOOL = "write_html_artifacts"
HIDDEN_PROPOSAL_OPERATIONS = frozenset(
    {
        "add_player",
        "apply_wespa_player_record",
        "start_tournament",
        "create_round",
        "pair_round",
        "record_game_result",
        "record_no_show",
        "set_draft_round",
        "add_draft_board",
        "remove_draft_board",
        "set_draft_board_players",
        "set_draft_board_number",
        "set_draft_board_first_player",
        "add_draft_standalone_outcome",
        "remove_draft_standalone_outcome",
        "assign_player_board",
        "clear_player_board",
    }
)


@dataclass(frozen=True, slots=True)
class ResolveDivisionToolInput:
    """Arguments for the deterministic division reference tool."""

    name: str


@dataclass(frozen=True, slots=True)
class ResolvePlayerToolInput:
    """Arguments for the deterministic player reference tool."""

    name: str | None = None
    display_number: int | None = None
    division_id: DivisionId | None = None
    division_name: str | None = None


@dataclass(frozen=True, slots=True)
class ListDivisionCandidatesInput:
    """Arguments for the division candidate-listing tool (none)."""


@dataclass(frozen=True, slots=True)
class ListPlayerCandidatesInput:
    """Arguments for the player candidate-listing tool."""

    division_id: DivisionId | None = None


@dataclass(frozen=True, slots=True)
class AddPlayerWithWespaInput:
    """Arguments for the WESPA-first setup player registration workflow."""

    division_id: DivisionId
    name: str
    wespa_id: str | None = None
    rating: int | None = None
    country: str | None = None
    display_number: int | None = None


@dataclass(frozen=True, slots=True)
class VerifyPlayerWithWespaInput:
    """Arguments for verifying an existing setup-stage player against WESPA."""

    player_id: PlayerId
    wespa_id: str | None = None


@dataclass(frozen=True, slots=True)
class WriteHtmlArtifactsInput:
    """Arguments for writing deterministic HTML report artifacts (none)."""


@dataclass(frozen=True, slots=True)
class FocusHudToolInput:
    """Arguments for a non-mutating request to show tournament data in the HUD."""

    view: str
    division_id: DivisionId | None = None
    round_number: int | None = None
    board_number: int | None = None


def query_tool_name(operation: str) -> str:
    """Return the stable read-only query tool name for an operation."""
    return f"query_{operation}"


def proposal_tool_name(operation: str) -> str:
    """Return the stable pending-proposal tool name for a mutation."""
    return f"propose_{operation}"


def _precondition_text(entry: OperationEntry) -> str:
    names = ", ".join(precondition.name for precondition in entry.preconditions)
    return f" Preconditions: {names}." if names else ""


def _query_tool(entry: OperationEntry) -> ToolDefinition:
    description = (
        f"Read-only query for operation '{entry.name}': {entry.description}"
        f"{_precondition_text(entry)}"
    )
    return ToolDefinition(
        name=query_tool_name(entry.name),
        description=description,
        input_schema=input_schema(entry),
        kind=ToolKind.QUERY,
        operation=entry.name,
    )


def _proposal_tool(entry: OperationEntry) -> ToolDefinition:
    description = (
        f"Create a pending proposal for operation '{entry.name}'. "
        f"This tool never confirms or executes the proposal: {entry.description}"
        f" Confirmation policy: {entry.confirmation_policy.value}."
        f"{_precondition_text(entry)}"
    )
    return ToolDefinition(
        name=proposal_tool_name(entry.name),
        description=description,
        input_schema=input_schema(entry),
        kind=ToolKind.PROPOSAL,
        operation=entry.name,
    )


def _reference_tools() -> tuple[ToolDefinition, ...]:
    resolve_player_schema = schema_for_type(ResolvePlayerToolInput)
    resolve_player_schema["anyOf"] = [
        {"required": ["name"]},
        {"required": ["display_number"]},
    ]
    return (
        ToolDefinition(
            name=RESOLVE_DIVISION_TOOL,
            description=(
                "Resolve one division by case-insensitive exact name using the engine's "
                "reference helper. Returns found, not_found, or ambiguous with candidates; "
                "never guesses between matches."
            ),
            input_schema=schema_for_type(ResolveDivisionToolInput),
            kind=ToolKind.REFERENCE,
        ),
        ToolDefinition(
            name=RESOLVE_PLAYER_TOOL,
            description=(
                "Resolve one player by exact engine-owned name matching and/or division-local "
                "display number, optionally scoped by division_id or division_name. Returns "
                "found, not_found, or ambiguous with structured candidates."
            ),
            input_schema=resolve_player_schema,
            kind=ToolKind.REFERENCE,
        ),
        ToolDefinition(
            name=LIST_DIVISION_CANDIDATES_TOOL,
            description=(
                "List all divisions in deterministic display order with their stable IDs."
            ),
            input_schema=schema_for_type(ListDivisionCandidatesInput),
            kind=ToolKind.REFERENCE,
        ),
        ToolDefinition(
            name=LIST_PLAYER_CANDIDATES_TOOL,
            description=(
                "List player candidates in deterministic tournament order, optionally "
                "restricted to one division_id."
            ),
            input_schema=schema_for_type(ListPlayerCandidatesInput),
            kind=ToolKind.REFERENCE,
        ),
        ToolDefinition(
            name=FOCUS_HUD_TOOL,
            description=(
                "Non-mutating display request for the TUI HUD. Use when the operator asks "
                "to show a view such as pairings for a specific round, results, roster, or "
                "standings. Resolve what to show with engine query tools first. view must "
                "be one of roster, pairings, results, standings; optional division_id, "
                "round_number, and board_number select the item. This changes no tournament "
                "state or audit history."
            ),
            input_schema=schema_for_type(FocusHudToolInput),
            kind=ToolKind.REFERENCE,
        ),
    )


def _workflow_tools() -> tuple[ToolDefinition, ...]:
    return (
        ToolDefinition(
            name=ADD_PLAYER_WITH_WESPA_TOOL,
            description=(
                "Add one player during tournament setup. Resolve division_id first with "
                "resolve_division. Looks up the player in the WESPA directory by explicit "
                "wespa_id or by name: a unique exact or unique partial-name match imports "
                "canonical verified details. If 2-5 candidates match, returns them as choices "
                "and adds the player unverified without guessing; present the choices to the "
                "user, ask which player is correct, then call verify_player_with_wespa with "
                "that player_id and chosen wespa_id. More than 5 matches, no match, or a "
                "WESPA outage also adds the player unverified so verification is required "
                "before the tournament can start. This setup addition executes immediately "
                "instead of creating a pending proposal."
            ),
            input_schema=schema_for_type(AddPlayerWithWespaInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=VERIFY_PLAYER_WITH_WESPA_TOOL,
            description=(
                "Verify an existing unverified player during tournament setup. Resolve "
                "player_id first with resolve_player. Uses explicit wespa_id or searches the "
                "player's current name; a unique exact or unique partial-name match imports "
                "canonical details. If 2-5 candidates match, returns choices and changes "
                "nothing: present them to the user, ask which player is correct, then call "
                "this tool again with the chosen wespa_id. More than 5 matches, no match, or "
                "a lookup error also changes nothing while returning the reason. This setup "
                "verification executes immediately."
            ),
            input_schema=schema_for_type(VerifyPlayerWithWespaInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=START_TOURNAMENT_TOOL,
            description=(
                "Start a ready setup-stage tournament. This is a non-destructive lifecycle "
                "step and executes immediately without Pending Review when all players are "
                "WESPA-verified or confirmed new. On success the tournament is in progress "
                "and rounds can be created and paired."
            ),
            input_schema=schema_for_type(StartTournamentInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=CREATE_ROUND_TOOL,
            description=(
                "Create the next draft round in a division during an in-progress tournament. "
                "Resolve division_id first with resolve_division. This executes immediately "
                "without approval."
            ),
            input_schema=schema_for_type(CreateRoundInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=PAIR_ROUND_TOOL,
            description=(
                "Create and persist a draft pairing for one round immediately without "
                "approval. Resolve division_id first with resolve_division. Any missing "
                "draft rounds up to the requested round are created automatically before "
                "pairing. Pair only the rounds the operator requested and leave other "
                "planned rounds unpaired. Use the typed strategy/options/seed/as_of_round "
                "arguments from the registry pair_round schema."
            ),
            input_schema=schema_for_type(PairRoundInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=RECORD_GAME_RESULT_TOOL,
            description=(
                "Record a new actual game result on an unresolved board immediately without "
                "approval. This is only for first-time result entry; changing an existing "
                "result requires propose_correct_game_result and operator approval."
            ),
            input_schema=schema_for_type(RecordGameResultInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=RECORD_NO_SHOW_TOOL,
            description=(
                "Record a new no-show bye/forfeit pair on an unresolved board immediately "
                "without approval. This is only for first-time result entry; changing an "
                "existing result requires an approval-gated correction operation."
            ),
            input_schema=schema_for_type(RecordNoShowInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=SET_DRAFT_ROUND_TOOL,
            description=(
                "Replace the complete pairing plan of a draft round immediately without "
                "approval. Use for manual draft rewrites after resolving division, round, "
                "and player IDs with engine query/reference tools."
            ),
            input_schema=schema_for_type(SetDraftRoundInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=ADD_DRAFT_BOARD_TOOL,
            description=(
                "Add one board to a draft round immediately without approval. Board numbers "
                "and players are validated by the engine; invalid edits change nothing."
            ),
            input_schema=schema_for_type(AddDraftBoardInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=REMOVE_DRAFT_BOARD_TOOL,
            description=(
                "Remove one board from a draft round immediately without approval. The "
                "engine validates the round state and board identity."
            ),
            input_schema=schema_for_type(RemoveDraftBoardInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=SET_DRAFT_BOARD_PLAYERS_TOOL,
            description=(
                "Replace the two players on a draft board immediately without approval. "
                "The engine validates active players, duplicate entries, and fixed-board "
                "assignments."
            ),
            input_schema=schema_for_type(SetDraftBoardPlayersInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=SET_DRAFT_BOARD_NUMBER_TOOL,
            description=(
                "Change a draft board's number immediately without approval. Use this for "
                "routine board-number moves; fixed-board assignments are respected by the "
                "engine, including a second player's choice between two assigned boards."
            ),
            input_schema=schema_for_type(SetDraftBoardNumberInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=SET_DRAFT_BOARD_FIRST_PLAYER_TOOL,
            description=(
                "Set or clear the optional first player on a draft board immediately without "
                "approval."
            ),
            input_schema=schema_for_type(SetDraftBoardFirstPlayerInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=ADD_DRAFT_STANDALONE_OUTCOME_TOOL,
            description=(
                "Add a standalone bye or forfeit to a draft round immediately without "
                "approval. Omitting spread uses the tournament defaults."
            ),
            input_schema=schema_for_type(AddDraftStandaloneOutcomeInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=REMOVE_DRAFT_STANDALONE_OUTCOME_TOOL,
            description=(
                "Remove a player's standalone bye or forfeit from a draft round immediately "
                "without approval."
            ),
            input_schema=schema_for_type(RemoveDraftStandaloneOutcomeInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=ASSIGN_PLAYER_BOARD_TOOL,
            description=(
                "Assign a player an unchanging board number for the entire tournament "
                "immediately without approval. Resolve player_id first with resolve_player. "
                "Fixed board numbers are unique among active players in a division. Future "
                "pairings and reflowed draft rounds put the player on that board; when two "
                "assigned players meet, the second player may choose either assigned board."
            ),
            input_schema=schema_for_type(AssignPlayerBoardInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=CLEAR_PLAYER_BOARD_TOOL,
            description=(
                "Clear a player's fixed board assignment immediately without approval. "
                "Future draft reflow no longer reserves that board; started/completed rounds "
                "are unchanged."
            ),
            input_schema=schema_for_type(ClearPlayerBoardInput),
            kind=ToolKind.WORKFLOW,
        ),
        ToolDefinition(
            name=WRITE_HTML_ARTIFACTS_TOOL,
            description=(
                "Write the current tournament snapshot as deterministic self-contained HTML "
                "report artifacts immediately into the operator-authorized artifact directory, "
                "overwriting matching generated files without approval: index.html, "
                "pairings-<division>-<round>.html, standings-<division>.html, and "
                "scorecard-<division>-<player>.html. index.html is rebuilt with links to all "
                "current pages. No tournament state or audit history changes. This tool takes "
                "no arguments and fails clearly when artifact output is not configured; never "
                "invent paths or HTML content."
            ),
            input_schema=schema_for_type(WriteHtmlArtifactsInput),
            kind=ToolKind.WORKFLOW,
        ),
    )


def generate_tools(registry: OperationRegistry = OPERATION_REGISTRY) -> tuple[ToolDefinition, ...]:
    """Generate the complete deterministic tool tuple from a registry."""
    generated: list[ToolDefinition] = []
    for entry in registry.entries:
        if entry.kind is OperationKind.QUERY:
            generated.append(_query_tool(entry))
        elif entry.name not in HIDDEN_PROPOSAL_OPERATIONS:
            generated.append(_proposal_tool(entry))
    generated.extend(_reference_tools())
    generated.extend(_workflow_tools())
    return tuple(sorted(generated, key=lambda tool: tool.name))


@dataclass(frozen=True, slots=True)
class ToolCatalog:
    """Deterministic immutable collection of assistant tool definitions."""

    tools: tuple[ToolDefinition, ...]

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.tools, key=lambda tool: tool.name))
        names = [tool.name for tool in ordered]
        if len(set(names)) != len(names):
            duplicates = sorted({name for name in names if names.count(name) > 1})
            raise ValueError(f"duplicate tool name(s): {', '.join(duplicates)}")
        object.__setattr__(self, "tools", ordered)

    @classmethod
    def from_registry(cls, registry: OperationRegistry = OPERATION_REGISTRY) -> "ToolCatalog":
        """Build a catalog from all entries in ``registry`` plus reference tools."""
        return cls(generate_tools(registry))

    def get(self, name: str) -> ToolDefinition:
        """Return one tool definition or raise :class:`UnknownToolError`."""
        for tool in self.tools:
            if tool.name == name:
                return tool
        raise UnknownToolError(name)

    def names(self) -> tuple[str, ...]:
        """Return all tool names in deterministic sorted order."""
        return tuple(tool.name for tool in self.tools)

    def list_tools(self, kind: ToolKind | None = None) -> tuple[ToolDefinition, ...]:
        """Return tools in deterministic order, optionally filtered by kind."""
        if kind is None:
            return self.tools
        return tuple(tool for tool in self.tools if tool.kind is kind)

    @property
    def query_tools(self) -> tuple[ToolDefinition, ...]:
        """Read-only registry query tools in deterministic order."""
        return self.list_tools(ToolKind.QUERY)

    @property
    def proposal_tools(self) -> tuple[ToolDefinition, ...]:
        """Pending-proposal registry tools in deterministic order."""
        return self.list_tools(ToolKind.PROPOSAL)

    @property
    def reference_tools(self) -> tuple[ToolDefinition, ...]:
        """Deterministic reference-resolution tools in deterministic order."""
        return self.list_tools(ToolKind.REFERENCE)

    @property
    def workflow_tools(self) -> tuple[ToolDefinition, ...]:
        """Immediate WESPA-first setup workflows in deterministic order."""
        return self.list_tools(ToolKind.WORKFLOW)

    def __iter__(self) -> Iterator[ToolDefinition]:
        return iter(self.tools)

    def __len__(self) -> int:
        return len(self.tools)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and any(tool.name == name for tool in self.tools)


def default_tool_catalog(registry: OperationRegistry = OPERATION_REGISTRY) -> ToolCatalog:
    """Return the catalog derived from ``registry`` and the E6 reference tools."""
    return ToolCatalog.from_registry(registry)


__all__ = [
    "LIST_DIVISION_CANDIDATES_TOOL",
    "LIST_PLAYER_CANDIDATES_TOOL",
    "RESOLVE_DIVISION_TOOL",
    "RESOLVE_PLAYER_TOOL",
    "ListDivisionCandidatesInput",
    "ListPlayerCandidatesInput",
    "ResolveDivisionToolInput",
    "ResolvePlayerToolInput",
    "ToolCatalog",
    "WriteHtmlArtifactsInput",
    "default_tool_catalog",
    "generate_tools",
    "proposal_tool_name",
    "query_tool_name",
]
