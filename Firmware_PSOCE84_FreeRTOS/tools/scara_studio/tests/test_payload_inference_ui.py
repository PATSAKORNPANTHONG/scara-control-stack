from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from scara_studio.domain import validate_execution_mode, validate_project
from scara_studio.sfc.contract import SFCChart
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from scara_studio.ui.sequence_editor import PropertyDialog

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


@pytest.fixture
def example() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _direct_move_z(example: dict, *, estimate: object = None) -> dict:
    document = copy.deepcopy(example)
    document["execution_mode"] = "direct_psoc"
    document["points"] = [{
        "id": "lift_point",
        "name": "Lift point",
        "encoder_counts": [100, 200, 300],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }]
    block = {
        "id": "lift",
        "type": "move_z_counts",
        "point_id": "lift_point",
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 5000,
    }
    if estimate is not None:
        block["payload_estimate"] = estimate
    document["blocks"] = [block]
    return document


def _sfc_mapping(estimate: object = None) -> dict:
    action = {
        "id": "lift",
        "type": "move_z_counts",
        "point_id": "lift_point",
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 5000,
    }
    if estimate is not None:
        action["payload_estimate"] = estimate
    return {
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "chart1",
        "name": "Lift chart",
        "revision": 1,
        "execution_owner": "studio_hosted",
        "initial_step_id": "step1",
        "points": [{
            "id": "lift_point",
            "name": "Lift point",
            "encoder_counts": [100, 200, 300],
            "provenance": {"source": "manual", "calibration_fingerprint": None},
        }],
        "tools": [],
        "steps": [{
            "id": "step1",
            "name": "Lift",
            "entry_actions": [action],
            "step_timeout_ms": 600000,
        }],
        "transitions": [],
    }


def test_program_model_round_trips_optional_estimate_without_changing_legacy(example):
    legacy = validate_project(_direct_move_z(example)).typed
    assert legacy.to_mapping() == _direct_move_z(example)
    assert legacy.blocks[0].payload_estimate is None

    enabled_source = _direct_move_z(example, estimate=True)
    enabled = validate_project(enabled_source).typed
    assert enabled.blocks[0].payload_estimate is True
    assert enabled.to_mapping() == enabled_source

    disabled_source = _direct_move_z(example, estimate=False)
    disabled = validate_project(disabled_source).typed
    assert disabled.blocks[0].payload_estimate is False
    assert disabled.to_mapping() == disabled_source


def test_estimate_property_requires_a_json_boolean(example):
    with pytest.raises(ValueError):
        validate_project(_direct_move_z(example, estimate=1))

    unsupported = _direct_move_z(example)
    unsupported["blocks"][0]["type"] = "move_xy_counts"
    unsupported["blocks"][0]["payload_estimate"] = True
    with pytest.raises(ValueError):
        validate_project(unsupported)


def test_sfc_entry_action_round_trips_estimate_and_rejects_non_boolean():
    chart = SFCChart.from_mapping(_sfc_mapping(True))
    action = chart.steps[0].entry_actions[0]
    assert action.payload_estimate is True
    assert chart.to_mapping() == _sfc_mapping(True)

    legacy_mapping = _sfc_mapping()
    legacy_chart = SFCChart.from_mapping(legacy_mapping)
    assert legacy_chart.to_mapping() == legacy_mapping
    assert legacy_chart.steps[0].entry_actions[0].payload_estimate is None

    with pytest.raises(ValueError):
        SFCChart.from_mapping(_sfc_mapping(1))


def test_estimate_property_is_direct_move_z_only_and_independent_of_capture(example, qtbot):
    direct_document = _direct_move_z(example)
    dialog = PropertyDialog(direct_document["blocks"][0], direct_document)
    qtbot.addWidget(dialog)

    checkbox = dialog.payload_estimate_enabled
    assert checkbox.text() == "Weight estimate (J3 lift)"
    help_text = dialog.payload_estimate_help.text()
    assert "current" in help_text.lower()
    assert "v3: 55 samples at 50 Hz" in help_text
    assert "v2: 75 at 50 Hz" in help_text
    assert "v1: 150 at 100 Hz" in help_text
    checkbox.setChecked(True)
    dialog.apply()
    assert direct_document["blocks"][0]["payload_estimate"] is True
    assert "payload_capture" not in direct_document["blocks"][0]

    captured_node = copy.deepcopy(direct_document["blocks"][0])
    captured_node["payload_capture"] = {"mass_g": 18.125, "mass_known": True}
    capture_dialog = PropertyDialog(captured_node, direct_document)
    qtbot.addWidget(capture_dialog)
    capture_dialog.payload_estimate_enabled.setChecked(True)
    capture_dialog.apply()
    assert captured_node["payload_estimate"] is True
    assert captured_node["payload_capture"] == {"mass_g": 18.125, "mass_known": True}

    xy_node = {
        "id": "xy",
        "type": "move_xy_counts",
        "point_id": "lift_point",
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 5000,
    }
    xy_dialog = PropertyDialog(xy_node, direct_document)
    qtbot.addWidget(xy_dialog)
    assert not hasattr(xy_dialog, "payload_estimate_enabled")

    codesys_document = dict(direct_document, execution_mode="codesys")
    codesys_dialog = PropertyDialog(direct_document["blocks"][0], codesys_document)
    qtbot.addWidget(codesys_dialog)
    assert not hasattr(codesys_dialog, "payload_estimate_enabled")

    codesys_count_document = dict(codesys_document, codesys_execution="encoder_counts")
    codesys_count_dialog = PropertyDialog(
        direct_document["blocks"][0], codesys_count_document
    )
    qtbot.addWidget(codesys_count_dialog)
    assert hasattr(codesys_count_dialog, "payload_estimate_enabled")


def test_payload_estimate_help_describes_both_sampling_profiles_in_thai(example, qtbot):
    direct_document = _direct_move_z(example)
    dialog = PropertyDialog(
        direct_document["blocks"][0], direct_document, language="th"
    )
    qtbot.addWidget(dialog)

    help_text = dialog.payload_estimate_help.text()
    assert "75 ตัวอย่างที่ 50 Hz" in help_text
    assert "150 ตัวอย่างที่ 100 Hz" in help_text


def test_codesys_admission_rejects_estimate_explicitly(example):
    direct = _direct_move_z(example, estimate=True)
    direct["execution_mode"] = "codesys"
    errors = validate_execution_mode(direct, mode="codesys")
    assert any("CODESYS" in error and "weight estimate" in error.lower() for error in errors)

    count_mode = _direct_move_z(example, estimate=True)
    count_mode["execution_mode"] = "codesys"
    count_mode["codesys_execution"] = "encoder_counts"
    errors = validate_execution_mode(count_mode, mode="codesys")
    assert any("CODESYS" in error and "weight estimate" in error.lower() for error in errors)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (None, "unavailable"),
        (SimpleNamespace(state=0, valid=False, mass_g=None), "No estimate requested"),
        (SimpleNamespace(state=1, valid=False, mass_g=None), "Estimating"),
        (SimpleNamespace(state=2, valid=False, mass_g=None), "confirming"),
        (SimpleNamespace(state=4, valid=False, mass_g=None), "was aborted"),
        (SimpleNamespace(state=5, valid=False, mass_g=None), "could not be completed"),
    ],
)
def test_direct_panel_shows_non_valid_estimate_states_without_a_mass(qtbot, result, expected):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))

    assert expected.lower() in panel.payload_estimate_label.text().lower()
    assert re.search(r"-?\d+(?:\.\d+)?\s*g\b", panel.payload_estimate_label.text()) is None
    assert not panel.payload_estimate_details_label.text()
    panel.shutdown()


def test_direct_panel_retains_last_valid_estimate_until_disconnect(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    result = SimpleNamespace(
        state=3,
        valid=True,
        mass_g=-0.025,
        model_version=1,
        trial_id=8,
        session_id=14,
    )
    snapshot = SimpleNamespace(payload_inference=result)
    panel._render_payload_estimate(snapshot)
    assert "-0.025 g" in panel.payload_estimate_label.text()
    assert "model 1" in panel.payload_estimate_details_label.text().lower()
    assert "session 14" in panel.payload_estimate_details_label.text().lower()

    panel._render_payload_estimate(SimpleNamespace(payload_inference=None))
    assert "Last completed estimate: -0.025 g" in panel.payload_estimate_label.text()

    panel._set_connected_ui(False)
    panel._render_payload_estimate(snapshot)
    assert "-0.025 g" not in panel.payload_estimate_label.text()
    panel._set_connected_ui(True)
    panel._render_payload_estimate(None)
    assert "-0.025 g" not in panel.payload_estimate_label.text()
    panel.shutdown()


def test_direct_panel_does_not_show_invalid_result_mass(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    invalid = SimpleNamespace(
        state=3,
        valid=False,
        mass_g=12.345,
        model_version=1,
        trial_id=9,
        session_id=15,
    )
    panel._render_payload_estimate(SimpleNamespace(payload_inference=invalid))
    assert "12.345" not in panel.payload_estimate_label.text()
    assert "unavailable" in panel.payload_estimate_label.text().lower()
    panel.shutdown()


def test_new_inference_tag_labels_previous_grams_as_history(qtbot, monkeypatch):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    previous = SimpleNamespace(
        state=3,
        valid=True,
        mass_g=12.345,
        model_version=1,
        trial_id=9,
        session_id=15,
        producer_boot=4,
        tag_revision=7,
    )
    panel._last_snapshot = SimpleNamespace(payload_inference=previous)
    panel._render_payload_estimate(panel._last_snapshot)
    assert "12.345 g" in panel.payload_estimate_label.text()

    panel._worker = SimpleNamespace(queue_action=lambda *args, **kwargs: True)
    monkeypatch.setattr(panel, "_worker_transport_connected", lambda _worker: True)
    tag_words = [0] * 12
    tag_words[7] = 0x0006  # capture-next-J3 plus inference request
    assert panel._queue_sequence_action(
        "write_payload_tag", tuple(tag_words), token="inference-tag"
    )
    assert "waiting for the j3 lift" in panel.payload_estimate_label.text().lower()
    assert "Last completed estimate: 12.345 g" in panel.payload_estimate_label.text()

    panel._render_payload_estimate(panel._last_snapshot)
    assert "Last completed estimate: 12.345 g" in panel.payload_estimate_label.text()

    current = SimpleNamespace(
        state=1,
        valid=False,
        mass_g=None,
        model_version=1,
        trial_id=10,
        session_id=15,
        producer_boot=4,
        tag_revision=8,
    )
    panel._render_payload_estimate(SimpleNamespace(payload_inference=current))
    assert "estimating" in panel.payload_estimate_label.text().lower()
    panel._worker = None
    panel.shutdown()
