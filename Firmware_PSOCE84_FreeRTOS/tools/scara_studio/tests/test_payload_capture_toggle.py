from __future__ import annotations

import json
from pathlib import Path

from scara_studio.persistence import load_project, save_project
from scara_studio.ui.sequence_editor import SequenceEditor


EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _document_with_payload_options():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["execution_mode"] = "direct_psoc"
    document["simulation_only"] = True
    for index, point in enumerate(document["points"]):
        point["encoder_counts"] = [100 + index, -200 - index, 300 + index]

    point_id = document["points"][0]["id"]
    document["blocks"] = [
        {
            "id": "move-z-payload-options",
            "type": "move_z_counts",
            "point_id": point_id,
            "speed_rpm": 200,
            "acceleration": 40,
            "timeout_ms": 30000,
            "payload_capture": {"mass_g": 125.0, "mass_known": True},
            "payload_estimate": True,
        },
        {"id": "wait-after-move", "type": "wait_time", "duration_ms": 100},
    ]
    return document


def test_capture_can_be_disabled_independently_of_estimate_through_apply_and_reload(
    qtbot, tmp_path
):
    editor = SequenceEditor(_document_with_payload_options())
    qtbot.addWidget(editor)

    first_block = editor.tree.topLevelItem(0)
    editor.tree.setCurrentItem(first_block)
    inspector = editor.inspector
    assert inspector._dialog is not None
    assert inspector._dialog.payload_capture_enabled.isChecked()
    assert inspector._dialog.payload_estimate_enabled.isChecked()

    inspector._dialog.payload_capture_enabled.click()
    inspector.apply_button.click()

    updated = editor.document["blocks"][0]
    assert "payload_capture" not in updated
    assert updated["payload_estimate"] is True

    editor.tree.setCurrentItem(editor.tree.topLevelItem(1))
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))
    assert inspector._dialog is not None
    assert not inspector._dialog.payload_capture_enabled.isChecked()
    assert inspector._dialog.payload_estimate_enabled.isChecked()

    path = tmp_path / "estimate-only.scara.json"
    save_project(path, editor.document)
    reopened = load_project(path).data
    saved_node = reopened["blocks"][0]
    assert "payload_capture" not in saved_node
    assert saved_node["payload_estimate"] is True


def test_estimate_can_be_disabled_while_capture_is_independently_toggled(qtbot):
    editor = SequenceEditor(_document_with_payload_options())
    qtbot.addWidget(editor)

    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))
    inspector = editor.inspector
    assert inspector._dialog is not None
    inspector._dialog.payload_estimate_enabled.click()
    inspector.apply_button.click()

    updated = editor.document["blocks"][0]
    assert "payload_estimate" not in updated
    assert updated["payload_capture"] == {"mass_g": 125.0, "mass_known": True}

    inspector._dialog.payload_capture_enabled.click()
    inspector.apply_button.click()
    updated = editor.document["blocks"][0]
    assert "payload_estimate" not in updated
    assert "payload_capture" not in updated

    editor.tree.setCurrentItem(editor.tree.topLevelItem(1))
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))
    assert not inspector._dialog.payload_estimate_enabled.isChecked()
    assert not inspector._dialog.payload_capture_enabled.isChecked()

    inspector._dialog.payload_capture_enabled.click()
    inspector.apply_button.click()
    updated = editor.document["blocks"][0]
    assert "payload_estimate" not in updated
    assert updated["payload_capture"] == {"mass_g": 0.0, "mass_known": True}
