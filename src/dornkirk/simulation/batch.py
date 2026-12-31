"""Batch simulation over explicit seed lists/ranges with versioned summaries.

Each requested seed runs in a fresh ``seed-<seed>`` subdirectory under the batch
output root with its own ``tournament.db``, ``run.json``, and ``report.html``.
The requested seed is applied as the scenario's ``master_seed`` for that run;
the scenario's ``dummy_results`` and ``scripted_results`` are preserved. A fixed
seed on a plan's ``seeded_random`` policy still takes precedence over the
master-seed-derived pairing seed, while dummy results always derive from the
run's master seed.

Runs continue when one seed fails. The root ``batch.json`` records requested
seeds, per-run status and relative output paths, structured failure locations,
and counts; ``batch_report.html`` is a simple self-contained human view. The
batch result reports ``ok == False`` and the CLI exits nonzero when any run
fails.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from dornkirk.application import JsonObject, JsonValue
from dornkirk.simulation.artifacts import (
    BATCH_ARTIFACT_HTML_FILENAME,
    BATCH_ARTIFACT_JSON_FILENAME,
    BATCH_ARTIFACT_SCHEMA_VERSION,
    RUN_ARTIFACT_SCHEMA_VERSION,
    SIMULATION_RUNNER_VERSION,
    TOURNAMENT_DATABASE_FILENAME,
    artifact_json_value,
    failure_to_mapping,
    prepare_output_directory,
    write_run_artifacts,
)
from dornkirk.simulation.dummy import DUMMY_ALGORITHM_VERSION
from dornkirk.simulation.prng import PRNG_VERSION
from dornkirk.simulation.runner import SimulationRunResult, run_simulation
from dornkirk.simulation.scenario import SCENARIO_VERSION, SimulationScenario
from dornkirk.simulation.seeds import SEED_DERIVATION_VERSION
from dornkirk.storage.migrations import MIGRATIONS
from dornkirk.tournament_plan import (
    PLAN_VERSION,
    TournamentPlan,
    plan_digest,
    plan_to_mapping,
    serialize_plan_json,
)

_INTEGER_RE = re.compile(r"^-?[0-9]+$")
_RANGE_RE = re.compile(r"^(-?[0-9]+)-(-?[0-9]+)$")

_MASTER_SEED_POLICY = (
    "Each requested seed is used as the scenario master_seed for that run; "
    "dummy_results and scripted_results are preserved. Fixed seeded_random seed "
    "options in the plan still take precedence for pairing; derived pairing and "
    "dummy-result seeds derive from the master seed."
)


def parse_seed_spec(spec: str) -> tuple[int, ...]:
    """Parse an explicit seed list/range such as ``"1,2,3"`` or ``"1-5"``.

    Comma-separated items may be individual integers (including negative
    integers) or inclusive ranges ``start-end`` with ``start <= end``. Duplicate
    seeds and malformed items raise ``ValueError`` with a clear message.
    """

    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("seed specification must be a non-empty string")
    seeds: list[int] = []
    seen: set[int] = set()
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"seed specification contains an empty item: {spec!r}")
        expanded: list[int]
        if _INTEGER_RE.fullmatch(part):
            expanded = [int(part)]
        else:
            match = _RANGE_RE.fullmatch(part)
            if match is None:
                raise ValueError(
                    f"invalid seed item {part!r}; expected an integer or inclusive range start-end"
                )
            start = int(match.group(1))
            end = int(match.group(2))
            if start > end:
                raise ValueError(f"seed range start {start} exceeds end {end} in {part!r}")
            expanded = list(range(start, end + 1))
        for seed in expanded:
            if seed in seen:
                raise ValueError(f"duplicate seed {seed} in specification {spec!r}")
            seen.add(seed)
            seeds.append(seed)
    if not seeds:
        raise ValueError("seed specification produced no seeds")
    return tuple(seeds)


def _validated_seeds(seeds: Sequence[int]) -> tuple[int, ...]:
    items = tuple(seeds)
    if not items:
        raise ValueError("at least one seed is required for a batch")
    result: list[int] = []
    seen: set[int] = set()
    for seed in items:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError(f"batch seeds must be integers, got {seed!r}")
        if seed in seen:
            raise ValueError(f"duplicate batch seed {seed}")
        seen.add(seed)
        result.append(seed)
    return tuple(result)


@dataclasses.dataclass(frozen=True, slots=True)
class BatchRunArtifacts:
    """Result and paths for one seed's run within a batch."""

    seed: int
    result: SimulationRunResult
    output_directory: Path
    database_path: Path | None
    run_json_path: Path
    report_html_path: Path


@dataclasses.dataclass(frozen=True, slots=True)
class BatchArtifacts:
    """Complete outcome and root files for one batch invocation."""

    plan: TournamentPlan
    scenario: SimulationScenario
    requested_seeds: tuple[int, ...]
    runs: tuple[BatchRunArtifacts, ...]
    output_root: Path
    batch_json_path: Path
    batch_html_path: Path

    @property
    def ok(self) -> bool:
        """Whether every seed run completed without failures."""

        return all(run.result.ok for run in self.runs)

    @property
    def completed_count(self) -> int:
        """Number of seed runs that completed without failures."""

        return sum(1 for run in self.runs if run.result.ok)

    @property
    def failed_count(self) -> int:
        """Number of seed runs that failed."""

        return len(self.runs) - self.completed_count


def _scenario_mapping(scenario: SimulationScenario) -> JsonObject:
    scripted: list[JsonValue] = []
    for item in scenario.scripted_results:
        entry: JsonObject = {
            "division": item.division_key,
            "round": item.round_number,
            "board": item.board_number,
            "score_1": item.score_1,
            "score_2": item.score_2,
        }
        if item.players is not None:
            entry["players"] = list(item.players)
        scripted.append(entry)
    return {
        "scenario_version": scenario.scenario_version,
        "master_seed": scenario.master_seed,
        "dummy_results": {"rating_influence": scenario.dummy_results.rating_influence},
        "scripted_results": scripted,
    }


def _batch_versions_mapping() -> JsonObject:
    return {
        "artifact_schema": RUN_ARTIFACT_SCHEMA_VERSION,
        "batch_artifact_schema": BATCH_ARTIFACT_SCHEMA_VERSION,
        "plan_format": PLAN_VERSION,
        "tournament_schema": MIGRATIONS[-1].version,
        "scenario": SCENARIO_VERSION,
        "seed_derivation": SEED_DERIVATION_VERSION,
        "dummy_algorithm": DUMMY_ALGORITHM_VERSION,
        "simulation_prng": PRNG_VERSION,
        "simulation_runner": SIMULATION_RUNNER_VERSION,
    }


def build_batch_artifact(
    plan: TournamentPlan,
    scenario: SimulationScenario,
    runs: Sequence[BatchRunArtifacts],
    output_root: Path,
) -> JsonObject:
    """Build the deterministic JSON-compatible ``batch.json`` mapping."""

    run_entries: list[JsonValue] = []
    completed_count = 0
    failed_count = 0
    for run in runs:
        result = run.result
        if result.ok:
            completed_count += 1
        else:
            failed_count += 1
        relative_directory = run.output_directory.relative_to(output_root).as_posix()
        failures: list[JsonValue] = [failure_to_mapping(item) for item in result.failures]
        run_entries.append(
            {
                "seed": run.seed,
                "master_seed": result.master_seed,
                "status": result.status.value,
                "ok": result.ok,
                "output_directory": relative_directory,
                "database_path": (
                    None
                    if run.database_path is None
                    else run.database_path.relative_to(output_root).as_posix()
                ),
                "run_json_path": run.run_json_path.relative_to(output_root).as_posix(),
                "report_html_path": run.report_html_path.relative_to(output_root).as_posix(),
                "tournament_id": (
                    None if result.tournament_id is None else str(result.tournament_id)
                ),
                "tournament_status": (
                    None if result.tournament is None else result.tournament.status.value
                ),
                "state_version": (
                    None if result.tournament is None else result.tournament.state_version
                ),
                "recorded_result_count": len(result.game_results),
                "failure_count": len(result.failures),
                "failures": failures,
            }
        )
    status = "completed" if failed_count == 0 else "failed"
    return {
        "artifact_schema_version": BATCH_ARTIFACT_SCHEMA_VERSION,
        "kind": "dornkirk.simulation.batch",
        "status": status,
        "ok": failed_count == 0,
        "master_seed_policy": _MASTER_SEED_POLICY,
        "versions": _batch_versions_mapping(),
        "plan": {
            "name": plan.name,
            "plan_version": plan.plan_version,
            "digest": plan_digest(plan),
            "canonical_json": serialize_plan_json(plan),
            "mapping": artifact_json_value(plan_to_mapping(plan)),
        },
        "scenario": _scenario_mapping(scenario),
        "requested_seeds": [run.seed for run in runs],
        "counts": {
            "requested": len(runs),
            "completed": completed_count,
            "failed": failed_count,
        },
        "runs": run_entries,
    }


def batch_artifact_to_json(artifact: Mapping[str, object]) -> str:
    """Serialize a batch artifact to deterministic pretty JSON text."""

    normalized = artifact_json_value(artifact)
    return (
        json.dumps(
            normalized,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    )


_BATCH_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 1.5rem; font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  color: #17202a; background: #f6f7f9; line-height: 1.45;
}
main { max-width: 1100px; margin: 0 auto; }
h1 { margin: 0 0 .3rem; font-size: 1.7rem; }
h2 { margin-top: 1.8rem; border-bottom: 2px solid #d8dee6; padding-bottom: .3rem; }
.card { background: #fff; border: 1px solid #d8dee6; border-radius: .5rem;
  padding: 1rem; margin: 1rem 0; overflow-x: auto; }
.badge { display: inline-block; padding: .15rem .55rem; border-radius: 999px;
  font-weight: 700; text-transform: uppercase; font-size: .78rem; }
.ok { background: #d8f3df; color: #146c37; }
.failed { background: #fde2e2; color: #9d1c1c; }
table { border-collapse: collapse; width: 100%; font-size: .9rem; }
th, td { border: 1px solid #d8dee6; padding: .4rem .5rem; text-align: left;
  vertical-align: top; }
th { background: #eef2f6; }
a { color: #145da0; }
pre { background: #f1f4f8; border: 1px solid #d8dee6; border-radius: .35rem;
  padding: .75rem; overflow-x: auto; font-size: .8rem; white-space: pre-wrap;
  overflow-wrap: anywhere; }
.small { color: #52616f; font-size: .85rem; }
"""


def _escape(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return html.escape(value, quote=True)
    if isinstance(value, (int, float)):
        return str(value)
    return html.escape(json.dumps(artifact_json_value(value), sort_keys=True), quote=True)


def render_batch_html(artifact: Mapping[str, object]) -> str:
    """Render a simple self-contained batch summary/failure HTML page."""

    counts = artifact.get("counts")
    if not isinstance(counts, Mapping):
        counts = {}
    ok = bool(artifact.get("ok"))
    status = artifact.get("status")
    badge = "ok" if ok else "failed"
    plan = artifact.get("plan")
    scenario = artifact.get("scenario")
    rows: list[str] = []
    links: list[str] = []
    raw_runs = artifact.get("runs", [])
    run_items = raw_runs if isinstance(raw_runs, list) else []
    for run in run_items:
        if not isinstance(run, Mapping):
            continue
        run_ok = bool(run.get("ok"))
        run_badge = "ok" if run_ok else "failed"
        seed = run.get("seed")
        output_dir = run.get("output_directory")
        report_path = run.get("report_html_path")
        json_path = run.get("run_json_path")
        failures = run.get("failures")
        failure_parts: list[str] = []
        if isinstance(failures, list):
            for failure in failures:
                if not isinstance(failure, Mapping):
                    continue
                failure_parts.append(
                    f"{failure.get('phase')}/{failure.get('operation')} at division "
                    f"{failure.get('division_key')}, round {failure.get('round_number')}, "
                    f"board {failure.get('board_number')}: {failure.get('message')}"
                )
        failure_html = "<br>".join(_escape(part) for part in failure_parts) or "—"
        rows.append(
            "<tr>"
            f"<td>{_escape(seed)}</td>"
            f'<td><span class="badge {run_badge}">{_escape(run.get("status"))}</span></td>'
            f"<td><code>{_escape(output_dir)}</code></td>"
            f"<td>{_escape(run.get('tournament_id'))}</td>"
            f"<td>{_escape(run.get('tournament_status'))}</td>"
            f"<td>{_escape(run.get('failure_count'))}</td>"
            f"<td>{failure_html}</td>"
            "</tr>"
        )
        if isinstance(report_path, str) and isinstance(json_path, str):
            links.append(
                f'<li>seed {_escape(seed)}: <a href="{_escape(report_path)}">report.html</a>, '
                f'<a href="{_escape(json_path)}">run.json</a></li>'
            )
    table_rows = "".join(rows) or ('<tr><td colspan="7">No batch runs recorded.</td></tr>')
    plan_digest_value = plan.get("digest") if isinstance(plan, Mapping) else None
    scenario_seed = scenario.get("master_seed") if isinstance(scenario, Mapping) else None
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<style>{_BATCH_CSS}</style>"
        "<title>Dornkirk simulation batch report</title></head><body><main>"
        "<h1>Dornkirk simulation batch report</h1>"
        f'<p>Status: <span class="badge {badge}">{_escape(status)}</span></p>'
        '<section class="card"><h2>Batch summary</h2>'
        f"<p>Requested seeds: <strong>{_escape(artifact.get('requested_seeds'))}</strong></p>"
        f"<p>Requested: {_escape(counts.get('requested'))}, completed: "
        f"{_escape(counts.get('completed'))}, failed: {_escape(counts.get('failed'))}</p>"
        f"<p>Scenario master seed: {_escape(scenario_seed)}; plan digest "
        f"<code>{_escape(plan_digest_value)}</code></p>"
        f'<p class="small">{_escape(artifact.get("master_seed_policy"))}</p>'
        "</section>"
        '<section class="card"><h2>Runs</h2>'
        "<table><thead><tr><th>Seed</th><th>Status</th><th>Output directory</th>"
        "<th>Tournament ID</th><th>Tournament status</th><th>Failures</th>"
        f"<th>Failure details</th></tr></thead><tbody>{table_rows}</tbody></table>"
        f"<h3>Artifact links</h3><ul>{''.join(links) or '<li>None</li>'}</ul>"
        "</section>"
        '<section class="card"><h2>Scenario and versions</h2>'
        f"<pre>{_escape(scenario)}</pre>"
        f"<pre>{_escape(artifact.get('versions'))}</pre>"
        "</section>"
        "</main></body></html>\n"
    )


def run_batch(
    plan: TournamentPlan,
    scenario: SimulationScenario,
    seeds: Sequence[int],
    output_root: str | Path,
) -> BatchArtifacts:
    """Run the same plan/scenario across explicit seeds into a fresh output root.

    Each seed runs in a freshly created ``seed-<seed>`` directory. Existing
    non-empty output roots are refused before any directory or file is created.
    A failing seed does not stop later seeds; all per-seed artifacts plus the
    root ``batch.json`` and ``batch_report.html`` are always written.
    """

    if not isinstance(plan, TournamentPlan):
        raise TypeError(f"plan must be a TournamentPlan, got {type(plan).__name__}")
    if not isinstance(scenario, SimulationScenario):
        raise TypeError(f"scenario must be a SimulationScenario, got {type(scenario).__name__}")
    seed_list = _validated_seeds(seeds)
    root = prepare_output_directory(output_root, label="batch output directory")
    runs: list[BatchRunArtifacts] = []
    for seed in seed_list:
        seed_directory = prepare_output_directory(
            root / f"seed-{seed}",
            label="seed output directory",
        )
        seed_scenario = replace(scenario, master_seed=seed)
        database_path = seed_directory / TOURNAMENT_DATABASE_FILENAME
        result = run_simulation(plan, seed_scenario, database_path=database_path)
        present_database = database_path if database_path.exists() else None
        written = write_run_artifacts(result, seed_directory, database_path=present_database)
        runs.append(
            BatchRunArtifacts(
                seed=seed,
                result=result,
                output_directory=seed_directory,
                database_path=present_database,
                run_json_path=written.run_json_path,
                report_html_path=written.report_html_path,
            )
        )
    artifact = build_batch_artifact(plan, scenario, runs, root)
    batch_json_path = root / BATCH_ARTIFACT_JSON_FILENAME
    batch_html_path = root / BATCH_ARTIFACT_HTML_FILENAME
    batch_json_path.write_text(batch_artifact_to_json(artifact), encoding="utf-8")
    batch_html_path.write_text(render_batch_html(artifact), encoding="utf-8")
    return BatchArtifacts(
        plan=plan,
        scenario=scenario,
        requested_seeds=seed_list,
        runs=tuple(runs),
        output_root=root,
        batch_json_path=batch_json_path,
        batch_html_path=batch_html_path,
    )


__all__ = [
    "BATCH_ARTIFACT_HTML_FILENAME",
    "BATCH_ARTIFACT_JSON_FILENAME",
    "BATCH_ARTIFACT_SCHEMA_VERSION",
    "BatchArtifacts",
    "BatchRunArtifacts",
    "batch_artifact_to_json",
    "build_batch_artifact",
    "parse_seed_spec",
    "render_batch_html",
    "run_batch",
]
