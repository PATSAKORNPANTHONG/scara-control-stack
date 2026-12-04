from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QMessageBox
from PySide6.QtCore import Qt

from scara_studio.app import MainWindow
from scara_studio.domain import uses_count_backend
from scara_studio.ui.sequence_editor import SequenceEditor
from scara_studio.ui.teach_workspace import _current_joint_counts, refresh_teach_workspace_state


EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _direct_document() -> dict:
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["execution_mode"] = "direct_psoc"
    document["simulation_only"] = True
    for index, point in enumerate(document["points"]):
        point["encoder_counts"] = [100 + index, -200 - index, 300 + index]
    return document


def test_legacy_codesys_document_stays_cartesian_until_user_selects_count_recipe(qtbot):
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    assert not uses_count_backend(editor.document)
    assert "Cartesian" in editor.mode_combo.currentText()
    assert editor.document.get("codesys_execution") is None
    assert "CODESYS" in editor.new_direct_button.text()


def test_direct_to_codesys_switch_selects_counts_without_converting_points_or_blocks(qtbot):
    document = _direct_document()
    original_points = copy.deepcopy(document["points"])
    original_blocks = copy.deepcopy(document["blocks"])
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("codesys"))

    assert editor.document["execution_mode"] == "codesys"
    assert editor.document["codesys_execution"] == "encoder_counts"
    assert uses_count_backend(editor.document)
    assert editor.document["points"] == original_points
    assert editor.document["blocks"] == original_blocks
    assert "counts" in editor.mode_combo.currentText().lower()
    assert "mm" not in editor.point_palette.item(0).text().lower()
    palette_kinds = {
        editor.palette.item(index).data(Qt.ItemDataRole.UserRole)
        for index in range(editor.palette.count())
    }
    assert {"move_xy_counts", "move_z_counts", "set_do_on", "set_do_off"} <= palette_kinds
    assert editor._new_node("move_xy_counts")["type"] == "move_xy_counts"
    assert editor._new_node("move_z_counts")["type"] == "move_z_counts"
    assert editor._new_node("set_do_on")["type"] == "set_do_group"


def test_new_codesys_count_recipe_sets_profile_and_uses_grouped_do(qtbot, monkeypatch):
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )

    editor.new_direct_button.click()

    assert editor.document["execution_mode"] == "codesys"
    assert editor.document["codesys_execution"] == "encoder_counts"
    assert uses_count_backend(editor.document)
    assert editor.document["points"] == []
    repeat = editor.document["blocks"][0]
    assert repeat["children"][0]["type"] == "set_do_group"
    assert "counts" in editor.mode_combo.currentText().lower()


def test_codesys_count_navigation_uses_the_direct_panel_without_connecting(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.editor.set_document(_direct_document())
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData("codesys"))
    navigation = window.industrial_workspace
    navigation.refresh_controller_controls()

    panel = window.direct_psoc_panel
    assert window.workspace_tabs.isTabVisible(window.workspace_tabs.indexOf(panel))
    for key in ("nav_io", "nav_digital_io", "nav_analog_io", "nav_drives"):
        target = navigation._page_items[key].data(0, navigation.NAV_ROLE)
        assert navigation._navigation_destination(target)[0] is panel
    trends = navigation._page_items["nav_trends"].data(0, navigation.NAV_ROLE)
    assert navigation._navigation_destination(trends) == (panel, None, 4, None)
    assert panel._worker is None
    assert window.monitor_worker is None
    window.close()


def test_legacy_codesys_manual_navigation_uses_panel_without_marking_recipe_as_counts(
    qtbot, tmp_path
):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    legacy = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    window.editor.set_document(legacy)
    navigation = window.industrial_workspace
    panel = window.direct_psoc_panel

    assert window.editor.document.get("codesys_execution") is None
    for key in ("nav_io", "nav_digital_io", "nav_analog_io", "nav_drives", "nav_trends"):
        target = navigation._page_items[key].data(0, navigation.NAV_ROLE)
        assert navigation._navigation_destination(target)[0] is panel
    assert panel._worker is None
    assert window.monitor_worker is None
    assert window.editor.document.get("codesys_execution") is None
    window.close()


def test_codesys_teach_feedback_reads_panel_counts_for_both_recipe_profiles():
    class Label:
        value = ""
        tooltip = ""

        def setText(self, value):
            self.value = value

        def text(self):
            return self.value

        def setToolTip(self, value):
            self.tooltip = value

    panel = SimpleNamespace(
        _last_snapshot=SimpleNamespace(actual_counts=(101, -202, 303)),
        command_status_label=Label(),
    )
    live_pose = Label()
    summary = Label()
    legacy_window = SimpleNamespace(
        document={"execution_mode": "codesys", "points": []},
        direct_psoc_panel=panel,
        teach_live_pose=live_pose,
        teach_points_summary_label=summary,
        _saved_teach_points_by_id={},
        _sequence_document_locked=False,
        _latest_legacy_telemetry=SimpleNamespace(axes=(
            SimpleNamespace(actual_counts=(1, 2, 3)),
        ) * 3),
    )
    count_window = SimpleNamespace(
        document={"execution_mode": "codesys", "codesys_execution": "encoder_counts"},
        direct_psoc_panel=panel,
        _latest_legacy_telemetry=SimpleNamespace(axes=(
            SimpleNamespace(actual_counts=(1, 2, 3)),
        ) * 3),
    )

    assert not uses_count_backend(legacy_window.document)
    assert _current_joint_counts(legacy_window) == (101, -202, 303)
    assert _current_joint_counts(count_window) == (101, -202, 303)
    refresh_teach_workspace_state(legacy_window)
    assert "J1 101 counts" in live_pose.value
