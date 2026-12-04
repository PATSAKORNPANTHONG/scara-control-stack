"""Embedded SFC workbench document, lifecycle, and compact-layout contracts."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QMessageBox, QWidget
from scara_studio.sfc.hosted_adapter import HostedSfcState, HostedSfcStatus
from scara_studio.ui.sfc_workbench import SFCWorkbench
from shiboken6 import isValid


class Panel(QObject):
    sfc_status_changed = Signal(object)
    backend_mode_changed = Signal(str)
    connection_changed = Signal(bool)
    status_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.sfc_active = False
        self.backend_mode = "direct_psoc"
        self.requests = []

    def start_sfc(self, *args, **kwargs):
        self.requests.append(("start", args, kwargs))
        return False

    def stop_sfc(self, reason):
        self.requests.append(("stop", reason))
        return False


@pytest.fixture
def workbench(qtbot, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
    parent = QWidget()
    qtbot.addWidget(parent)
    widget = SFCWorkbench(parent=parent, host_panel=panel, embedded=True)
    qtbot.addWidget(widget)
    parent.resize(1440, 900)
    widget.setGeometry(parent.rect())
    parent.show()
    widget.show()
    qtbot.wait(20)
    yield widget, panel
    panel.sfc_active = False
    if isValid(widget):
        widget._dirty = False
        widget.editor.inspector._set_dirty(False)
        widget.host_controller.detach()


def test_embedded_workbench_is_a_widget_and_keeps_stop_visible(workbench):
    widget, _panel = workbench

    assert not widget.isWindow()
    assert not widget.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    assert not widget.details_panel.isVisible()
    assert widget.host_controller.run_button.isVisible()
    assert widget.host_controller.stop_button.isVisible()
    assert widget.host_controller.title() == ""
    assert "Physical Run unavailable" in widget.host_controller.status_line.text()
    assert any(button.text() == "Import Sequence…" and button.isVisible() for button in widget._edit_buttons)
    assert any(button.text() == "Load example" and button.isVisible() for button in widget._edit_buttons)
    assert all(button.isHidden() for button in widget._edit_buttons if button.text() in {"Open SFC", "Save SFC"})
    widget.editor.take_inspector_widget()
    assert widget.editor.graph_view.viewport().height() >= widget.height() * 0.70
    assert widget.editor.payload_estimate_group.parentWidget() is widget.details_panel
    assert not widget.editor.payload_estimate_group.isVisible()
    widget.editor.set_payload_estimate_text("Estimated payload: 132 g · Good", "Inference details")
    headline = widget.editor.payload_estimate_label
    assert headline.isVisible()
    assert headline.width() >= headline.fontMetrics().horizontalAdvance(headline.text())
    widget.details_button.click()
    assert widget.editor.payload_estimate_group.isVisible()
    widget.details_button.click()


def test_embedded_graph_keeps_seventy_percent_on_program_content_height(workbench, qtbot):
    widget, _panel = workbench
    widget.editor.take_inspector_widget()
    parent = widget.parentWidget()
    parent.resize(1440, 700)
    widget.setGeometry(parent.rect())
    qtbot.wait(20)

    assert widget.editor.graph_view.viewport().height() >= widget.height() * 0.70


def test_default_standalone_workbench_keeps_dialog_delete_on_close(qtbot, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    widget = SFCWorkbench()
    qtbot.addWidget(widget)

    assert widget.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    widget._dirty = False


def test_document_lifecycle_api_rejects_busy_state_before_discard_prompt(workbench, monkeypatch):
    widget, panel = workbench
    widget._dirty = True
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: (_ for _ in ()).throw(AssertionError("busy lease must not prompt")),
    )
    panel.sfc_active = True

    assert widget.is_dirty
    assert widget.can_replace_document() is False
    assert widget.new_chart() is False


def test_is_dirty_includes_pending_inspector_form(workbench):
    widget, _panel = workbench
    widget.editor.inspector._set_dirty(True)

    assert widget.is_dirty


def test_activity_signal_tracks_host_lease_state(workbench):
    widget, panel = workbench
    activities = []
    widget.activity_changed.connect(activities.append)
    panel.sfc_active = True
    widget.host_controller._on_status(
        HostedSfcStatus(HostedSfcState.UNRESOLVED, None, None, "Command outcome unknown")
    )

    assert activities == [True]
    assert "Command outcome unknown" in widget.host_controller.status_line.text()
    assert widget.host_controller.stop_button.isVisible()
    assert not widget.host_controller.stop_button.isEnabled()

    panel.sfc_active = False
    widget.host_controller._on_status(
        HostedSfcStatus(HostedSfcState.STOPPED, None, None, "STOP and disarm confirmed")
    )
    assert activities == [True, False]


def test_simulation_activity_also_blocks_document_replacement(workbench):
    widget, _panel = workbench
    activities = []
    widget.activity_changed.connect(activities.append)
    widget._set_running(True)

    assert activities[-1] is True
    assert widget.new_chart() is False
    widget._set_running(False)
    assert activities[-1] is False


def test_new_chart_replaces_dirty_document_with_one_actionless_initial_step(workbench):
    widget, _panel = workbench
    changes = []
    paths = []
    widget.document_changed.connect(lambda: changes.append(True))
    widget.path_changed.connect(paths.append)
    widget._dirty = True

    assert widget.new_chart()

    chart = widget.editor.chart()
    assert widget.is_dirty is False
    assert len(chart.steps) == 1
    assert chart.initial_step_id == chart.steps[0].id
    assert chart.steps[0].entry_actions == ()
    assert chart.transitions == ()
    assert widget.path is None
    assert changes
    assert paths[-1] is None


def test_load_chart_honors_discard_cancel_and_public_path_signal(workbench, monkeypatch, tmp_path):
    widget, _panel = workbench
    original = widget.editor.chart()
    candidate = widget.editor.chart()
    candidate = replace(candidate, chart_id="loaded-chart", name="Loaded chart")
    events = []
    widget.path_changed.connect(events.append)
    widget._dirty = True
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel)

    assert widget.load_chart(candidate, path=tmp_path / "cancelled.sfc.json") is False
    assert widget.editor.chart() == original
    assert events == []

    destination = tmp_path / "loaded.sfc.json"
    assert widget.load_chart(candidate, path=destination, confirm_discard=False)
    assert widget.path == destination
    assert events == [destination]
    assert widget.editor.chart().chart_id == "loaded-chart"
    assert widget.is_dirty is False


def test_save_project_reuses_document_path_and_serializes_committed_chart(workbench, tmp_path):
    widget, _panel = workbench
    path = tmp_path / "chart.sfc.json"
    original_step_count = len(widget.editor.chart().steps)
    assert widget.save_project(path)
    widget.editor.add_step()
    assert widget.is_dirty

    assert widget.save_project()

    assert widget.path == path
    assert widget.is_dirty is False
    saved = path.read_text(encoding="utf-8")
    assert '"steps"' in saved
    assert len(widget.editor.chart().steps) == original_step_count + 1


def test_new_chart_clears_saved_path(workbench, tmp_path):
    widget, _panel = workbench
    path = tmp_path / "existing.sfc.json"
    assert widget.save_project(path)

    assert widget.new_chart()

    assert widget.path is None
    assert len(widget.editor.chart().steps) == 1
    assert widget.editor.chart().steps[0].entry_actions == ()


def test_save_project_refuses_uncommittable_inspector_form(workbench, monkeypatch, tmp_path):
    widget, _panel = workbench
    destination = tmp_path / "invalid.sfc.json"
    widget.editor.inspector._set_dirty(True)
    widget.editor.inspector.apply_changes = lambda: widget.editor.inspector._set_dirty(True)

    assert widget.save_project(destination) is False
    assert not destination.exists()


def test_compact_details_toggle_exposes_simulation_diagnostics_without_hiding_stop(workbench):
    widget, _panel = workbench

    assert not widget.details_panel.isVisible()
    widget.details_button.click()

    assert widget.details_panel.isVisible()
    assert all(control.isVisible() for control in widget._inputs)
    assert widget.host_controller.stop_button.isVisible()
    widget.details_button.click()
    assert not widget.details_panel.isVisible()


def test_path_is_read_only(workbench, tmp_path):
    widget, _panel = workbench

    with pytest.raises(AttributeError):
        widget.path = Path(tmp_path / "forbidden.sfc.json")

