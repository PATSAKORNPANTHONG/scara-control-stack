import copy
import json
from pathlib import Path

import pytest

from scara_studio.compiler import OP_END, OP_WAIT_MS, compile_project
from scara_studio.domain import validate_execution_mode


EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _wait_program(count: int | None = None) -> dict:
    program = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    program["blocks"] = [{"id": "delay", "type": "wait_time", "duration_ms": 25}]
    if count is not None:
        program["sequence_loop_count"] = count
    return program


def test_codesys_accepts_finite_sequence_loop_counts():
    for count in (1, 2, 1000):
        assert validate_execution_mode(_wait_program(count)) == []


def test_finite_sequence_loop_unrolls_full_program_and_tracks_cycle_source():
    result = compile_project(_wait_program(3))

    assert result.instruction_count == 4
    assert [instruction.opcode for instruction in result.instructions] == [
        OP_WAIT_MS, OP_WAIT_MS, OP_WAIT_MS, OP_END,
    ]
    assert [location.source_node_id for location in result.locations[:-1]] == [
        "delay", "delay", "delay",
    ]
    assert [location.repeat_path for location in result.locations[:-1]] == [
        (("__sequence_loop__", 1),),
        (("__sequence_loop__", 2),),
        (("__sequence_loop__", 3),),
    ]
    assert all(location.source_node_id != "__sequence_loop__" for location in result.locations)


def test_sequence_loop_outer_iteration_composes_with_nested_for_loop():
    program = _wait_program(3)
    program["blocks"] = [{
        "id": "for_loop",
        "type": "repeat",
        "count": 2,
        "children": [{"id": "delay", "type": "wait_time", "duration_ms": 25}],
    }]

    result = compile_project(program)
    wait_locations = result.locations[:-1]

    assert result.instruction_count == 7
    assert [location.repeat_path for location in wait_locations] == [
        (("__sequence_loop__", cycle), ("for_loop", repeat))
        for cycle in range(1, 4)
        for repeat in range(1, 3)
    ]


def test_sequence_loop_count_one_preserves_legacy_compilation_and_locations():
    legacy = _wait_program()
    explicit_one = copy.deepcopy(legacy)
    explicit_one["sequence_loop_count"] = 1

    legacy_result = compile_project(legacy)
    explicit_result = compile_project(explicit_one)

    assert explicit_result.image == legacy_result.image
    assert explicit_result.locations == legacy_result.locations
    assert explicit_result.locations[0].repeat_path == ()


def test_codesys_rejects_continuous_sequence_loop_explicitly():
    program = _wait_program(0)

    assert any("continuous sequence loop" in error for error in validate_execution_mode(program))
    with pytest.raises(ValueError, match="continuous sequence loop"):
        compile_project(program)


def test_finite_sequence_loop_still_obeys_instruction_image_capacity():
    with pytest.raises(ValueError, match="exceeds 256 instructions"):
        compile_project(_wait_program(256))
