from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from scara_studio.compiler import compile_project
from scara_studio.domain import (
    ProgramValidationError,
    uses_count_backend,
    validate_execution_mode,
    validate_project,
)
from scara_studio.models import TypedProgramDocument


def recipe():
    root = Path(__file__).resolve().parents[3]
    value = json.loads((root / 'docs/scara_visual_programming/examples/pick_place.simulation.json').read_text())
    value.update(execution_mode='codesys', codesys_execution='encoder_counts', simulation_only=False,
                 machine_binding=None, sequence_loop_count=0)
    value['points'] = []
    value['tools'] = []
    value['blocks'] = [{'id': 'delay1', 'type': 'wait_time', 'duration_ms': 100}]
    return value


def test_count_profile_is_explicit_and_round_trips_without_binding():
    value = recipe()
    validated = validate_project(value)
    assert uses_count_backend(validated)
    assert uses_count_backend(validated.typed)
    assert validated.typed.to_mapping() == value
    assert validate_execution_mode(validated) == []


def test_legacy_codesys_is_not_silently_migrated_to_counts():
    value = recipe()
    del value['codesys_execution']
    value['simulation_only'] = True
    assert not uses_count_backend(value)
    assert any('continuous' in error for error in validate_execution_mode(value))


def test_count_profile_cannot_be_uploaded_as_cartesian_even_for_only_delay():
    with pytest.raises(ValueError, match='Cartesian compiler'):
        compile_project(recipe())


def test_count_profile_never_interprets_pose_millimetres_as_encoder_counts():
    value = recipe()
    value['blocks'] = [{'id': 'move1', 'type': 'move_z', 'z_mm': 10,
                        'speed_rpm': 50, 'acceleration': 10, 'timeout_ms': 8000}]
    validated = validate_project(value)
    assert any('cannot execute move_z' in error for error in validate_execution_mode(validated))


def test_codesys_only_profile_is_rejected_in_direct_mode():
    value = copy.deepcopy(recipe())
    value['execution_mode'] = 'direct_psoc'
    with pytest.raises(ProgramValidationError, match='requires CODESYS'):
        validate_project(value)
    with pytest.raises(ValueError, match='CODESYS mode'):
        TypedProgramDocument.from_mapping(value)
