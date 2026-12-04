from __future__ import annotations

import json
from unittest.mock import Mock

import scara_studio.app as app_module
from PySide6.QtWidgets import QMessageBox
from scara_studio.app import MainWindow


def _direct_count_document():
    return {
        "schema_version": 1,
        "document_id": "connected_backend_test",
        "name": "Connected backend test",
        "revision": 68,
        "simulation_only": True,
        "machine_binding": None,
        "execution_mode": "direct_psoc",
        "points": [
            {
                "id": "target",
                "name": "Target",
                "pose_mm": {"x": 12.5, "y": -8.25, "z": 3.0},
                "encoder_counts": [120, -340, 560],
                "provenance": {"source": "manual", "calibration_fingerprint": None},
            }
        ],
        "tools": [],
        "blocks": [{
            "id": "move_xy",
            "type": "move_xy_counts",
            "point_id": "target",
            "speed_rpm": 50,
            "acceleration": 10,
            "timeout_ms": 8000,
        }],
    }


def _codesys_cartesian_document():
    return {
        "schema_version": 1,
        "document_id": "codesys_cartesian_test",
        "name": "CODESYS Cartesian test",
        "revision": 10,
        "simulation_only": True,
        "machine_binding": None,
        "execution_mode": "codesys",
        "points": [],
        "tools": [],
        "blocks": [{
            "id": "cartesian_move",
            "type": "move_z",
            "z_mm": 12.5,
            "speed_rpm": 50,
            "acceleration": 10,
            "timeout_ms": 8000,
        }],
    }


def _open_saved_document(window, path, monkeypatch):
    monkeypatch.setattr(
        app_module.QFileDialog,
        "getOpenFileName",
        lambda *_args, **_kwargs: (str(path), "SCARA programs (*.scara.json)"),
    )
    window.open_project()


def _fake_connected_backend(panel, backend_mode):
    # is_connected also reflects connection startup; no worker or client is created here.
    panel._backend_mode = backend_mode
    panel._connection_starting = True


def test_open_direct_count_program_with_connected_codesys_marks_visible_count_profile_and_runs_there(
    qtbot, tmp_path, monkeypatch
):
    source = _direct_count_document()
    path = tmp_path / "program.scara.json"
    original_bytes = json.dumps(source, indent=2).encode("utf-8")
    path.write_bytes(original_bytes)

    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    _fake_connected_backend(panel, "codesys")
    panel._armed = True
    start_sequence = Mock(return_value=True)
    monkeypatch.setattr(panel, "start_sequence", start_sequence)
    _open_saved_document(window, path, monkeypatch)

    assert window.editor.execution_mode == "codesys"
    assert window.document["codesys_execution"] == "encoder_counts"
    assert window.document["revision"] == source["revision"] + 1
    assert not window.editor.undo_stack.isClean()
    assert window.document["points"] == source["points"]
    assert window.document["blocks"] == source["blocks"]
    assert path.read_bytes() == original_bytes

    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    window.execute_sequence()

    start_sequence.assert_called_once()
    run_document = start_sequence.call_args.args[0]
    assert run_document["execution_mode"] == "codesys"
    assert run_document["codesys_execution"] == "encoder_counts"
    assert run_document["simulation_only"] is False
    assert run_document["points"] == source["points"]
    assert run_document["blocks"] == source["blocks"]
    assert "unsaved" in window.log.toPlainText().lower()

    panel._connection_starting = False
    window.close()


def test_open_codesys_count_program_with_connected_direct_keeps_count_semantics(
    qtbot, tmp_path, monkeypatch
):
    source = _direct_count_document()
    source["execution_mode"] = "codesys"
    source["codesys_execution"] = "encoder_counts"
    source["revision"] = 23
    path = tmp_path / "count_recipe.scara.json"
    original_bytes = json.dumps(source, indent=2).encode("utf-8")
    path.write_bytes(original_bytes)

    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    _fake_connected_backend(panel, "direct_psoc")
    start_sequence = Mock(return_value=True)
    monkeypatch.setattr(panel, "start_sequence", start_sequence)
    _open_saved_document(window, path, monkeypatch)

    assert window.editor.execution_mode == "direct_psoc"
    assert "codesys_execution" not in window.document
    assert window.document["revision"] == source["revision"] + 1
    assert window.document["points"] == source["points"]
    assert window.document["blocks"] == source["blocks"]
    assert path.read_bytes() == original_bytes

    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    window.execute_sequence()

    start_sequence.assert_called_once()
    run_document = start_sequence.call_args.args[0]
    assert run_document["execution_mode"] == "direct_psoc"
    assert "codesys_execution" not in run_document
    assert run_document["points"] == source["points"]
    assert run_document["blocks"] == source["blocks"]

    panel._connection_starting = False
    window.close()


def test_connected_direct_does_not_convert_cartesian_codesys_program(qtbot, tmp_path, monkeypatch):
    source = _codesys_cartesian_document()
    path = tmp_path / "cartesian.scara.json"
    path.write_text(json.dumps(source), encoding="utf-8")

    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    _fake_connected_backend(panel, "direct_psoc")
    start_sequence = Mock(return_value=True)
    monkeypatch.setattr(panel, "start_sequence", start_sequence)
    _open_saved_document(window, path, monkeypatch)

    assert window.editor.execution_mode == "codesys"
    assert window.document == source

    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    window.execute_sequence()

    start_sequence.assert_not_called()
    assert "count recipe" in window.log.toPlainText().lower() or "not converted" in (
        window.statusBar().currentMessage().lower()
    )

    panel._connection_starting = False
    window.close()


def test_connected_codesys_does_not_relabel_direct_cartesian_motion_as_counts(
    qtbot, tmp_path, monkeypatch
):
    source = _direct_count_document()
    source["blocks"] = [{
        "id": "cartesian_move",
        "type": "move_z",
        "z_mm": 12.5,
        "speed_rpm": 50,
        "acceleration": 10,
        "timeout_ms": 8000,
    }]
    path = tmp_path / "direct_cartesian.scara.json"
    path.write_text(json.dumps(source), encoding="utf-8")

    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    _fake_connected_backend(panel, "codesys")
    start_sequence = Mock(return_value=True)
    monkeypatch.setattr(panel, "start_sequence", start_sequence)
    _open_saved_document(window, path, monkeypatch)

    assert window.editor.execution_mode == "direct_psoc"
    assert window.document["blocks"] == source["blocks"]

    window.execute_sequence()

    start_sequence.assert_not_called()
    assert "Direct PSoC cannot execute move_z" in window.log.toPlainText()

    panel._connection_starting = False
    window.close()
