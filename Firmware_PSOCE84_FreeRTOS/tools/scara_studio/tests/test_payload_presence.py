from __future__ import annotations

import json
from pathlib import Path

import pytest

from scara_studio.domain import validate_project
from scara_studio.sfc.contract import SFCChart, dumps_chart, loads_chart
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from scara_studio.ui.sequence_editor import PropertyDialog


EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _release_group() -> dict[str, object]:
    return {
        "id": "release",
        "type": "set_do_group",
        "channels": [3, 4],
        "value": False,
        "timeout_ms": 2000,
        "marks_no_payload": True,
    }


def test_group_release_marker_round_trips_in_sequence_document():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["simulation_only"] = True
    document["machine_binding"] = None
    document["execution_mode"] = "direct_psoc"
    document["blocks"] = [_release_group()]

    typed = validate_project(document).typed

    assert typed.blocks[0].marks_no_payload is True
    assert typed.to_mapping() == document


def test_group_release_marker_round_trips_in_sfc_contract():
    chart = SFCChart.from_mapping({
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "releaseChart",
        "name": "Release",
        "revision": 1,
        "execution_owner": "studio_hosted",
        "initial_step_id": "step1",
        "points": [],
        "tools": [],
        "steps": [{
            "id": "step1",
            "name": "Release",
            "entry_actions": [_release_group()],
            "step_timeout_ms": 10000,
        }],
        "transitions": [],
    })

    restored = loads_chart(dumps_chart(chart))

    assert restored.steps[0].entry_actions[0].marks_no_payload is True


def test_plc_owned_sfc_rejects_unhandled_logical_release_marker():
    chart = SFCChart.from_mapping({
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "releaseChart",
        "name": "Release",
        "revision": 1,
        "execution_owner": "studio_hosted",
        "initial_step_id": "step1",
        "points": [],
        "tools": [],
        "steps": [{
            "id": "step1",
            "name": "Release",
            "entry_actions": [_release_group()],
            "step_timeout_ms": 10000,
        }],
        "transitions": [],
    })
    mapping = json.loads(dumps_chart(chart))
    mapping["execution_owner"] = "plc"

    with pytest.raises(ValueError, match="Studio-hosted SFC"):
        SFCChart.from_mapping(mapping)


def test_group_release_checkbox_is_explicit_and_persists(qtbot):
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["simulation_only"] = True
    node = _release_group()
    node.pop("marks_no_payload")
    dialog = PropertyDialog(node, document)
    qtbot.addWidget(dialog)

    checkbox = dialog.fields["_marks_no_payload_enabled"]
    assert not checkbox.isChecked()
    checkbox.setChecked(True)
    dialog.apply()

    assert dialog.node["marks_no_payload"] is True


def test_payload_presence_label_starts_unknown_and_disconnect_resets_it(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    try:
        assert "Unknown" in panel.payload_presence_label.text()

        panel._sequence_runner._set_payload_presence("present")
        assert "Present" in panel.payload_presence_label.text()

        panel._sequence_runner.on_transport_ending()
        assert "Unknown" in panel.payload_presence_label.text()
    finally:
        panel.shutdown()
