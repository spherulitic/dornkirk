import pytest

from dornkirk.simulation import (
    SCENARIO_VERSION,
    SEED_DERIVATION_VERSION,
    DummyResultOptions,
    ScenarioParseError,
    ScenarioValidationError,
    ScriptedResult,
    SimulationScenario,
    derive_dummy_seed,
    derive_pairing_seed,
    derive_seed,
    load_scenario_toml,
    parse_scenario_json,
    parse_scenario_toml,
)


def test_parse_toml_scenario_with_dummy_options_and_scripted_overrides() -> None:
    scenario = parse_scenario_toml(
        """
scenario_version = 1
master_seed = 12345

[dummy_results]
rating_influence = 0.35

[[scripted_results]]
division = "open"
round = 1
board = 2
score_1 = 450
score_2 = -10
players = ["alice", "bob"]

[[scripted_results]]
division = "open"
round = 1
board = 1
score_1 = 300
score_2 = 300
"""
    )

    assert scenario.scenario_version == SCENARIO_VERSION == 1
    assert scenario.master_seed == 12345
    assert scenario.dummy_results == DummyResultOptions(rating_influence=0.35)
    assert [item.target for item in scenario.scripted_results] == [
        ("open", 1, 1),
        ("open", 1, 2),
    ]
    first = scenario.scripted_results[0]
    assert first.score_1 == 300
    assert first.score_2 == 300
    assert first.players is None
    second = scenario.scripted_results[1]
    assert second.score_1 == 450
    assert second.score_2 == -10
    assert second.players == ("alice", "bob")
    assert scenario.scripted_for("open", 1, 2) == second
    assert scenario.scripted_for("open", 1, 3) is None


def test_parse_json_scenario_matches_toml_shape() -> None:
    scenario = parse_scenario_json(
        """
{
  "scenario_version": 1,
  "master_seed": -7,
  "dummy_results": {"rating_influence": 1},
  "scripted_results": [
    {"division": "d1", "round": 2, "board": 1, "score_1": 0, "score_2": -50}
  ]
}
"""
    )
    assert scenario.master_seed == -7
    assert scenario.dummy_results.rating_influence == 1.0
    assert scenario.scripted_results == (ScriptedResult("d1", 2, 1, 0, -50),)


def test_scenario_defaults_allow_missing_dummy_and_scripted_sections() -> None:
    scenario = parse_scenario_toml("scenario_version = 1\nmaster_seed = 0\n")
    assert scenario.dummy_results == DummyResultOptions()
    assert scenario.scripted_results == ()
    assert scenario.master_seed == 0


def test_typed_construction_validates_local_fields() -> None:
    with pytest.raises(ScenarioValidationError, match="scenario version"):
        SimulationScenario(master_seed=1, scenario_version=2)
    with pytest.raises(ScenarioValidationError, match="master seed must be an integer"):
        SimulationScenario(master_seed=True)
    with pytest.raises(ScenarioValidationError, match=r"between 0\.0 and 1\.0"):
        DummyResultOptions(rating_influence=1.5)
    with pytest.raises(ScenarioValidationError, match="finite"):
        DummyResultOptions(rating_influence=float("nan"))
    with pytest.raises(ScenarioValidationError, match="positive integer"):
        ScriptedResult("open", 0, 1, 1, 2)
    with pytest.raises(ScenarioValidationError, match="positive integer"):
        ScriptedResult("open", 1, 0, 1, 2)
    with pytest.raises(ScenarioValidationError, match="score_1 must be an integer"):
        ScriptedResult("open", 1, 1, True, 2)
    with pytest.raises(ScenarioValidationError, match="distinct"):
        ScriptedResult("open", 1, 1, 1, 2, players=("a", "a"))
    with pytest.raises(ScenarioValidationError, match="exactly two"):
        ScriptedResult("open", 1, 1, 1, 2, players=("a",))  # type: ignore[arg-type]


def test_scenario_has_no_plan_setup_fields_and_rejects_unknown_fields() -> None:
    with pytest.raises(ScenarioValidationError) as exc_info:
        parse_scenario_toml(
            """
scenario_version = 1
master_seed = 1
[tournament]
name = "Nope"
"""
        )
    assert exc_info.value.path == "tournament"
    assert "unknown field" in exc_info.value.message

    with pytest.raises(ScenarioValidationError) as exc_info:
        parse_scenario_toml(
            """
scenario_version = 1
master_seed = 1
[[players]]
key = "a"
"""
        )
    assert exc_info.value.path == "players"

    with pytest.raises(ScenarioValidationError, match="unknown field 'extra'"):
        parse_scenario_toml(
            """
scenario_version = 1
master_seed = 1
[dummy_results]
rating_influence = 0.2
extra = true
"""
        )

    with pytest.raises(ScenarioValidationError, match="unknown field 'seed'"):
        parse_scenario_toml(
            """
scenario_version = 1
master_seed = 1
[[scripted_results]]
division = "open"
round = 1
board = 1
score_1 = 1
score_2 = 2
seed = 3
"""
        )


def test_scenario_rejects_missing_required_fields_and_bad_types() -> None:
    with pytest.raises(ScenarioValidationError, match="missing required field 'master_seed'"):
        parse_scenario_toml("scenario_version = 1\n")
    with pytest.raises(ScenarioValidationError, match="unsupported scenario version 2"):
        parse_scenario_toml("scenario_version = 2\nmaster_seed = 1\n")
    with pytest.raises(ScenarioValidationError, match="must be an integer"):
        parse_scenario_toml("scenario_version = 1\nmaster_seed = 1.5\n")
    with pytest.raises(ScenarioValidationError, match="must be an integer"):
        parse_scenario_json('{"scenario_version": 1, "master_seed": true}')
    with pytest.raises(ScenarioValidationError, match="must be an array"):
        parse_scenario_json('{"scenario_version": 1, "master_seed": 1, "scripted_results": {}}')
    with pytest.raises(ScenarioValidationError, match="division key must not be empty"):
        parse_scenario_json(
            '{"scenario_version": 1, "master_seed": 1, '
            '"scripted_results": [{"division": " ", "round": 1, "board": 1, '
            '"score_1": 1, "score_2": 2}]}'
        )


def test_scenario_rejects_duplicate_scripted_targets_and_pairs() -> None:
    text = """
scenario_version = 1
master_seed = 1

[[scripted_results]]
division = "open"
round = 1
board = 1
score_1 = 1
score_2 = 2

[[scripted_results]]
division = "open"
round = 1
board = 1
score_1 = 3
score_2 = 4
"""
    with pytest.raises(ScenarioValidationError, match="duplicate scripted target"):
        parse_scenario_toml(text)
    with pytest.raises(ScenarioValidationError, match="duplicate scripted target"):
        parse_scenario_json(
            '{"scenario_version": 1, "master_seed": 1, "scripted_results": ['
            '{"division": "open", "round": 1, "board": 1, "score_1": 1, "score_2": 2},'
            '{"division": "open", "round": 1, "board": 1, "score_1": 3, "score_2": 4}]}'
        )

    pair_duplicate = """
scenario_version = 1
master_seed = 1

[[scripted_results]]
division = "open"
round = 1
board = 1
score_1 = 1
score_2 = 2
players = ["a", "b"]

[[scripted_results]]
division = "open"
round = 1
board = 2
score_1 = 3
score_2 = 4
players = ["b", "a"]
"""
    with pytest.raises(ScenarioValidationError, match="duplicate scripted player-pair"):
        parse_scenario_toml(pair_duplicate)


def test_scenario_json_rejects_duplicate_object_keys_and_nonfinite_numbers() -> None:
    with pytest.raises(ScenarioParseError, match="duplicate JSON object key"):
        parse_scenario_json('{"scenario_version": 1, "master_seed": 1, "master_seed": 2}')
    with pytest.raises(ScenarioParseError, match="non-finite"):
        parse_scenario_json('{"scenario_version": 1, "master_seed": 1, "x": NaN}')
    with pytest.raises(ScenarioParseError, match="invalid JSON"):
        parse_scenario_json("{not json")
    with pytest.raises(ScenarioParseError, match="invalid TOML"):
        parse_scenario_toml("scenario_version = [")


def test_load_scenario_toml_reads_file_and_reports_missing_path(tmp_path: object) -> None:
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    path = tmp_path / "scenario.toml"
    path.write_text("scenario_version = 1\nmaster_seed = 5\n", encoding="utf-8")
    scenario = load_scenario_toml(path)
    assert scenario.master_seed == 5
    with pytest.raises(ScenarioParseError, match="cannot read TOML scenario"):
        load_scenario_toml(tmp_path / "missing.toml")


def test_seed_derivation_is_documented_domain_separated_and_pinned() -> None:
    assert SEED_DERIVATION_VERSION == 1
    assert derive_seed(12345, "pairing-seed", "open", 1) == 2215424116195725748
    assert derive_seed(12345, "pairing-seed", "open", 2) == 1224559188312502208
    assert derive_pairing_seed(12345, "open", 1) == 2215424116195725748
    assert derive_seed(12345, "dummy-result", "open", 1) != derive_pairing_seed(12345, "open", 1)
    assert (
        derive_dummy_seed(
            42,
            division_key="open",
            round_number=1,
            board_number=1,
            player_1_id="p1",
            player_2_id="p2",
        )
        == 2292812557240123779
    )
    # Negative master seeds and different purposes derive distinct signed-64-safe values.
    negative = derive_seed(-1, "pairing-seed", "open", 1)
    assert 0 <= negative < 2**63
    assert negative != derive_seed(1, "pairing-seed", "open", 1)
    assert derive_seed(1, "a", "x") != derive_seed(1, "b", "x")
    assert derive_seed(1, "a", "x") != derive_seed(1, "a", "y")
    assert derive_seed(1, "a", 1) != derive_seed(1, "a", "1")
    with pytest.raises(TypeError):
        derive_seed(True, "purpose")
    with pytest.raises(ValueError):
        derive_seed(1, "")
    with pytest.raises(TypeError):
        derive_seed(1, "purpose", True)
