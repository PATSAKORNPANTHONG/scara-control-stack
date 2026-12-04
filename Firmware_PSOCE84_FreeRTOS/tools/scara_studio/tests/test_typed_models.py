from __future__ import annotations

import copy
import json
import struct
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from scara_studio.compiler import (
    HEADER_WORDS,
    INSTRUCTION_WORDS,
    OP_END,
    compile_project,
)
from scara_studio.domain import ProgramValidationError, validate_project
from scara_studio.models import (
    MachineBinding,
    MoveXYCountsNode,
    MoveZCountsNode,
    MovePointNode,
    RepeatNode,
    SetDOGroupNode,
    TypedProgramDocument,
)

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


@pytest.fixture
def example() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _image_instruction_words(image: bytes, index: int) -> tuple[int, ...]:
    start = (HEADER_WORDS + index * INSTRUCTION_WORDS) * 2
    return struct.unpack(">24H", image[start : start + INSTRUCTION_WORDS * 2])


def test_typed_document_round_trips_all_schema_fields(example):
    example["editor_layout"] = {"nodes": {"move_pick": {"x": 42, "y": -5}}, "zoom": 1.25}
    typed = validate_project(example).typed

    assert isinstance(typed, TypedProgramDocument)
    assert typed.to_mapping() == example
    assert isinstance(typed.blocks[0], RepeatNode)
    assert isinstance(typed.blocks[0].children[0], MovePointNode)
    assert typed.blocks[0].children[0].point_id == "point_above_pick"


def test_typed_direct_contract_round_trips_and_preserves_legacy_omissions(example):
    legacy = validate_project(example).typed
    assert legacy.sequence_loop_count == 1
    assert "sequence_loop_count" not in legacy.to_mapping()
    assert "do_names" not in legacy.to_mapping()

    direct = copy.deepcopy(example)
    direct["execution_mode"] = "direct_psoc"
    direct["do_names"] = {"9": "Clamp", "16": "Spare output"}
    direct["sequence_loop_count"] = 0
    direct["points"] = [{
        "id": "encoder_target",
        "name": "Encoder target",
        "encoder_counts": [-2147483648, 12, 2147483647],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }]
    direct["blocks"] = [
        {"id": "group_do", "type": "set_do_group", "channels": [9, 16], "value": True, "timeout_ms": 1000},
        {"id": "xy_counts", "type": "move_xy_counts", "point_id": "encoder_target", "speed_rpm": 200, "acceleration": 100, "timeout_ms": 5000},
        {"id": "z_counts", "type": "move_z_counts", "point_id": "encoder_target", "speed_rpm": 100, "acceleration": 80, "timeout_ms": 5000},
    ]

    typed = validate_project(direct).typed

    assert typed.to_mapping() == direct
    assert typed.sequence_loop_count == 0
    assert typed.do_names["9"] == "Clamp"
    assert typed.points[0].pose_mm is None
    assert typed.points[0].encoder_counts == (-2147483648, 12, 2147483647)
    assert isinstance(typed.blocks[0], SetDOGroupNode)
    assert typed.blocks[0].channels == (9, 16)
    assert isinstance(typed.blocks[1], MoveXYCountsNode)
    assert isinstance(typed.blocks[2], MoveZCountsNode)
    with pytest.raises(TypeError):
        typed.do_names["9"] = "changed"


def test_typed_model_is_deeply_immutable_and_detached_from_input(example):
    typed = validate_project(example).typed
    point_id = typed.points[0].id
    pose_x = typed.points[0].pose_mm.x
    example["points"][0]["pose_mm"]["x"] = pose_x + 100
    example["blocks"][0]["children"].clear()

    assert typed.points[0].id == point_id
    assert typed.points[0].pose_mm.x == pose_x
    assert typed.blocks[0].children
    with pytest.raises(FrozenInstanceError):
        typed.points[0].pose_mm.x = 0
    with pytest.raises(FrozenInstanceError):
        typed.name = "mutated"


def test_dict_program_document_and_typed_model_compile_to_identical_wire_image(example):
    original = compile_project(example)
    document = validate_project(example)
    via_document = compile_project(document)
    via_typed = compile_project(document.typed)

    assert via_document.image == original.image == via_typed.image
    assert via_document.image_crc32 == original.image_crc32 == via_typed.image_crc32
    assert via_document.locations == original.locations == via_typed.locations
    assert via_document.instructions == original.instructions == via_typed.instructions


def test_compiled_instruction_models_retain_exact_wire_rows_and_sources(example):
    result = compile_project(example)

    assert len(result.instructions) == result.instruction_count
    assert result.instructions[-1].opcode == OP_END
    for instruction in result.instructions:
        assert instruction.wire_words == _image_instruction_words(result.image, instruction.instruction_index)
        assert instruction.location == result.locations[instruction.instruction_index]
        assert instruction.opcode == instruction.wire_words[0]
        assert instruction.axis_mask == instruction.wire_words[1]
    first_move = next(item for item in result.instructions if item.location.source_node_id == "move_above_pick")
    assert first_move.arguments == (-160_000, 80_000, 0)
    assert first_move.location.repeat_path == (("repeat_pick_place", 1),)


def test_compiled_artifact_keeps_the_validated_machine_binding_with_its_source_map(example):
    example["simulation_only"] = False
    example["machine_binding"] = {
        "machine_id": "bench_scara_01",
        "calibration_fingerprint": "11223344",
        "tool_fingerprint": "55667788",
        "verified_at": "2026-10-08T12:00:00Z",
    }
    result = compile_project(example, for_live=True)

    assert result.machine_binding == MachineBinding.from_mapping(example["machine_binding"])
    assert result.revision == example["revision"]
    assert result.locations[0].source_node_id == "move_above_pick"
    assert result.image_crc32


def test_compiler_revalidates_directly_constructed_typed_models(example):
    typed = validate_project(example).typed
    invalid = replace(typed, revision=0)
    with pytest.raises(ProgramValidationError, match="revision"):
        compile_project(invalid)


def test_mapping_conversion_returns_fresh_json_containers(example):
    typed = validate_project(example).typed
    first = typed.to_mapping()
    second = typed.to_mapping()
    first["points"][0]["pose_mm"]["x"] = 999
    assert second["points"][0]["pose_mm"]["x"] != 999


def test_source_mapping_and_wire_image_are_not_mutated_by_conversion(example):
    before = copy.deepcopy(example)
    typed = validate_project(example).typed
    compile_project(typed)
    assert example == before


def test_from_mapping_accepts_integer_coordinates_without_changing_wire_image(example):
    example["points"][0]["pose_mm"]["x"] = -160

    typed = TypedProgramDocument.from_mapping(example)

    assert typed.points[0].pose_mm.x == -160.0
    assert compile_project(typed).image == compile_project(example).image


@pytest.mark.parametrize(
    ("path", "malformed_value", "field_name"),
    [
        (("revision",), 1.5, "revision"),
        (("simulation_only",), "false", "simulation_only"),
        (("blocks", 0, "children", 2, "enabled"), "false", "enabled"),
        (("points", 0, "pose_mm", "x"), True, "pose_mm.x"),
        (("blocks", 0, "children", 1, "z_mm"), "-20.0", "z_mm"),
        (("points", 0, "pose_mm", "x"), 9_007_199_254_740_993, "pose_mm.x"),
        (("tools", 0, "do_channel"), 1.5, "do_channel"),
        (("points", 0, "provenance", "actual_counts"), [1, 2.5, 3], "actual_counts"),
    ],
)
def test_from_mapping_rejects_values_that_would_be_changed_by_coercion(
    example, path, malformed_value, field_name
):
    malformed = copy.deepcopy(example)
    target = malformed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = malformed_value

    with pytest.raises(ValueError, match=field_name):
        TypedProgramDocument.from_mapping(malformed)
