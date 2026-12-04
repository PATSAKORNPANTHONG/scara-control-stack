"""Idle SFC Teach uses the same live gates as Sequence; never a target test."""
from dataclasses import replace
import json

import pytest

from scara_studio.app import MainWindow
from scara_studio.models import node_from_mapping
from test_teach_panel_bridge import _Snapshot, _Worker


@pytest.mark.parametrize("program_kind", ["sequence", "sfc"])
def test_teach_delete_saved_point_is_undoable_and_blocks_move_references(qtbot, tmp_path, program_kind):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    getattr(window.project_type_picker, f"{program_kind}_button").click()
    point = {
        "id": "teach_delete_target", "name": "P3", "encoder_counts": [1, 2, 3],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }
    move = {
        "id": "teach_delete_move", "type": "move_z_counts", "point_id": point["id"],
        "speed_rpm": 300, "acceleration": 10, "timeout_ms": 5000,
    }
    if program_kind == "sfc":
        editor = window._sfc_workbench.editor
        assert window._update_sfc_teach_references(points=[*window.document["points"], point])
        path = tmp_path / "teach.sfc.json"
        assert window._sfc_workbench.save_project(path)
    else:
        editor = window.editor
        editor.add_taught_point(point)
        path = tmp_path / "teach.scara.json"
        window.file_path = path
        window.save_project()
    assert not window.save_teach_points_button.isEnabled()
    window.teach_points_table.selectRow(len(window.document["points"]) - 1)
    assert window.delete_teach_point_button.isEnabled()
    window._set_sequence_document_locked(True)
    assert not window.delete_teach_point_button.isEnabled()
    window._delete_selected_teach_point()
    assert point in window.document["points"]
    window._set_sequence_document_locked(False)
    window.delete_teach_point_button.click()
    assert point not in window.document["points"]
    assert window.save_teach_points_button.isEnabled()
    assert any(saved["id"] == point["id"] for saved in json.loads(path.read_text())["points"])
    window.save_teach_points_button.click()
    assert all(saved["id"] != point["id"] for saved in json.loads(path.read_text())["points"])
    assert not window.save_teach_points_button.isEnabled()
    editor.undo_stack.undo()
    assert point in window.document["points"]

    if program_kind == "sfc":
        chart = editor.chart()
        first = chart.steps[0]
        editor._push_chart(replace(chart, steps=(
            replace(first, entry_actions=(*first.entry_actions, node_from_mapping(move))),
            *chart.steps[1:],
        )))
    else:
        editor.document["blocks"].append(move)
        editor._changed()
    window.teach_points_table.selectRow(len(window.document["points"]) - 1)
    window.delete_teach_point_button.click()
    assert point in window.document["points"]
    assert "P3 is used" in window.statusBar().currentMessage()


@pytest.mark.parametrize("backend", ["direct_psoc", "codesys"])
def test_idle_sfc_can_release_and_hold_through_existing_panel(qtbot, tmp_path, backend):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.project_type_picker.sfc_button.click()
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData(backend))
    panel = window.direct_psoc_panel
    panel.configure_backend(
        backend, client_factory=lambda: None, service_factory=lambda: None,
        endpoint="opc.tcp://127.0.0.1:4840" if backend == "codesys" else "",
    )
    worker = _Worker()
    panel._worker = worker
    panel._connected = True
    panel._armed = True
    panel._last_snapshot = _Snapshot()
    panel._enable_state_received = True
    panel._enabled_axis_mask = 0x07
    panel._enable_known_mask = 0x07
    panel._teach_hold_required = False
    window._refresh_teach_drive_controls()
    controls = window.teach_drive_controls
    assert controls.release_button.isEnabled()
    window._request_teach_drive_state(False, 0x03)
    assert worker.actions[-1][0:2] == ("teach_drive_state", (False, 0x03))
    # A fresh confirmed released state permits HOLD; no fabricated ACK/DONE.
    panel._action_waiting = False
    panel._busy = False
    panel._pending_teach_drive_state = None
    panel._enabled_axis_mask = 0
    window._request_teach_drive_state(True, 0x03)
    assert worker.actions[-1][0:2] == ("teach_drive_state", (True, 0x03))
    panel._worker = None
    window.close()


def test_active_sfc_blocks_teach_even_when_request_called_directly(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.project_type_picker.sfc_button.click()
    panel = window.direct_psoc_panel
    worker = _Worker()
    panel._worker = worker
    panel._connected = True
    panel._armed = True
    panel._last_snapshot = _Snapshot()
    panel._enable_state_received = True
    panel._enabled_axis_mask = panel._enable_known_mask = 0x07
    panel._teach_hold_required = False
    with monkeypatch.context() as patch:
        patch.setattr(type(panel), "sfc_active", property(lambda _self: True))
        window._refresh_teach_drive_controls()
        assert not window.teach_drive_controls.release_button.isEnabled()
        window._request_teach_drive_state(False, 0x03)
        window._request_teach_drive_state(True, 0x03)
        assert worker.actions == []
    panel._worker = None
    window.close()
