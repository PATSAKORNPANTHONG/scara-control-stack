from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtWidgets import QComboBox, QSpinBox

from scara_studio.ui.sequence_editor import PropertyDialog, SequenceEditor

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


def test_sequence_editor_inserts_vacuum_cycle_with_default_dwell(qtbot):
    program = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    editor = SequenceEditor(program)
    qtbot.addWidget(editor)

    editor._insert_type("vacuum_cycle", None, len(editor.document["blocks"]))
    block = editor.document["blocks"][-1]
    assert block["type"] == "vacuum_cycle"
    assert block["action"] == "suction"
    assert block["suction_ms"] == 300


def test_vacuum_cycle_properties_edit_action_and_bounded_suction_dwell(qtbot):
    program = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    node = {
        "id": "cycle_properties",
        "type": "vacuum_cycle",
        "action": "suction",
        "suction_ms": 300,
    }
    dialog = PropertyDialog(node, program)
    qtbot.addWidget(dialog)

    action = dialog.fields["action"]
    dwell = dialog.fields["suction_ms"]
    assert isinstance(action, QComboBox)
    assert [action.itemData(index) for index in range(action.count())] == [
        "suction", "hold", "release",
    ]
    assert isinstance(dwell, QSpinBox)
    assert (dwell.minimum(), dwell.maximum(), dwell.value()) == (1, 600000, 300)

    action.setCurrentIndex(action.findData("release"))
    dwell.setValue(450)
    dialog.apply()
    assert node["action"] == "release"
    assert node["suction_ms"] == 450
