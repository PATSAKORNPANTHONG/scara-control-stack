from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog

from scara_studio.domain import ProgramValidationError, validate_project
from scara_studio.models import MoveXYZCountsNode
from scara_studio.sfc.contract import dumps_chart, loads_chart
from scara_studio.ui.sequence_editor import PropertyDialog, SequenceEditor
from scara_studio.ui.sfc_editor import SFCEditor


STUDIO_ROOT = Path(__file__).resolve().parents[1]
PROGRAM_EXAMPLE = (
    STUDIO_ROOT.parent.parent
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)
SFC_EXAMPLE = STUDIO_ROOT / "src" / "scara_studio" / "data" / "examples" / "sfc_pick_place.json"


def _program(mode: str) -> dict:
    value = json.loads(PROGRAM_EXAMPLE.read_text(encoding="utf-8"))
    value["execution_mode"] = mode
    if mode == "codesys":
        value["codesys_execution"] = "encoder_counts"
    else:
        value.pop("codesys_execution", None)
    value["simulation_only"] = True
    for index, point in enumerate(value["points"]):
        point["encoder_counts"] = [101 + index, -202 - index, 303 + index]
    value["blocks"].append({
        "id": "moveXYZ",
        "type": "move_xyz_counts",
        "point_id": value["points"][0]["id"],
        "speed_rpm": 250,
        "acceleration": 80,
        "timeout_ms": 60000,
    })
    return value


@pytest.mark.parametrize("mode", ["direct_psoc", "codesys"])
def test_sequence_editor_exposes_and_edits_xyz_counts_for_count_backends(qtbot, mode):
    editor = SequenceEditor(_program(mode))
    qtbot.addWidget(editor)

    palette_kinds = {
        editor.palette.item(index).data(Qt.ItemDataRole.UserRole)
        for index in range(editor.palette.count())
    }
    assert "move_xyz_counts" in palette_kinds

    node = editor._new_node("move_xyz_counts")
    assert node == {
        "id": node["id"],
        "type": "move_xyz_counts",
        "point_id": editor.document["points"][0]["id"],
        "speed_rpm": 300,
        "acceleration": 100,
        "timeout_ms": 60000,
    }
    summary = editor._summary(node)
    assert "J1 101" in summary
    assert "J2 -202" in summary
    assert "J3 303" in summary

    dialog = PropertyDialog(node, editor.document, language="en")
    qtbot.addWidget(dialog)
    assert "XYZ" in dialog.windowTitle()
    point_picker = dialog.fields["point_id"]
    assert "J1 101" in point_picker.currentText()
    assert "J2 -202" in point_picker.currentText()
    assert "J3 303" in point_picker.currentText()


def test_legacy_codesys_keeps_xy_z_cartesian_aliases_and_requires_counts_for_xyz(qtbot):
    document = json.loads(PROGRAM_EXAMPLE.read_text(encoding="utf-8"))
    document["execution_mode"] = "codesys"
    document.pop("codesys_execution", None)
    document["simulation_only"] = True
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    assert editor._new_node("move_xy_counts")["type"] == "move_point"
    assert editor._new_node("move_z_counts")["type"] == "move_z"
    assert editor._new_node("move_xyz_counts") is None
    assert "encoder-count" in editor.validation.text()


def test_move_xyz_counts_validates_and_round_trips_as_typed_program_action():
    document = _program("direct_psoc")

    typed = validate_project(document).typed

    assert isinstance(typed.blocks[-1], MoveXYZCountsNode)
    assert typed.blocks[-1].type == "move_xyz_counts"
    assert typed.blocks[-1].point_id == document["points"][0]["id"]
    assert typed.to_mapping() == document


def test_move_xyz_counts_rejects_missing_or_out_of_range_taught_counts():
    document = _program("direct_psoc")
    document["points"][0]["encoder_counts"] = [101, -202]
    with pytest.raises(ProgramValidationError):
        validate_project(document)

    document = _program("direct_psoc")
    document["points"][0]["encoder_counts"] = [101, -202, 2**31]
    with pytest.raises(ProgramValidationError):
        validate_project(document)


def test_move_xyz_counts_sfc_action_round_trips_with_all_point_counts():
    chart_data = json.loads(SFC_EXAMPLE.read_text(encoding="utf-8"))
    point = chart_data["points"][0]
    point["encoder_counts"] = [-111, 222, -333]
    chart_data["steps"][0]["entry_actions"] = [{
        "id": "xyzCounts",
        "type": "move_xyz_counts",
        "point_id": point["id"],
        "speed_rpm": 200,
        "acceleration": 80,
        "timeout_ms": 5000,
    }]

    chart = loads_chart(json.dumps(chart_data))
    round_tripped = loads_chart(dumps_chart(chart))

    assert round_tripped.steps[0].entry_actions[0].type == "move_xyz_counts"
    assert round_tripped.to_mapping() == chart_data


def test_empty_sfc_step_opens_an_enabled_action_editor_and_accepts_xyz_counts(
    qtbot, monkeypatch
):
    chart_data = json.loads(SFC_EXAMPLE.read_text(encoding="utf-8"))
    chart_data["steps"][0]["entry_actions"] = []
    chart = loads_chart(json.dumps(chart_data))
    editor = SFCEditor(chart)
    qtbot.addWidget(editor)

    def accept_with_xyz_action(dialog):
        empty_actions = dialog.findChild(QCheckBox)
        sequence_editor = dialog.findChild(SequenceEditor)
        assert empty_actions is not None and not empty_actions.isChecked()
        assert sequence_editor is not None and sequence_editor.isEnabled()
        sequence_editor._insert_type("move_xyz_counts", None, 0)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", accept_with_xyz_action)
    editor._edit_step_actions(chart.initial_step_id)

    step = next(step for step in editor.chart().steps if step.id == chart.initial_step_id)
    assert [action.type for action in step.entry_actions] == ["move_xyz_counts"]
