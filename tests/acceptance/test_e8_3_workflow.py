"""E8 acceptance: complete keyboard-first TUI workflow over public contracts."""

from __future__ import annotations

import ast
import asyncio
import json
import shutil
import tomllib
from pathlib import Path

from textual.pilot import Pilot
from textual.widgets import DataTable, Input, Static

from dornkirk.application import (
    Actor,
    AuditEntry,
    ChangeSource,
    PrepareTournamentInput,
    ProposalClient,
    RequestContext,
    TournamentService,
)
from dornkirk.assistant import (
    AssistantTurn,
    CompletionRequest,
    FinishReason,
    ToolCall,
)
from dornkirk.domain import Board, Division, DivisionId, Player, Tournament
from dornkirk.simulation import run_simulation_to_artifacts
from dornkirk.simulation.scenario import load_scenario_toml
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    ROUND_ROBIN_STRATEGY,
    ExplicitDivisionConfig,
    ExplicitGroupingConfig,
    PlanPlayer,
    RoundRange,
    RoundRobinOptions,
    RoundSelector,
    ScheduleConfig,
    ScheduleEntry,
    TournamentPlan,
    load_plan_toml,
)
from dornkirk.tournament_plan import PlayerDetails as PlanPlayerDetails
from dornkirk.tournament_plan import RulesetRef as PlanRulesetRef
from dornkirk.tui import (
    ConversationTurn,
    PendingReviewKind,
    SessionError,
    TournamentSession,
)
from dornkirk.tui.app import (
    DornkirkRootScreen,
    DornkirkTuiApp,
    PendingReviewScreen,
    ScoreEntryScreen,
    ShellPane,
)
from dornkirk.tui.assistant import AssistantSessionGateway, build_default_assistant_gateway

REPO_ROOT = Path(__file__).resolve().parents[2]
HUMAN = RequestContext(Actor("acceptance-director", "Acceptance Director"), ChangeSource.HUMAN)
ASSISTANT = RequestContext(
    Actor("assistant", "Dornkirk Assistant"),
    ChangeSource.ASSISTANT,
)


class _ScriptedSequenceProvider:
    """Deterministic scripted provider with a switchable unavailable mode."""

    def __init__(self, turns: list[AssistantTurn]) -> None:
        self._turns = list(turns)
        self._index = 0
        self.requests: list[CompletionRequest] = []
        self.fail = False

    def complete(self, request: CompletionRequest) -> AssistantTurn:
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("provider unavailable during acceptance")
        if self._index >= len(self._turns):
            raise RuntimeError("scripted acceptance provider exhausted")
        turn = self._turns[self._index]
        self._index += 1
        return turn


def _plan() -> TournamentPlan:
    players = (
        PlanPlayer("a1", PlanPlayerDetails("Alice", wespa_id="W1", rating=1800)),
        PlanPlayer("a2", PlanPlayerDetails("Bob", wespa_id="W2", rating=1750)),
        PlanPlayer("a3", PlanPlayerDetails("Cara", wespa_id="W3", rating=1700)),
        PlanPlayer("a4", PlanPlayerDetails("Dan", wespa_id="W4", rating=1650)),
        PlanPlayer("a5", PlanPlayerDetails("Eve", wespa_id="W5", rating=1600)),
        PlanPlayer("a6", PlanPlayerDetails("Frank", wespa_id="W6", rating=1550)),
        PlanPlayer("b1", PlanPlayerDetails("Alice", wespa_id="W7", rating=1500)),
        PlanPlayer("b2", PlanPlayerDetails("Bob", wespa_id="W8", rating=1450)),
    )
    schedule_rounds = RoundSelector(ranges=(RoundRange(1, 2),))
    return TournamentPlan(
        name="Dornkirk E8 Acceptance Open",
        planned_rounds=2,
        ruleset=PlanRulesetRef("wespa", "0.1"),
        players=players,
        grouping=ExplicitGroupingConfig(
            divisions=(
                ExplicitDivisionConfig(
                    key="open",
                    name="Open",
                    players=("a1", "a2", "a3", "a4", "a5", "a6"),
                ),
                ExplicitDivisionConfig(
                    key="inter",
                    name="Intermediate",
                    players=("b1", "b2"),
                ),
            )
        ),
        schedule=ScheduleConfig(
            entries=(
                ScheduleEntry(
                    division_key="open",
                    rounds=schedule_rounds,
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
                ScheduleEntry(
                    division_key="inter",
                    rounds=schedule_rounds,
                    strategy=ROUND_ROBIN_STRATEGY,
                    options=RoundRobinOptions(),
                ),
            )
        ),
    )


def _division(tournament: Tournament, name: str = "Open") -> Division:
    for division in tournament.divisions:
        if division.name == name:
            return division
    raise AssertionError(f"missing division {name}")


def _player(division: Division, name: str) -> Player:
    for player in division.players:
        if player.details.name == name:
            return player
    raise AssertionError(f"missing player {name!r}")


def _prepare_tournament(path: Path) -> Tournament:
    with SqliteTournamentRepository.create_file(path) as repository:
        service = TournamentService(repository)
        client = ProposalClient(service)
        prepare = client.create_proposal(
            "prepare_tournament",
            PrepareTournamentInput(plan=_plan()),
            context=HUMAN,
        )
        client.execute(prepare.proposal_id)
        for division in service.get_tournament().divisions:
            for player in division.players:
                service.mark_player_new_unrated(player.id, context=HUMAN)
        service.start_tournament(context=HUMAN)
        tournament = service.get_tournament()
        division = _division(tournament)
        players = [
            _player(division, name) for name in ("Alice", "Bob", "Cara", "Dan", "Eve", "Frank")
        ]
        service.create_round(division.id, round_number=1, context=HUMAN)
        service.set_draft_round(
            division.id,
            1,
            (
                Board(1, (players[0].id, players[1].id), first_player_id=players[0].id),
                Board(2, (players[2].id, players[3].id), first_player_id=players[2].id),
                Board(3, (players[4].id, players[5].id), first_player_id=players[4].id),
            ),
            context=HUMAN,
        )
        service.start_round(division.id, 1, context=HUMAN)
        return service.get_tournament()


def _read_state(path: Path) -> tuple[Tournament, tuple[AuditEntry, ...]]:
    with SqliteTournamentRepository.open(path) as repository:
        service = TournamentService(repository)
        return service.get_tournament(), service.audit_history()


def _call(call_id: str, name: str, arguments: object = None) -> ToolCall:
    return ToolCall(
        call_id, name, json.dumps({} if arguments is None else arguments, sort_keys=True)
    )


def _tool_turn(*calls: ToolCall) -> AssistantTurn:
    return AssistantTurn(
        text=None,
        tool_calls=tuple(calls),
        finish_reason=FinishReason.TOOL_CALLS,
    )


def _final(text: str) -> AssistantTurn:
    return AssistantTurn(text=text, tool_calls=(), finish_reason=FinishReason.STOP)


def _record(
    call_id: str,
    operation: str,
    division_id: DivisionId,
    *,
    board_number: int,
    score_1: int,
    score_2: int,
) -> ToolCall:
    return _call(
        call_id,
        f"propose_{operation}",
        {
            "division_id": str(division_id),
            "round_number": 1,
            "board_number": board_number,
            "score_1": score_1,
            "score_2": score_2,
        },
    )


def _turns(division_id: DivisionId) -> list[AssistantTurn]:
    return [
        # Grounded standings query.
        _tool_turn(
            _call(
                "standings",
                "query_get_division_standings",
                {"division_id": str(division_id)},
            )
        ),
        _final("Official standings are shown in the structured engine artifact."),
        # Immediate new result entry (no approval) for board 1.
        _tool_turn(
            _call(
                "single-record",
                "record_game_result",
                {
                    "division_id": str(division_id),
                    "round_number": 1,
                    "board_number": 1,
                    "score_1": 450,
                    "score_2": 380,
                },
            )
        ),
        _final("Recorded board 1 as 450-380 immediately."),
        # Approval-gated correction proposal (later made stale).
        _tool_turn(
            _record(
                "stale-proposal",
                "correct_game_result",
                division_id,
                board_number=1,
                score_1=430,
                score_2=350,
            )
        ),
        _final("Prepared correction for board 1; approval required."),
        # Independent valid correction group on boards 2 and 3 prepared at current state.
        _tool_turn(
            _record(
                "group-b2",
                "correct_game_result",
                division_id,
                board_number=2,
                score_1=410,
                score_2=350,
            ),
            _record(
                "group-b3",
                "correct_game_result",
                division_id,
                board_number=3,
                score_1=420,
                score_2=300,
            ),
        ),
        _final("Prepared a sequential approval group for boards 2 and 3."),
        # Generate/pair next round immediately; starting the round remains approval-gated.
        _tool_turn(
            _call(
                "next-create",
                "create_round",
                {"division_id": str(division_id), "round_number": 2},
            ),
            _call(
                "next-pair",
                "pair_round",
                {
                    "division_id": str(division_id),
                    "round_number": 2,
                    "strategy": {"identifier": "seeded_random", "version": "1"},
                    "options": {"kind": "seeded_random"},
                    "seed": 11,
                },
            ),
            _call(
                "next-start",
                "propose_start_round",
                {"division_id": str(division_id), "round_number": 2},
            ),
        ),
        _final("Round 2 created and paired; starting the round is pending approval."),
    ]


async def _press(pilot: Pilot[None], *keys: str) -> None:
    await pilot.press(*keys)
    await pilot.pause()


def _root(app: DornkirkTuiApp) -> DornkirkRootScreen:
    for screen in reversed(app.screen_stack):
        if isinstance(screen, DornkirkRootScreen):
            return screen
    raise AssertionError("root screen missing")


def _shell(app: DornkirkTuiApp) -> ShellPane:
    return _root(app).query_one(ShellPane)


def _text(app: DornkirkTuiApp, selector: str) -> str:
    for screen in reversed(app.screen_stack):
        try:
            return str(screen.query_one(selector, Static).content)
        except Exception:
            continue
    raise AssertionError(f"selector {selector!r} not found")


def _input_disabled(widget: Input) -> bool:
    return widget.disabled


def _turns_seen(session: TournamentSession) -> tuple[ConversationTurn, ...]:
    return session.conversation_turns


async def _send(pilot: Pilot[None], app: DornkirkTuiApp, message: str) -> None:
    shell = _shell(app)
    await _press(pilot, "c")
    input_widget = shell.query_one("#assistant-input", Input)
    assert not _input_disabled(input_widget)
    input_widget.value = message
    await _press(pilot, "enter")
    await app.workers.wait_for_complete()
    await pilot.pause()
    await _press(pilot, "escape")


def _is_architecture_clean() -> list[str]:
    src_root = REPO_ROOT / "src" / "dornkirk"
    tui_package = src_root / "tui"

    def imported(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                modules.add(node.module)
        return modules

    violations: list[str] = []
    app_modules = imported(tui_package / "app.py")
    session_modules = imported(tui_package / "session.py")
    for module in app_modules:
        top = module.split(".", maxsplit=1)[0]
        if top in {"sqlite3", "openai", "anthropic", "requests", "httpx"}:
            violations.append(f"app imports {module}")
        if module == "dornkirk.storage" or module.startswith("dornkirk.storage."):
            violations.append(f"app imports {module}")
        if module == "dornkirk.assistant" or module.startswith("dornkirk.assistant."):
            violations.append(f"app imports {module}")
    for module in session_modules:
        top = module.split(".", maxsplit=1)[0]
        if top in {"textual", "sqlite3", "openai", "anthropic", "requests", "httpx"}:
            violations.append(f"session imports {module}")
        if module == "dornkirk.assistant" or module.startswith("dornkirk.assistant."):
            violations.append(f"session imports {module}")
        if module == "dornkirk.tui.app":
            violations.append(f"session imports {module}")
    gateway_modules = imported(tui_package / "assistant.py")
    for module in gateway_modules:
        top = module.split(".", maxsplit=1)[0]
        if top in {"sqlite3", "textual", "openai", "anthropic", "requests", "httpx"}:
            violations.append(f"assistant gateway imports {module}")
        if module == "dornkirk.storage" or module.startswith("dornkirk.storage."):
            violations.append(f"assistant gateway imports {module}")
    for package in (
        "domain",
        "application",
        "storage",
        "rules",
        "pairing",
        "tournament_plan",
        "simulation",
        "assistant",
        "cli",
    ):
        for path in sorted((src_root / package).glob("*.py")):
            for module in imported(path):
                top = module.split(".", maxsplit=1)[0]
                if top in {"textual", "rich"}:
                    violations.append(f"{package}/{path.name} imports {module}")
                if module == "dornkirk.tui" or module.startswith("dornkirk.tui."):
                    violations.append(f"{package}/{path.name} imports {module}")
    app_source = (tui_package / "app.py").read_text(encoding="utf-8")
    for token in ("sqlite3", "SELECT ", "INSERT ", "UPDATE ", "DELETE ", "execute("):
        if token in app_source:
            violations.append(f"app source contains {token!r}")
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        data = tomllib.load(handle)
    assert data["project"]["dependencies"] == []
    assert "tui" in data["project"]["optional-dependencies"]
    assert any(
        item.startswith("textual") for item in data["project"]["optional-dependencies"]["tui"]
    )
    return violations


def test_e8_complete_tui_workflow_acceptance(tmp_path: Path) -> None:
    database_path = tmp_path / "e8-acceptance.db"
    tournament = _prepare_tournament(database_path)
    division = _division(tournament)
    division_id = division.id
    assert division.name == "Open"
    assert len(division.rounds) == 1

    # Generate real external simulation artifacts for the artifact opener flow.
    plan = load_plan_toml(REPO_ROOT / "examples" / "lab_plan.toml")
    scenario = load_scenario_toml(REPO_ROOT / "examples" / "lab_scenario.toml")
    artifacts = run_simulation_to_artifacts(plan, scenario, tmp_path / "simulation-run")
    report_path = artifacts.output_directory / "report.html"
    assert report_path.is_file()
    assert artifacts.database_path is not None

    opened_paths: list[Path] = []

    def opener(target: Path) -> bool:
        opened_paths.append(target)
        return True

    provider = _ScriptedSequenceProvider(_turns(division_id))

    async def scenario_flow() -> None:
        gateway = AssistantSessionGateway(provider=provider)
        session = TournamentSession(assistant=gateway, artifact_opener=opener)
        app = DornkirkTuiApp(
            session=session,
            startup_path=database_path,
            artifact_hint=artifacts.output_directory,
        )
        async with app.run_test() as pilot:
            await pilot.pause()
            shell = _shell(app)
            assert session.is_open
            assert session.assistant_available is True
            initial_version = session.tournament.state_version
            initial_audit_count = len(session.service.audit_history())

            # 0. Browse structured views before any mutation (leaving default chat mode).
            assert _text(app, "#view-title") == "Roster"
            await _press(pilot, "escape")
            await _press(pilot, "2")
            assert _text(app, "#view-title") == "Pairings"
            assert "Round 1 (in_progress)" in _text(app, "#view-subtitle")
            pairings = session.pairings_view()
            assert len(pairings.boards) == 3
            assert all(board.status == "unresolved" for board in pairings.boards)
            await _press(pilot, "3")
            assert _text(app, "#view-title") == "Results"
            results_table = shell.query_one("#data-table", DataTable)
            results_rows = [
                tuple(str(cell) for cell in results_table.get_row_at(index))
                for index in range(results_table.row_count)
            ]
            assert results_rows[0][1] == "in_progress"
            await _press(pilot, "4")
            assert _text(app, "#view-title") == "Standings"
            standings_before = session.standings_view()
            assert len(standings_before.rows) == 6
            await _press(pilot, "2")

            # 1. Grounded natural-language query: structured artifact matches engine,
            #    no mutation/version/audit change, visible independently of prose.
            await _send(pilot, app, "Show the official Open standings.")
            assert len(provider.requests) == 2
            turn = _turns_seen(session)[-1]
            assert turn.ok
            assert len(turn.query_artifacts) == 1
            artifact = turn.query_artifacts[0]
            assert artifact.operation == "get_division_standings"
            assert "Alice" in artifact.result_json
            assert '"points_half_units": 0' in artifact.result_json
            await _press(pilot, "d")
            structured = _text(app, "#assistant-debug-content")
            await _press(pilot, "escape")
            assert "Grounded engine query artifacts" in structured
            assert "get_division_standings" in structured
            assert "Alice" in structured
            assert session.tournament.state_version == initial_version
            assert len(session.service.audit_history()) == initial_audit_count
            assert _text(app, "#view-title") == "Standings"

            # 2. Natural-language new result entry executes immediately without approval.
            await _send(pilot, app, "Record round 1 board 1 as 450-380.")
            assert len(provider.requests) == 4
            assert session.pending_reviews() == ()
            assert session.tournament.state_version == initial_version + 1
            assert len(session.service.audit_history()) == initial_audit_count + 1
            recorded_entry = session.service.audit_history()[-1]
            assert recorded_entry.operation == "result.game.record"
            assert recorded_entry.source is ChangeSource.ASSISTANT
            assert recorded_entry.actor == Actor("assistant", "Dornkirk Assistant")
            assert _text(app, "#view-title") == "Pairings"
            assert "Approval needed" not in _text(app, "#conversation-log")

            # 3. Direct fast score entry records another new result immediately.
            await _press(pilot, "2")
            assert _text(app, "#view-title") == "Pairings"
            await _press(pilot, "e")
            assert isinstance(app.screen, ScoreEntryScreen)
            for _ in range(3):
                if "board 2" in _text(app, "#score-board").lower():
                    break
                await _press(pilot, "f3")
            assert "board 2" in _text(app, "#score-board").lower()
            score_screen = app.screen
            score_screen.query_one("#score-input-1", Input).value = "400"
            score_screen.query_one("#score-input-2", Input).value = "350"
            await _press(pilot, "enter")
            assert "Next: board 3" in _text(app, "#score-message")
            assert session.tournament.state_version == initial_version + 2
            await _press(pilot, "escape")

            # 4. Approval-gated correction proposal prepared against v(initial+2).
            await _send(pilot, app, "Correct board 1 to 430-350.")
            assert len(provider.requests) == 6
            stale_id = session.pending_reviews()[-1].proposal_id
            assert stale_id is not None

            # Recording the remaining new result advances state; the pending
            # correction is now stale while boards 2/3 are available for correction.
            await _press(pilot, "e")
            assert isinstance(app.screen, ScoreEntryScreen)
            for _ in range(3):
                if "board 3" in _text(app, "#score-board").lower():
                    break
                await _press(pilot, "f3")
            assert "5 Eve score" in _text(app, "#score-label-1")
            score_screen = app.screen
            score_screen.query_one("#score-input-1", Input).value = "420"
            score_screen.query_one("#score-input-2", Input).value = "300"
            await _press(pilot, "enter")
            assert session.tournament.state_version == initial_version + 3
            await _press(pilot, "escape")
            direct_entries = session.service.audit_history()[-2:]
            assert all(entry.source is ChangeSource.HUMAN for entry in direct_entries)
            assert all(
                entry.actor == Actor("tui-director", "Tournament Director")
                for entry in direct_entries
            )
            assert all("proposal_id" in entry.details_dict() for entry in direct_entries)

            # 5. Natural-language valid correction group prepared at current state.
            await _send(pilot, app, "Correct boards 2 and 3 to 410-350 and 420-300.")
            assert len(provider.requests) == 8
            group_turn = _turns_seen(session)[-1]
            assert group_turn.ok
            assert len(group_turn.pending_groups) == 1
            group_id = group_turn.pending_groups[0].identifier
            group_proposal_ids = group_turn.pending_groups[0].proposal_ids
            assert len(group_proposal_ids) == 2
            assert len(session.pending_reviews()) == 2
            assert session.tournament.state_version == initial_version + 3

            # 6. Provider unavailable: conversation fails gracefully; browsing,
            #    pending review/confirm/reject all still work without a model call.
            provider.fail = True
            requests_before_failure = len(provider.requests)
            await _send(pilot, app, "Are you still available?")
            assert len(provider.requests) == requests_before_failure + 1
            assert _turns_seen(session)[-1].errors[0].category == "provider_error"
            assert "provider unavailable" in _text(app, "#status-area")
            await _press(pilot, "4")
            assert _text(app, "#view-title") == "Standings"
            assert session.standings_view().rows
            await _press(pilot, "1")
            assert _text(app, "#view-title") == "Roster"
            await _press(pilot, "r")
            assert session.tournament.state_version == initial_version + 3

            version_before_review = session.tournament.state_version
            audit_before_review = session.service.audit_history()
            requests_before_review = len(provider.requests)
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            pending_table = app.screen.query_one("#pending-list", DataTable)
            assert pending_table.row_count == 2
            # Proposals are listed before groups: stale single is first.
            stale_preview = _text(app, "#pending-preview")
            assert "State: STALE" in stale_preview
            assert stale_id in stale_preview
            await _press(pilot, "c")
            stale_result = _text(app, "#pending-result")
            assert "stale" in stale_result.lower()
            assert "no changes applied" in stale_result.lower()
            assert session.tournament.state_version == version_before_review
            assert session.service.audit_history() == audit_before_review
            assert len(provider.requests) == requests_before_review
            await _press(pilot, "x")
            assert "Rejected proposal" in _text(app, "#pending-result")
            assert session.tournament.state_version == version_before_review
            assert session.service.audit_history() == audit_before_review
            assert len(provider.requests) == requests_before_review
            # Remaining pending group is now selected; confirm offline.
            group_preview = _text(app, "#pending-preview")
            assert f"Pending group: {group_id}" in group_preview
            assert "Board 2: 3 Cara vs 4 Dan" in group_preview
            assert "Board 3: 5 Eve vs 6 Frank" in group_preview
            await _press(pilot, "c")
            group_result = _text(app, "#pending-result")
            assert "2 executed" in group_result
            assert len(provider.requests) == requests_before_review
            await _press(pilot, "escape")
            version_after_group = session.tournament.state_version
            assert version_after_group == version_before_review + 2
            assistant_group_entries = session.service.audit_history()[-2:]
            assert all(entry.source is ChangeSource.ASSISTANT for entry in assistant_group_entries)
            assert all(
                entry.actor == Actor("assistant", "Dornkirk Assistant")
                for entry in assistant_group_entries
            )
            assert [entry.details_dict()["group_id"] for entry in assistant_group_entries] == [
                group_id,
                group_id,
            ]
            assert [
                entry.details_dict()["proposal_id"] for entry in assistant_group_entries
            ] == list(group_proposal_ids)
            assert f"version: {version_after_group}" in _text(app, "#context-bar")

            # 7. Generate/pair next round immediately; start_round stays approval-gated.
            provider.fail = False
            await _send(pilot, app, "Generate, pair, and start round 2.")
            assert len(provider.requests) == requests_before_review + 2
            round_two = session.tournament.divisions[0].rounds[-1]
            assert round_two.number == 2
            assert round_two.status.value == "draft"
            assert round_two.pairing_provenance is not None
            assert round_two.pairing_provenance.strategy_identifier == "seeded_random"
            assert session.tournament.state_version == version_after_group + 2
            next_reviews = session.pending_reviews()
            assert len(next_reviews) == 1
            assert next_reviews[0].kind is PendingReviewKind.PROPOSAL
            assert next_reviews[0].operations == ("start_round",)
            next_proposal_id = next_reviews[0].proposal_id
            assert next_proposal_id is not None
            provider.fail = True
            requests_before_next_confirm = len(provider.requests)
            await _press(pilot, "v")
            assert isinstance(app.screen, PendingReviewScreen)
            next_preview = _text(app, "#pending-preview")
            assert "start_round" in next_preview
            await _press(pilot, "c")
            assert "Confirmed proposal" in _text(app, "#pending-result")
            assert len(provider.requests) == requests_before_next_confirm
            await _press(pilot, "escape")
            assert session.tournament.state_version == version_after_group + 3
            round_two = session.tournament.divisions[0].rounds[-1]
            assert round_two.number == 2
            assert round_two.status.value == "in_progress"
            assert len(round_two.boards) == 3
            assert round_two.pairing_provenance is not None
            assert round_two.pairing_provenance.strategy_identifier == "seeded_random"
            next_entries = session.service.audit_history()[-3:]
            assert all(entry.source is ChangeSource.ASSISTANT for entry in next_entries)
            assert [entry.operation for entry in next_entries] == [
                "round.create",
                "round.pair",
                "round.start",
            ]
            assert next_entries[-1].details_dict()["proposal_id"] == next_proposal_id

            # 8. Navigate to generated round 2 and score through fast entry.
            await _press(pilot, "2")
            await _press(pilot, "n")
            assert session.selected_round_number == 2
            assert "Round 2 (in_progress)" in _text(app, "#view-subtitle")
            await _press(pilot, "e")
            assert isinstance(app.screen, ScoreEntryScreen)
            score_screen = app.screen
            score_screen.query_one("#score-input-1", Input).value = "400"
            score_screen.query_one("#score-input-2", Input).value = "350"
            await _press(pilot, "enter")
            assert session.tournament.state_version == version_after_group + 4
            assert session.service.audit_history()[-1].source is ChangeSource.HUMAN
            await _press(pilot, "escape")
            await _press(pilot, "4")
            standings_after = session.standings_view()
            assert standings_after.rows
            assert standings_after.rows[0].points != "0"

            # 9. Artifact browser opening calls only the injected stub, never a real
            #    browser; missing paths report clear messages.
            await _press(pilot, "b")
            assert opened_paths == [report_path]
            assert "Opened artifact externally" in _text(app, "#status-area")
            session.set_artifact_hint(tmp_path / "missing-report.html")
            await _press(pilot, "b")
            assert "Artifact path not found" in _text(app, "#status-area")
            assert opened_paths == [report_path]

            final_version = session.tournament.state_version
            final_audit_count = len(session.service.audit_history())
            assert final_version == initial_version + 9
            assert final_audit_count == initial_audit_count + 9
            assert provider.fail is True
            assert len(provider.requests) == requests_before_next_confirm
            assert isinstance(app.screen, DornkirkRootScreen)

    asyncio.run(scenario_flow())
    assert opened_paths == [report_path]

    # 10. Copy/reopen final state and audit equality; no transcripts persisted.
    final_state, final_history = _read_state(database_path)
    assert len(final_state.divisions[0].rounds) == 2
    assert final_state.divisions[0].rounds[1].status.value == "in_progress"
    copy_path = tmp_path / "e8-acceptance-copy.db"
    shutil.copy2(database_path, copy_path)
    copied_state, copied_history = _read_state(copy_path)
    assert copied_state == final_state
    assert copied_history == final_history
    assistant_entries = [entry for entry in final_history if entry.source is ChangeSource.ASSISTANT]
    assert len(assistant_entries) == 6
    assert len([entry for entry in assistant_entries if "proposal_id" in entry.details_dict()]) == 3
    grouped_ids = {
        entry.details_dict().get("group_id")
        for entry in assistant_entries
        if entry.details_dict().get("group_id") is not None
    }
    assert len(grouped_ids) == 1
    with SqliteTournamentRepository.open(copy_path) as repository:
        service = TournamentService(repository)
        standings = service.get_division_standings(final_state.divisions[0].id)
        assert standings.rows
    fresh_gateway = AssistantSessionGateway(provider=_ScriptedSequenceProvider([]))
    fresh_session = TournamentSession(assistant=fresh_gateway)
    fresh_session.open_tournament(copy_path)
    try:
        assert len(_turns_seen(fresh_session)) == 0
        assert fresh_session.tournament == final_state
        assert fresh_session.service.audit_history() == final_history
    finally:
        fresh_session.close()

    # 11. Missing BYOK configuration stays disconnected with a clear status; no SDK.
    disabled = build_default_assistant_gateway({})
    assert disabled.available is False
    assert "disconnected" in disabled.status_text.lower()
    disconnected = TournamentSession()
    disconnected.open_tournament(copy_path)
    try:
        assert disconnected.assistant_available is False
        raised = False
        try:
            disconnected.send_conversation_message("hello")
        except SessionError:
            raised = True
        assert raised
    finally:
        disconnected.close()

    # 12. Architecture/import checks: widgets/controller use boundaries only,
    #     no direct SQLite/assistant SDK, and Textual stays optional in core.
    assert _is_architecture_clean() == []
