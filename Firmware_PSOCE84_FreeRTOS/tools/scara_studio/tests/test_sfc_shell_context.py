from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from scara_studio.app import MainWindow


class _SFCEditor(QWidget):
    inspector_requested = Signal()

    def __init__(self):
        super().__init__()
        self._layout = QVBoxLayout(self)
        self.inspector = QLabel("SFC inspector", self)
        self._layout.addWidget(self.inspector)
        self.take_calls = 0

    def take_inspector_widget(self):
        self.take_calls += 1
        self._layout.removeWidget(self.inspector)
        self.inspector.setParent(None)
        return self.inspector


class _SFCWorkbench:
    def __init__(self):
        self.editor = _SFCEditor()


def test_sfc_inspector_uses_shared_properties_dock_and_survives_navigation(
    qtbot, tmp_path
):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.wait(20)

    shell = window.industrial_workspace
    program_workspace = window.program_workspace
    shell.set_program_kind("sequence")
    dock = shell.properties_dock
    sequence_visibility = not dock.isHidden()
    workbench = _SFCWorkbench()
    run_button = window.sequence_execute_button
    run_button.setText("Run SFC")

    shell.set_program_kind("sfc", workbench)
    sfc_inspector = workbench.editor.inspector
    assert workbench.editor.take_calls == 1
    assert shell.sfc_inspector is sfc_inspector
    assert dock.widget().isAncestorOf(sfc_inspector)
    assert workbench.editor.layout().count() == 0
    assert window.workspace_tabs.indexOf(program_workspace) >= 0
    assert dock.isHidden()
    assert not sfc_inspector.isHidden()
    assert shell.sequence_inspector.isHidden()

    # Repeated kind refreshes and navigation reuse the same workbench editor.
    shell.set_program_kind("sfc", workbench)
    shell.project_tree.setCurrentItem(shell._page_items["nav_digital_io"])
    qtbot.wait(0)
    assert workbench.editor.take_calls == 1
    assert window.program_workspace is program_workspace
    assert shell.sfc_inspector is sfc_inspector
    assert sfc_inspector.isHidden()

    shell.project_tree.setCurrentItem(shell._page_items["nav_program"])
    qtbot.wait(0)
    assert shell.sfc_inspector is sfc_inspector
    assert dock.isHidden()
    assert not sfc_inspector.isHidden()

    # The SFC editor can request its inspector; it opens the shared dock.
    workbench.editor.inspector_requested.emit()
    qtbot.wait(0)
    assert not dock.isHidden()
    assert sfc_inspector.isVisibleTo(window)

    shell.set_program_kind("welcome")
    assert dock.isHidden()
    assert sfc_inspector.isHidden()
    window.resize(1500, 850)
    qtbot.wait(0)
    assert dock.isHidden()

    shell.set_program_kind("sequence")
    assert (not dock.isHidden()) is sequence_visibility
    assert run_button.text() == "Run SFC"
    shell.refresh_controller_controls()
    shell.set_language("th")
    assert run_button.text() == "Run SFC"
    window.close()


def test_program_tree_label_tracks_kind_and_language(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    shell = window.industrial_workspace
    item = shell._page_items["nav_program"]

    shell.set_program_kind("sfc")
    assert item.text(0) == "SFC"
    shell.set_program_kind("sequence")
    assert item.text(0) == "Sequence"
    shell.set_language("th")
    assert item.text(0) == "ลำดับงาน"
    shell.set_program_kind("welcome")
    assert item.text(0) == "โปรแกรม"
    window.close()


def test_restored_properties_visibility_becomes_sequence_policy(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    shell = window.industrial_workspace

    # MainWindow restores dock state after its initial welcome selection.
    shell._sequence_properties_visible = True
    shell.properties_dock.hide()
    shell.ensure_embedded_pages()
    window._set_program_kind("sequence")

    assert shell.properties_dock.isHidden()
    window.close()
