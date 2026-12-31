"""Headless standard-library CLI for prepare, simulation runs, and batches.

Run with ``python -m dornkirk.cli`` (or ``uv run python -m dornkirk.cli``).
Commands:

* ``prepare PLAN --database PATH`` reserves a fresh real SQLite tournament file
  in the ``setup`` stage from a validated plan using the normal application and
  E6 proposal flow with human operator attribution.
* ``run PLAN SCENARIO --output DIR`` (alias ``simulate``) runs one deterministic
  simulation into a fresh directory containing ``tournament.db``, ``run.json``,
  and ``report.html``.
* ``batch PLAN SCENARIO --seeds SPEC --output DIR`` runs the same plan/scenario
  over an explicit seed list or inclusive range (for example ``1,2,3`` or
  ``1-5``), with per-seed directories and a root ``batch.json`` summary.

Exit codes are 0 for success, 1 for validation/operation/simulation failures
(including a batch with any failed seed), and argparse's 2 for CLI usage errors.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from collections.abc import Sequence
from pathlib import Path

from dornkirk.application import (
    Actor,
    ChangeSource,
    PrepareTournamentInput,
    ProposalClient,
    RequestContext,
    TournamentService,
)
from dornkirk.simulation import (
    SimulationArtifacts,
    parse_seed_spec,
    run_batch,
    run_simulation_to_artifacts,
)
from dornkirk.simulation.scenario import (
    SimulationScenario,
    parse_scenario_json,
    parse_scenario_toml,
)
from dornkirk.storage import SqliteTournamentRepository
from dornkirk.tournament_plan import (
    TournamentPlan,
    parse_plan_json,
    parse_plan_toml,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


class CliError(Exception):
    """A clear, user-facing CLI failure."""


def _load_plan_file(path: Path) -> TournamentPlan:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read plan file {path}: {exc}") from exc
    try:
        if path.suffix.casefold() == ".json":
            return parse_plan_json(text)
        return parse_plan_toml(text)
    except Exception as exc:
        raise CliError(f"invalid plan {path}: {exc}") from exc


def _load_scenario_file(path: Path) -> SimulationScenario:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CliError(f"cannot read scenario file {path}: {exc}") from exc
    try:
        if path.suffix.casefold() == ".json":
            return parse_scenario_json(text)
        return parse_scenario_toml(text)
    except Exception as exc:
        raise CliError(f"invalid scenario {path}: {exc}") from exc


def _remove_target_database_files(target: Path) -> None:
    candidates = (
        target,
        Path(f"{target}-journal"),
        Path(f"{target}-wal"),
        Path(f"{target}-shm"),
    )
    for candidate in candidates:
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def _prepare_command(args: argparse.Namespace) -> int:
    plan = _load_plan_file(Path(args.plan))
    target = Path(args.database)
    if target.exists() or target.is_symlink():
        raise CliError(f"refusing to overwrite existing target: {target}")
    if not target.parent.is_dir():
        raise CliError(f"parent directory does not exist for database target: {target.parent}")
    context = RequestContext(
        Actor(args.actor_id, args.actor_name),
        ChangeSource.HUMAN,
    )
    try:
        with SqliteTournamentRepository.create_file(target) as repository:
            service = TournamentService(repository)
            client = ProposalClient(service)
            proposal = client.create_proposal(
                "prepare_tournament",
                PrepareTournamentInput(plan=plan),
                context=context,
            )
            result = client.execute(proposal.proposal_id)
            tournament = result.tournament
            view = service.get_tournament_plan()
            audit_entry = service.audit_history()[-1]
    except Exception as exc:
        _remove_target_database_files(target)
        raise CliError(f"could not prepare tournament in {target}: {exc}") from exc

    player_count = sum(len(division.players) for division in tournament.divisions)
    exportable = view.effective_plan is not None and not view.missing_schedule
    print(
        f"Prepared {tournament.name!r} in setup stage at version "
        f"{tournament.state_version} in {target}"
    )
    print(f"  tournament_id: {tournament.id}")
    print(f"  ruleset: {tournament.ruleset.identifier} {tournament.ruleset.version}")
    print(f"  planned_rounds: {tournament.planned_rounds}")
    print(f"  divisions: {len(tournament.divisions)}; players: {player_count}")
    print(f"  plan_digest: {plan_digest_value(tournament)}")
    print(f"  effective_plan_exportable: {'yes' if exportable else 'no'}")
    print(
        f"  audit: {audit_entry.operation} by {audit_entry.actor.identifier} "
        f"({audit_entry.source.value})"
    )
    return EXIT_OK


def plan_digest_value(tournament: object) -> str:
    """Return the persisted prepared-plan digest for a prepared tournament."""

    prepared = getattr(tournament, "prepared_plan", None)
    if prepared is None:
        return "(none)"
    return str(prepared.digest)


def _print_failure_summary(result: SimulationArtifacts) -> None:
    for failure in result.result.failures:
        print(
            f"Failure [{failure.phase.value}/{failure.operation}] "
            f"seed={failure.seed if failure.seed is not None else failure.master_seed} "
            f"division={failure.division_key} round={failure.round_number} "
            f"board={failure.board_number}: {failure.message}",
            file=sys.stderr,
        )


def _run_command(args: argparse.Namespace) -> int:
    plan = _load_plan_file(Path(args.plan))
    scenario = _load_scenario_file(Path(args.scenario))
    artifacts = run_simulation_to_artifacts(plan, scenario, Path(args.output))
    result = artifacts.result
    database_label = (
        str(artifacts.database_path) if artifacts.database_path is not None else "(absent)"
    )
    print(
        f"Simulation {result.status.value} for {plan.name!r} "
        f"(master_seed={result.master_seed}, plan_digest={result.plan_digest})"
    )
    print(f"  output_directory: {artifacts.output_directory}")
    print(f"  database: {database_label}")
    print(f"  run_json: {artifacts.run_json_path}")
    print(f"  report_html: {artifacts.report_html_path}")
    if result.failures:
        print(f"  failures: {len(result.failures)}", file=sys.stderr)
        _print_failure_summary(artifacts)
        return EXIT_ERROR
    return EXIT_OK


def _batch_command(args: argparse.Namespace) -> int:
    plan = _load_plan_file(Path(args.plan))
    scenario = _load_scenario_file(Path(args.scenario))
    try:
        seeds = parse_seed_spec(args.seeds)
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    batch = run_batch(plan, scenario, seeds, Path(args.output))
    status_label = "completed" if batch.ok else "failed"
    print(
        f"Batch {status_label} for {plan.name!r} "
        f"({len(batch.runs)} seed(s): {batch.completed_count} completed, "
        f"{batch.failed_count} failed)"
    )
    print(f"  output_root: {batch.output_root}")
    print(f"  batch_json: {batch.batch_json_path}")
    print(f"  batch_report: {batch.batch_html_path}")
    for run in batch.runs:
        if run.result.ok:
            print(f"  seed {run.seed}: completed -> {run.run_json_path}")
        else:
            failure = run.result.failure
            location = ""
            if failure is not None:
                location = (
                    f" [{failure.phase.value}/{failure.operation} "
                    f"division={failure.division_key} round={failure.round_number} "
                    f"board={failure.board_number}]"
                )
            print(
                f"  seed {run.seed}: FAILED{location}: "
                f"{failure.message if failure is not None else 'unknown failure'}",
                file=sys.stderr,
            )
    return EXIT_OK if batch.ok else EXIT_ERROR


def build_parser() -> argparse.ArgumentParser:
    """Build the stdlib argparse parser for the headless CLI."""

    parser = argparse.ArgumentParser(
        prog="python -m dornkirk.cli",
        description=(
            "Prepare real Dornkirk tournament databases and run deterministic "
            "simulation artifacts without an LLM or terminal UI."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser(
        "prepare",
        help="create a fresh setup-stage tournament database from a plan",
        description=(
            "Validate a plan, then create a fresh SQLite tournament database in the "
            "setup stage through the normal prepare_tournament proposal flow."
        ),
    )
    prepare.add_argument("plan", help="path to a TOML (or JSON) tournament plan")
    prepare.add_argument(
        "--database",
        required=True,
        help="target path for a new .db tournament file (must not exist)",
    )
    prepare.add_argument(
        "--actor-id",
        default="local-director",
        help="operator actor identifier recorded in the prepare audit entry",
    )
    prepare.add_argument(
        "--actor-name",
        default="Tournament Director",
        help="operator display name recorded in the prepare audit entry",
    )
    prepare.set_defaults(handler=_prepare_command)

    run = subparsers.add_parser(
        "run",
        aliases=["simulate"],
        help="run one simulation into a fresh output directory",
        description=(
            "Run one deterministic simulation and write tournament.db, run.json, "
            "and report.html into a fresh (absent or empty) output directory."
        ),
    )
    run.add_argument("plan", help="path to a TOML (or JSON) tournament plan")
    run.add_argument("scenario", help="path to a TOML or JSON simulation scenario")
    run.add_argument(
        "--output",
        required=True,
        help="fresh output directory for tournament.db, run.json, and report.html",
    )
    run.set_defaults(handler=_run_command)

    batch = subparsers.add_parser(
        "batch",
        help="run the same simulation across an explicit seed list/range",
        description=(
            "Run the same plan/scenario for each requested seed into per-seed "
            "directories plus batch.json and batch_report.html under a fresh root."
        ),
    )
    batch.add_argument("plan", help="path to a TOML (or JSON) tournament plan")
    batch.add_argument("scenario", help="path to a TOML or JSON simulation scenario")
    batch.add_argument(
        "--seeds",
        required=True,
        help="comma-separated seeds or inclusive ranges, e.g. '1,2,3' or '1-5'",
    )
    batch.add_argument(
        "--output",
        required=True,
        help="fresh output root for per-seed directories and the batch summary",
    )
    batch.set_defaults(handler=_batch_command)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the headless CLI and return its process exit code."""

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result: int = args.handler(args)
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:
        print(
            f"Error: {type(exc).__module__}.{type(exc).__qualname__}: {exc}",
            file=sys.stderr,
        )
        return EXIT_ERROR
    return result


__all__ = [
    "EXIT_ERROR",
    "EXIT_OK",
    "EXIT_USAGE",
    "CliError",
    "build_parser",
    "main",
]
