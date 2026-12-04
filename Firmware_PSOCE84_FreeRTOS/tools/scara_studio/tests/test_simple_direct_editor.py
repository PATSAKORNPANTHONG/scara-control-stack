from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QComboBox, QDialog, QMessageBox

from scara_studio.domain import validate_execution_mode, validate_project
from scara_studio.persistence import load_project, save_project
from scara_studio.ui.sequence_editor import (
    NamedOutputsDialog,
    PointLibraryDialog,
    PropertyDialog,
    SequenceEditor,
)

EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _direct_document():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["execution_mode"] = "direct_psoc"
    document["simulation_only"] = True
    for index, point in enumerate(document["points"]):
        point["encoder_counts"] = [100 + index, -200 - index, 300 + index]
    return document


def _palette_kinds(editor):
    from PySide6.QtCore import Qt

    return [
        editor.palette.item(index).data(Qt.ItemDataRole.UserRole)
        for index in range(editor.palette.count())
    ]


def test_direct_palette_is_simple_and_mode_switch_preserves_legacy_blocks(qtbot):
    document = _direct_document()
    original_blocks = json.loads(json.dumps(document["blocks"]))
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    assert editor.sequence_loop_spin.value() == 1
    assert (editor.sequence_loop_spin.minimum(), editor.sequence_loop_spin.maximum()) == (0, 1000)
    assert _palette_kinds(editor) == [
        "set_do_on",
        "set_do_off",
        "move_xy_counts",
        "move_z_counts",
        "move_xyz_counts",
        "wait_time",
        "repeat",
        "sequence_loop",
    ]
    assert editor.sequence_heading.text() == "SEQUENCE · Reorder / nest For Loops"
    assert editor.points_heading.text() == "TAUGHT POINTS · Encoder counts"
    assert editor.direct_physical_checkbox.text() == (
        "Allow physical Direct Sequence (DO + encoder-count moves)"
    )
    assert editor.document["blocks"] == original_blocks

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("codesys"))
    assert _palette_kinds(editor) == [
        "set_do_on", "set_do_off", "move_xy_counts", "move_z_counts", "move_xyz_counts",
        "wait_time", "repeat", "sequence_loop",
    ]
    assert editor.direct_physical_checkbox.isHidden()
    assert editor.document["blocks"] == original_blocks


def test_direct_do_group_names_loop_and_json_round_trip_are_undoable(
    qtbot, monkeypatch, tmp_path
):
    editor = SequenceEditor(_direct_document())
    qtbot.addWidget(editor)

    editor._insert_type("set_do_on", None, 0)
    node = editor.document["blocks"][0]
    assert node["type"] == "set_do_group"
    assert node["channels"] == [1]
    assert node["value"] is True
    off_node = editor._new_node("set_do_off")
    assert off_node["type"] == "set_do_group" and off_node["value"] is False

    dialog = PropertyDialog(node, editor.document)
    assert set(dialog.channel_checks) == set(range(1, 17))
    assert dialog.damage_note.text() == ""
    dialog.channel_checks[1].setChecked(True)
    dialog.channel_checks[2].setChecked(True)
    dialog.apply()
    editor._changed()
    assert editor.document["blocks"][0]["channels"] == [1, 2]

    def accept_named_outputs(dialog):
        dialog.fields[1].setText("Motor 1")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(NamedOutputsDialog, "exec", accept_named_outputs)
    names_dialog = NamedOutputsDialog({}, language="en")
    assert names_dialog.fields[1].maxLength() == 80
    editor._edit_do_names()
    editor.sequence_loop_spin.setValue(0)

    assert editor.document["do_names"] == {"1": "Motor 1"}
    assert "Motor 1" in editor._summary(editor.document["blocks"][0])
    assert editor.document["sequence_loop_count"] == 0
    assert editor.sequence_loop_spin.value() == 0
    assert editor.sequence_loop_spin.lineEdit().text() == editor.sequence_loop_spin.specialValueText()

    path = tmp_path / "direct.scara.json"
    save_project(path, editor.document)
    reopened = SequenceEditor(load_project(path).data)
    qtbot.addWidget(reopened)
    assert reopened.document["do_names"] == {"1": "Motor 1"}
    assert reopened.document["sequence_loop_count"] == 0

    editor.undo_stack.undo()
    assert editor.document.get("sequence_loop_count", 1) == 1
    editor.undo_stack.undo()
    assert "do_names" not in editor.document


@pytest.mark.parametrize("execution_mode", ("direct_psoc", "codesys"))
def test_output_display_defaults_are_presentation_only_and_project_aliases_win(
    qtbot, execution_mode
):
    document = _direct_document()
    document["execution_mode"] = execution_mode
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    node = {
        "id": "display-defaults",
        "type": "set_do_group",
        "channels": [1],
        "value": True,
        "timeout_ms": 2000,
    }

    dialog = PropertyDialog(node, editor.document)
    assert dialog.channel_checks[1].accessibleName() == "DO1 · Conveyor"
    assert dialog.channel_checks[2].accessibleName() == "DO2 · Vacuum pump"
    assert dialog.channel_checks[3].accessibleName() == "DO3 · Sucking solenoid"
    assert "DO1 · Conveyor" in editor._summary(node)
    assert "do_names" not in editor.document

    editor.document["do_names"] = {"1": "Infeed belt", "3": "Custom solenoid"}
    custom_node = {**node, "channels": [1, 2, 3, 4]}
    custom_dialog = PropertyDialog(custom_node, editor.document)
    assert custom_dialog.channel_checks[1].accessibleName() == "DO1 · Infeed belt"
    assert custom_dialog.channel_checks[2].accessibleName() == "DO2 · Vacuum pump"
    assert custom_dialog.channel_checks[3].accessibleName() == "DO3 · Custom solenoid"
    assert custom_dialog.channel_checks[4].accessibleName() == "DO4 · Release solenoid"
    assert editor.document["do_names"] == {"1": "Infeed belt", "3": "Custom solenoid"}

    single = {"id": "single-output", "type": "set_do", "channel": 3,
              "value": True, "timeout_ms": 2000}
    single_dialog = PropertyDialog(single, editor.document)
    channel_combo = next(combo for combo in single_dialog.findChildren(QComboBox)
                         if combo.currentData() == 3)
    assert channel_combo.currentText() == "DO3 · Custom solenoid"
    assert "DO3 · Custom solenoid" in editor._summary(single)


def test_direct_motion_points_and_starter_sequence_use_encoder_counts(qtbot, monkeypatch):
    editor = SequenceEditor(_direct_document())
    qtbot.addWidget(editor)

    assert editor.point_palette.count() == len(editor.document["points"])
    assert "counts" in editor.point_palette.item(0).text()
    assert "mm" not in editor.point_palette.item(0).text()

    point = editor.document["points"][0]
    move = editor._new_node("move_xy_counts")
    assert move["point_id"] == point["id"]
    assert "123" not in editor._summary(move)
    assert "counts" in editor._summary(move)
    assert "mm" not in editor._summary(move)
    editor._insert_point(point["id"], None, 0)
    assert editor.document["blocks"][0]["type"] == "move_xy_counts"
    assert "J1 100 · J2 -200 counts" in editor._summary(editor.document["blocks"][0])
    xy_dialog = PropertyDialog(move, editor.document)
    assert "J1 100 · J2 -200 · J3 300 counts" in xy_dialog.fields["point_id"].currentText()
    z_move = editor._new_node("move_z_counts")
    assert "J3 300 counts" in editor._summary(z_move)
    assert "mm" not in editor._summary(z_move)

    original = json.loads(json.dumps(editor.document))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Cancel,
    )
    editor.new_direct_button.click()
    assert editor.document == original

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    editor.new_direct_button.click()
    assert editor.document["execution_mode"] == "direct_psoc"
    assert editor.document["sequence_loop_count"] == 1
    assert editor.document["tools"] == []
    assert editor.document["points"] == []
    repeat = editor.document["blocks"][0]
    assert repeat["type"] == "repeat" and repeat["count"] == 3
    assert [node["type"] for node in repeat["children"]] == [
        "set_do_group",
        "wait_time",
        "set_do_group",
    ]
    assert repeat["children"][0]["channels"] == [1]
    assert repeat["children"][0]["value"] is True
    assert repeat["children"][1]["duration_ms"] == 500
    assert repeat["children"][2]["channels"] == [1]
    assert repeat["children"][2]["value"] is False
    assert editor.document["simulation_only"] is True
    validate_project(editor.document)
    assert any("simulation-only" in error for error in validate_execution_mode(editor.document))

    editor.undo_stack.undo()
    assert editor.document["points"]


def test_count_only_teach_point_survives_direct_to_codesys_count_switch(qtbot):
    document = _direct_document()
    document["blocks"] = []
    point = document["points"][0]
    point.pop("pose_mm")
    original_counts = list(point["encoder_counts"])
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    assert editor.point_palette.item(0).text().endswith("J3 300 counts")
    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("codesys"))

    count_item = editor.point_palette.item(0)
    assert editor.document["codesys_execution"] == "encoder_counts"
    assert count_item.text().endswith("J1 100 · J2 -200 · J3 300 counts")
    from PySide6.QtCore import Qt

    assert count_item.flags() & Qt.ItemFlag.ItemIsDragEnabled
    editor._insert_point(point["id"], None, 0)
    assert editor.document["blocks"][0]["type"] == "move_xy_counts"
    assert editor.document["blocks"][0]["point_id"] == point["id"]

    dialog = PointLibraryDialog(editor.document["points"], [], language="en")
    assert not dialog.count_point_note.isHidden()
    assert all(not coordinate.isEnabled() for coordinate in (dialog.x, dialog.y, dialog.z))
    dialog.name.setText("Teach only")
    dialog._accept()
    assert "pose_mm" not in dialog.points[0]
    assert dialog.points[0]["encoder_counts"] == original_counts

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("direct_psoc"))
    assert "codesys_execution" not in editor.document
    assert editor.point_palette.item(0).text().endswith("J1 100 · J2 -200 · J3 300 counts")
    assert "pose_mm" not in editor.document["points"][0]
    assert editor.document["points"][0]["encoder_counts"] == original_counts


def test_direct_editor_labels_relocalize_in_thai(qtbot):
    editor = SequenceEditor(_direct_document())
    qtbot.addWidget(editor)

    editor.set_language("th")

    assert editor.new_direct_button.text() == "สร้างลำดับ DO โดยตรงใหม่"
    assert editor.sequence_loop_note.text() == "0 = ทำซ้ำจนกว่าจะกดหยุด"
    assert "จำนวน Encoder" in editor.direct_physical_checkbox.text()
