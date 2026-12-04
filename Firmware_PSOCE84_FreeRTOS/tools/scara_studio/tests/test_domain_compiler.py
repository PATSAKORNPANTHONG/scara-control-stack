from __future__ import annotations

import copy
import json
import struct
import zlib
from pathlib import Path

import pytest
from scara_studio.compiler import (
    HEADER_WORDS,
    INSTRUCTION_WORDS,
    OP_END,
    OP_MOVE_POSE,
    OP_SET_DO,
    OP_WAIT_MS,
    compile_project,
    millimetres_to_micrometres,
)
from scara_studio.domain import (
    ProgramValidationError,
    execution_mode,
    parse_project_bytes,
    validate_execution_mode,
    validate_project,
)
from scara_studio.persistence import load_project, save_project

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
CANONICAL_SCHEMA = ROOT / "docs" / "scara_visual_programming" / "program.schema.json"
PACKAGED_SCHEMA = ROOT / "tools" / "scara_studio" / "src" / "scara_studio" / "data" / "program.schema.json"
PACKAGED_EXAMPLE = ROOT / "tools" / "scara_studio" / "src" / "scara_studio" / "data" / "example.simulation.json"


@pytest.fixture
def example() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _vacuum_cycle_program(example: dict, action: str = "suction", suction_ms: int = 300) -> dict:
    program = copy.deepcopy(example)
    program["blocks"] = [{
        "id": "vacuum_cycle_test",
        "type": "vacuum_cycle",
        "action": action,
        "suction_ms": suction_ms,
    }]
    return program


def _mark_physical_document(program: dict) -> dict:
    program["simulation_only"] = False
    program["machine_binding"] = {
        "machine_id": "direct_fixture_machine",
        "calibration_fingerprint": "1234ABCD",
        "tool_fingerprint": "ABCDEF01",
        "verified_at": "2026-10-12T00:00:00Z",
    }
    return program


def _without_descriptions(value):
    if isinstance(value, dict):
        return {key: _without_descriptions(item) for key, item in value.items() if key != "description"}
    if isinstance(value, list):
        return [_without_descriptions(item) for item in value]
    return value


def _instruction_words(image: bytes, index: int) -> tuple[int, ...]:
    start = (HEADER_WORDS + index * INSTRUCTION_WORDS) * 2
    return struct.unpack(">24H", image[start : start + INSTRUCTION_WORDS * 2])


def test_runtime_schema_tracks_design_schema():
    canonical = json.loads(CANONICAL_SCHEMA.read_text(encoding="utf-8"))
    packaged = json.loads(PACKAGED_SCHEMA.read_text(encoding="utf-8"))
    assert _without_descriptions(packaged) == _without_descriptions(canonical)


def test_bundled_example_matches_design_fixture():
    fixture = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    bundled = json.loads(PACKAGED_EXAMPLE.read_text(encoding="utf-8"))
    assert bundled == fixture


def test_example_compiles_to_documented_image_size_and_chunks(example):
    compiled = compile_project(example)
    assert compiled.instruction_count == 31
    assert compiled.total_words == 760
    assert len(compiled.image) == 1520
    assert len(compiled.image) % 2 == 0
    assert (compiled.total_words + 119) // 120 == 7
    assert compiled.total_words - 6 * 120 == 40
    assert struct.unpack(">4H", compiled.image[:8]) == (0x5052, 1, 31, 24)
    assert _instruction_words(compiled.image, 30)[0] == OP_END
    assert zlib.crc32(compiled.image) & 0xFFFFFFFF == compiled.image_crc32


def test_example_repeat_expansion_retains_source_iteration_map(example):
    compiled = compile_project(example)
    move_rows = [location for location in compiled.locations if location.source_node_id == "move_above_pick"]
    assert [location.occurrence_ordinal for location in move_rows] == [1, 2, 3]
    assert [location.repeat_path for location in move_rows] == [
        (("repeat_pick_place", 1),),
        (("repeat_pick_place", 2),),
        (("repeat_pick_place", 3),),
    ]
    words = _instruction_words(compiled.image, move_rows[0].instruction_index)
    assert words[0:2] == (OP_MOVE_POSE, 7)
    assert words[6:12] == (0xFFFD, 0x8F00, 1, 0x3880, 0, 0)


@pytest.mark.parametrize(
    ("action", "suction_ms", "expected"),
    [
        (
            "suction",
            300,
            [
                (OP_SET_DO, (3, 0, 0)),
                (OP_SET_DO, (1, 1, 0)),
                (OP_SET_DO, (2, 1, 0)),
                (OP_WAIT_MS, (300, 0, 0)),
            ],
        ),
        (
            "hold",
            300,
            [
                (OP_SET_DO, (1, 0, 0)),
                (OP_SET_DO, (2, 0, 0)),
                (OP_SET_DO, (3, 0, 0)),
            ],
        ),
        (
            "release",
            300,
            [
                (OP_SET_DO, (1, 0, 0)),
                (OP_SET_DO, (2, 0, 0)),
                (OP_SET_DO, (3, 1, 0)),
            ],
        ),
    ],
)
def test_vacuum_cycle_expands_to_exact_existing_opcodes(example, action, suction_ms, expected):
    program = _vacuum_cycle_program(example, action, suction_ms)
    compiled = compile_project(program)
    operations = compiled.instructions[:-1]

    assert [(item.opcode, item.arguments) for item in operations] == expected
    assert all(item.location.source_node_id == "vacuum_cycle_test" for item in operations)
    assert all(item.location.source_ordinal == 1 for item in operations)
    assert all(item.location.occurrence_ordinal == 0 for item in operations)
    if action == "suction":
        wait = next(item for item in operations if item.opcode == OP_WAIT_MS)
        assert wait.timeout_ms == suction_ms + 5000


def test_vacuum_cycle_repeat_source_map_uses_one_occurrence_per_source_block(example):
    program = _vacuum_cycle_program(example, "suction", 300)
    program["blocks"] = [{
        "id": "repeat_cycle",
        "type": "repeat",
        "count": 2,
        "children": program["blocks"],
    }]
    operations = compile_project(program).instructions[:-1]

    assert len(operations) == 8
    assert all(item.location.source_node_id == "vacuum_cycle_test" for item in operations)
    assert [item.location.occurrence_ordinal for item in operations] == [1] * 4 + [2] * 4
    assert [item.location.repeat_path for item in operations] == [
        (("repeat_cycle", 1),)
    ] * 4 + [(("repeat_cycle", 2),)] * 4


@pytest.mark.parametrize(
    ("action", "suction_ms"),
    [
        ("vacuum", 300),
        ("suction", 0),
        ("suction", 600001),
        ("suction", 300.5),
        ("suction", True),
    ],
)
def test_vacuum_cycle_rejects_invalid_action_or_dwell(example, action, suction_ms):
    with pytest.raises(ProgramValidationError):
        validate_project(_vacuum_cycle_program(example, action, suction_ms))


def test_vacuum_cycle_typed_and_saved_project_round_trip(tmp_path, example):
    program = _vacuum_cycle_program(example, "release", 425)
    typed = validate_project(program).typed
    assert typed.blocks[0].type == "vacuum_cycle"
    assert typed.to_mapping() == program

    path = tmp_path / "vacuum-cycle.scara.json"
    saved = save_project(path, program)
    loaded = load_project(path)
    assert saved.data == loaded.data == program


def test_execution_mode_is_optional_and_survives_typed_and_saved_round_trip(tmp_path, example):
    legacy = copy.deepcopy(example)
    typed_legacy = validate_project(legacy).typed
    assert typed_legacy.execution_mode is None
    assert execution_mode(legacy) == "codesys"
    assert typed_legacy.to_mapping() == legacy

    direct = copy.deepcopy(legacy)
    direct["execution_mode"] = "direct_psoc"
    typed_direct = validate_project(direct).typed
    assert typed_direct.execution_mode == "direct_psoc"
    assert execution_mode(direct) == "direct_psoc"
    assert typed_direct.to_mapping() == direct

    path = tmp_path / "direct-mode.scara.json"
    assert save_project(path, direct).data == load_project(path).data == direct


def test_execution_mode_schema_accepts_legacy_and_rejects_unknown_mode(example):
    validate_project(example)
    invalid = copy.deepcopy(example)
    invalid["execution_mode"] = "direct"
    with pytest.raises(ProgramValidationError, match="execution_mode"):
        validate_project(invalid)


def test_direct_psoc_validator_accepts_supported_blocks_and_nested_repeats(example):
    program = _mark_physical_document(copy.deepcopy(example))
    program["tools"][0]["do_channel"] = 4
    program["blocks"] = [
        {"id": "set_output", "type": "set_do", "channel": 4, "value": True, "timeout_ms": 1000},
        {"id": "wait", "type": "wait_time", "duration_ms": 100},
        {
            "id": "repeat_supported",
            "type": "repeat",
            "count": 2,
            "children": [
                {"id": "nested_wait", "type": "wait_time", "duration_ms": 50},
                {
                    "id": "nested_repeat",
                    "type": "repeat",
                    "count": 2,
                    "children": [
                        {"id": "nested_output", "type": "set_do", "channel": 4, "value": False, "timeout_ms": 1000}
                    ],
                },
            ],
        },
    ]
    validate_project(program)

    assert validate_execution_mode(program, "direct_psoc") == []


def test_direct_psoc_contract_accepts_names_sequence_count_group_do_and_encoder_moves(example):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["do_names"] = {"1": "Clamp", "4": "Spare output"}
    program["sequence_loop_count"] = 0
    program["points"] = [{
        "id": "encoder_target",
        "name": "Encoder target",
        "encoder_counts": [-2147483648, 0, 2147483647],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }]
    program["blocks"] = [
        {"id": "group_do", "type": "set_do_group", "channels": [1, 4], "value": True, "timeout_ms": 1000},
        {"id": "xy_counts", "type": "move_xy_counts", "point_id": "encoder_target", "speed_rpm": 200, "acceleration": 100, "timeout_ms": 5000},
        {"id": "z_counts", "type": "move_z_counts", "point_id": "encoder_target", "speed_rpm": 100, "acceleration": 80, "timeout_ms": 5000},
    ]

    validate_project(program)
    assert validate_execution_mode(program) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("do_names", {"0": "bad"}),
        ("do_names", {"17": "bad"}),
        ("do_names", {"1": "  \t"}),
        ("do_names", {"1": "x" * 81}),
        ("do_names", {"1": 10}),
        ("sequence_loop_count", -1),
        ("sequence_loop_count", 1001),
        ("sequence_loop_count", True),
        ("sequence_loop_count", 1.0),
    ],
)
def test_direct_document_metadata_rejects_values_outside_contract(example, field, value):
    program = copy.deepcopy(example)
    program[field] = value
    with pytest.raises(ProgramValidationError, match=field):
        validate_project(program)


@pytest.mark.parametrize("channels", [[], [9, 9], [0], [17]])
def test_set_do_group_rejects_empty_duplicate_or_out_of_range_channels(example, channels):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [{
        "id": "group_do", "type": "set_do_group", "channels": channels, "value": True, "timeout_ms": 1000,
    }]
    with pytest.raises(ProgramValidationError):
        validate_project(program)


def test_encoder_points_require_pose_or_counts_and_count_moves_require_counts(example):
    program = copy.deepcopy(example)
    program["blocks"] = [{"id": "wait", "type": "wait_time", "duration_ms": 100}]
    point = program["points"][0]
    pose = point.pop("pose_mm")
    point["encoder_counts"] = [-10, 20, 30]
    validate_project(program)

    point.pop("encoder_counts")
    with pytest.raises(ProgramValidationError):
        validate_project(program)

    point["encoder_counts"] = [1, 2, 3]
    program["blocks"] = [{
        "id": "cartesian_move", "type": "move_point", "point_id": point["id"], "axes": "xy",
        "speed_rpm": 200, "acceleration": 100, "elbow": "auto", "timeout_ms": 5000,
    }]
    with pytest.raises(ProgramValidationError, match="has no pose_mm"):
        validate_project(program)

    program["blocks"] = [{
        "id": "xy_counts", "type": "move_xy_counts", "point_id": point["id"],
        "speed_rpm": 200, "acceleration": 100, "timeout_ms": 5000,
    }]
    validate_project(program)

    point.pop("encoder_counts")
    point["pose_mm"] = pose
    with pytest.raises(ProgramValidationError, match="encoder_counts"):
        validate_project(program)


@pytest.mark.parametrize(
    "counts",
    [[0, 1], [0, 1, 2, 3], [-2147483649, 0, 0], [0, 0, 2147483648], [True, 0, 0]],
)
def test_encoder_counts_require_three_signed_32_bit_integers(example, counts):
    program = copy.deepcopy(example)
    program["points"][0]["encoder_counts"] = counts
    with pytest.raises(ProgramValidationError):
        validate_project(program)


@pytest.mark.parametrize(
    ("kind", "node"),
    [
        ("set_ao", {"id": "ao", "type": "set_ao", "channel": 1, "value": 5000, "timeout_ms": 1000}),
        ("wait_di", {"id": "di", "type": "wait_di", "channel": 1, "expected": True, "stable_ms": 0, "timeout_ms": 1000}),
        ("vacuum", {"id": "vacuum", "type": "vacuum", "tool_id": "tool_simulated_vacuum", "enabled": True, "timeout_ms": 1000}),
    ],
)
def test_direct_psoc_rejects_unsupported_nodes(example, kind, node):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [node]
    errors = validate_execution_mode(program)
    assert any(kind in error for error in errors)


def test_direct_psoc_rejects_vacuum_cycle_when_a_mapped_output_is_damaged(example):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [{
        "id": "cycle", "type": "vacuum_cycle", "action": "hold", "suction_ms": 300,
    }]

    errors = validate_execution_mode(program, damaged_do_channels=(1, 2, 3))

    assert len(errors) == 1
    assert "vacuum_cycle" in errors[0]
    assert "damaged DO1, 2, 3" in errors[0]


@pytest.mark.parametrize(
    ("channels", "damaged"),
    [([1], [1]), ([1, 4], [4]), ([1, 3, 4], [1, 4])],
)
def test_direct_psoc_group_do_checks_every_selected_channel(example, channels, damaged):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [{
        "id": "group_do", "type": "set_do_group", "channels": channels, "value": True, "timeout_ms": 1000,
    }]
    errors = validate_execution_mode(program, damaged_do_channels=damaged)
    assert {f"DO{channel}" for channel in damaged} == {
        f"DO{channel}" for channel in range(1, 17)
        if any(f"DO{channel} is disabled" in error for error in errors)
    }
    assert len(errors) == len(damaged)


@pytest.mark.parametrize(
    ("field_value", "node"),
    [
        (None, {"id": "group_do", "type": "set_do_group", "channels": [1], "value": True, "timeout_ms": 1000}),
        (1, {"id": "xy_counts", "type": "move_xy_counts", "point_id": "encoder_target", "speed_rpm": 200, "acceleration": 100, "timeout_ms": 5000}),
        (1000, {"id": "z_counts", "type": "move_z_counts", "point_id": "encoder_target", "speed_rpm": 100, "acceleration": 80, "timeout_ms": 5000}),
    ],
)
def test_codesys_compiler_rejects_direct_only_contract_fields(example, field_value, node):
    program = copy.deepcopy(example)
    if field_value is not None:
        program["sequence_loop_count"] = field_value
    program["points"] = [{
        "id": "encoder_target",
        "name": "Encoder target",
        "encoder_counts": [1, 2, 3],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }]
    program["blocks"] = [node]
    with pytest.raises(ValueError, match="Direct|sequence_loop_count"):
        compile_project(program)


def test_direct_io_sequence_does_not_require_codesys_machine_binding(example):
    program = copy.deepcopy(example)
    program["simulation_only"] = False
    program["machine_binding"] = None
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [
        {"id": "set_output", "type": "set_do", "channel": 4, "value": True, "timeout_ms": 1000},
        {"id": "wait", "type": "wait_time", "duration_ms": 100},
    ]

    validate_project(program)

    assert validate_execution_mode(program, "direct_psoc") == []


def test_codesys_physical_program_still_requires_machine_binding(example):
    program = copy.deepcopy(example)
    program["simulation_only"] = False
    program["machine_binding"] = None
    program.pop("execution_mode", None)

    with pytest.raises(ProgramValidationError, match="machine binding"):
        validate_project(program)


def test_direct_psoc_validator_blocks_named_vacuum_without_commissioned_tool_map(example):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["machine_binding"]["tool_fingerprint"] = "00000000"
    program["tools"][0]["do_channel"] = 4
    program["blocks"] = [
        {
            "id": "named_vacuum",
            "type": "vacuum",
            "tool_id": "tool_simulated_vacuum",
            "enabled": True,
            "timeout_ms": 1000,
        }
    ]

    errors = validate_execution_mode(program)

    assert len(errors) == 1
    assert "named_vacuum" in errors[0]
    assert "commissioned" in errors[0].lower()
    assert "tool" in errors[0].lower() and "map" in errors[0].lower()


def test_direct_psoc_mode_defaults_to_codesys_and_rejects_motion_and_vacuum_cycle(example):
    move_point = copy.deepcopy(example["blocks"][0]["children"][0])
    move_z = copy.deepcopy(example["blocks"][0]["children"][1])
    program = _mark_physical_document(copy.deepcopy(example))
    program["blocks"] = [
        move_point,
        move_z,
        {"id": "cycle", "type": "vacuum_cycle", "action": "suction", "suction_ms": 250},
    ]
    validate_project(program)
    assert validate_execution_mode(program) == []

    program["execution_mode"] = "direct_psoc"
    errors = validate_execution_mode(program, damaged_do_channels=(1, 2, 3))
    assert any("move_point" in error and "motion/sequence mapping is unavailable" in error for error in errors)
    assert any("move_z" in error and "motion/sequence mapping is unavailable" in error for error in errors)
    assert any("vacuum_cycle" in error and "damaged DO1, 2, 3" in error for error in errors)


@pytest.mark.parametrize("channel", [1, 2, 3, 4])
def test_direct_psoc_validator_rejects_locally_damaged_physical_do_channels(example, channel):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [
        {"id": "damaged_output", "type": "set_do", "channel": channel, "value": True, "timeout_ms": 1000}
    ]
    errors = validate_execution_mode(program, damaged_do_channels=(channel,))
    assert len(errors) == 1
    assert f"DO{channel}" in errors[0]
    assert "disabled" in errors[0]


@pytest.mark.parametrize("channel", range(5, 17))
def test_direct_psoc_validator_rejects_uninstalled_set_do_channels(example, channel):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["blocks"] = [
        {"id": "uninstalled_output", "type": "set_do", "channel": channel, "value": True, "timeout_ms": 1000}
    ]

    # The schema still represents logical outputs 5..16; physical execution does not.
    validate_project(program)
    errors = validate_execution_mode(program, damaged_do_channels=())

    assert errors == [
        f"Block uninstalled_output: DO{channel} is unavailable; only physical DO1..DO4 are installed."
    ]


@pytest.mark.parametrize("channel", [1, 2, 3, 4])
def test_direct_psoc_validator_rejects_vacuum_mapped_to_locally_damaged_physical_do(example, channel):
    program = _mark_physical_document(copy.deepcopy(example))
    program["execution_mode"] = "direct_psoc"
    program["tools"][0]["do_channel"] = channel
    program["blocks"] = [
        {
            "id": "unsafe_vacuum",
            "type": "vacuum",
            "tool_id": "tool_simulated_vacuum",
            "enabled": True,
            "timeout_ms": 1000,
        }
    ]
    errors = validate_execution_mode(program, damaged_do_channels=(channel,))
    assert len(errors) == 1
    assert "unsafe_vacuum" in errors[0]
    assert f"DO{channel}" in errors[0]
    assert "disabled" in errors[0]


def test_direct_psoc_validator_blocks_simulation_only_document(example):
    program = copy.deepcopy(example)
    program["blocks"] = [
        {"id": "supported_wait", "type": "wait_time", "duration_ms": 100}
    ]

    errors = validate_execution_mode(program, "direct_psoc")

    assert errors == [
        "Direct PSoC physical execution is blocked because this document is marked simulation-only."
    ]


def test_vacuum_cycle_expansion_respects_instruction_capacity(example):
    program = _vacuum_cycle_program(example, "hold")
    program["blocks"] = [{
        "id": "repeat_holds",
        "type": "repeat",
        "count": 85,
        "children": program["blocks"],
    }]
    assert compile_project(program).instruction_count == 256

    program["blocks"][0]["count"] = 86
    with pytest.raises(ValueError, match="exceeds 256 instructions including END"):
        compile_project(program)


@pytest.mark.parametrize(
    ("mm", "expected"),
    [(1.2345, 1235), (-1.2345, -1235), (0.0005, 1), (-0.0005, -1), (0.0, 0)],
)
def test_mm_conversion_rounds_half_away_from_zero(mm, expected):
    assert millimetres_to_micrometres(mm) == expected


def test_conversion_rejects_nonfinite_and_overflow():
    for value in (float("nan"), float("inf"), -float("inf"), 3_000_000):
        with pytest.raises(ValueError):
            millimetres_to_micrometres(value)


def test_compilation_is_deterministic(example):
    first = compile_project(example)
    second = compile_project(copy.deepcopy(example))
    assert first.image == second.image
    assert first.image_crc32 == second.image_crc32


def test_repeat_expansion_stops_at_capacity(example):
    example["blocks"][0]["count"] = 100
    with pytest.raises(ValueError, match="exceeds 256 instructions"):
        compile_project(example)


def test_semantic_validation_rejects_bad_references_and_duplicate_ids(example):
    broken_reference = copy.deepcopy(example)
    broken_reference["blocks"][0]["children"][0]["point_id"] = "missing"
    with pytest.raises(ProgramValidationError, match="Unknown point"):
        validate_project(broken_reference)

    duplicated_id = copy.deepcopy(example)
    duplicated_id["blocks"][0]["children"][0]["id"] = duplicated_id["points"][0]["id"]
    with pytest.raises(ProgramValidationError, match="globally unique"):
        validate_project(duplicated_id)


def test_live_upload_requires_non_simulation_verified_binding(example):
    with pytest.raises(ProgramValidationError, match="Simulation-only"):
        validate_project(example, for_live=True)

    example["simulation_only"] = False
    with pytest.raises(ProgramValidationError, match="machine binding"):
        validate_project(example, for_live=True)


def test_wait_and_ao_semantics_are_checked(example):
    broken_wait = copy.deepcopy(example)
    broken_wait["blocks"][0]["children"][3]["stable_ms"] = 2500
    with pytest.raises(ProgramValidationError, match="Stable interval"):
        validate_project(broken_wait)

    bad_ao = copy.deepcopy(example)
    bad_ao["blocks"] = [{"id": "ao", "type": "set_ao", "channel": 3, "value": 1000, "timeout_ms": 1000}]
    with pytest.raises(ProgramValidationError, match="AO channel 3"):
        validate_project(bad_ao)


def test_project_json_rejects_duplicate_keys_and_nonfinite_values():
    with pytest.raises(ProgramValidationError, match="Duplicate JSON key"):
        parse_project_bytes(b'{"schema_version":1,"schema_version":1}')
    with pytest.raises(ProgramValidationError, match="Non-finite"):
        parse_project_bytes(b'{"value":NaN}')


def test_project_save_and_load_are_atomic_round_trip(tmp_path, example):
    path = tmp_path / "recipe.scara.json"
    saved = save_project(path, example)
    loaded = load_project(path)
    assert saved.data == loaded.data == example
    assert not list(tmp_path.glob("*.tmp"))
