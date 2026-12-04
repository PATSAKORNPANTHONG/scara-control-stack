"""SFC authoring, virtual I/O and separately gated hosted supervision."""

from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..sfc.contract import SFCChart, Step, dumps_chart, loads_chart, validate_chart
from ..sfc.events import RuntimeState
from ..sfc.import_legacy import import_legacy
from ..sfc.simulation import SfcSimulation
from .sfc_diagnostics import runtime_diagnostic_lines
from .sfc_editor import SFCEditor
from .sfc_host_controller import SFCHostController, _normalize_allowed_backends


class SFCWorkbench(QDialog):
    """SFC authoring and supervision view, usable as a dialog or embedded widget."""

    document_changed = Signal()
    path_changed = Signal(object)
    activity_changed = Signal(bool)

    def __init__(
        self, parent=None, *, host_panel=None, physical_dispatch_authorized=False,
        authorized_backend=None, allowed_backends=None, commissioning_test=False,
        operator_test=False, embedded=False,
    ):
        super().__init__(parent)
        if type(embedded) is not bool:
            raise TypeError("embedded must be an explicit boolean")
        if type(physical_dispatch_authorized) is not bool:
            raise TypeError("physical_dispatch_authorized must be an explicit boolean")
        if type(commissioning_test) is not bool:
            raise TypeError("commissioning_test must be an explicit boolean")
        if type(operator_test) is not bool:
            raise TypeError("operator_test must be an explicit boolean")
        if commissioning_test and operator_test:
            raise ValueError("commissioning_test and operator_test are separate build channels")
        if commissioning_test and (
            not physical_dispatch_authorized or authorized_backend != "direct_psoc"
        ):
            raise ValueError("commissioning_test requires explicit Direct PSoC authorization")
        if operator_test and not physical_dispatch_authorized:
            raise ValueError("operator_test requires explicit physical dispatch authorization")
        if operator_test and allowed_backends is None:
            raise ValueError("operator_test requires an explicit allowed_backends allowlist")
        if operator_test and authorized_backend is not None:
            raise ValueError("operator_test uses allowed_backends instead of a fixed authorized_backend")
        self._allowed_backends = _normalize_allowed_backends(
            allowed_backends, authorized_backend
        )
        self._commissioning_test = commissioning_test
        self._operator_test = operator_test
        self._embedded = embedded
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, not embedded)
        self.setWindowTitle(
            "SFC Designer · Direct commissioning test"
            if commissioning_test else
            "SFC Designer · Studio-hosted SFC operator test" if operator_test else
            "SFC Designer · Simulation"
        )
        self.resize(1180, 820)
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        self._simulation: SfcSimulation | None = None
        self._dirty = False
        self._path: Path | None = None
        self._import_result = None
        self._simulation_running = False
        self._reported_activity = False
        self.host_controller = None
        layout = QVBoxLayout(self)
        if embedded:
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
        self.notice = QLabel(
            "DIRECT OPERATOR TEST · A confirmed SFC may send commands through the connected Direct PSoC. "
            "This build is not commissioned or target-verified."
            if commissioning_test else
            "STUDIO-HOSTED SFC OPERATOR TEST · SFC logic runs in Studio and a confirmed chart may send actions "
            "through the selected Direct PSoC or CODESYS OPC UA backend. This build is not target-verified."
            if operator_test else
            "SIMULATION ONLY · Virtual DI and outputs · No robot commands are sent"
        )
        self.notice.setWordWrap(True)
        if embedded:
            self.notice.setMaximumHeight(30)
        layout.addWidget(self.notice)
        bar = QHBoxLayout()
        bar.setSpacing(4)
        self._edit_buttons = []
        for label, callback in (("Open SFC", self._open), ("Save SFC", self._save), ("Import Sequence copy", self._import_sequence), ("Load example", self._example)):
            button = QPushButton(label)
            button.setMinimumHeight(30)
            if embedded:
                button.setVisible(label in {"Import Sequence copy", "Load example"})
                if label == "Import Sequence copy":
                    button.setText("Import Sequence…")
            button.clicked.connect(callback)
            bar.addWidget(button)
            self._edit_buttons.append(button)
        self.run_button = QPushButton("Run simulation")
        self.run_button.clicked.connect(self._run)
        self.run_button.setMinimumHeight(30)
        bar.addWidget(self.run_button)
        self.stop_button = QPushButton("STOP simulation")
        self.stop_button.clicked.connect(self._stop)
        self.stop_button.setMinimumHeight(30)
        bar.addWidget(self.stop_button)
        self.import_report_button = QPushButton("Export import mapping…")
        self.import_report_button.setEnabled(False)
        self.import_report_button.setVisible(not embedded)
        self.import_report_button.clicked.connect(self._export_import_report)
        bar.addWidget(self.import_report_button)
        self.details_button = QPushButton("Details")
        self.details_button.setCheckable(True)
        self.details_button.setMinimumHeight(30)
        self.details_button.toggled.connect(self._toggle_details)
        bar.addWidget(self.details_button)
        layout.addLayout(bar)
        self.editor = SFCEditor()
        self.editor.chart_changed.connect(self._changed)
        if embedded:
            # The Studio shell owns the inspector column and can take it through
            # the editor API before the workbench is attached to the page.
            self.editor.set_embedded(True)
        layout.addWidget(self.editor, 1)
        if host_panel is not None:
            estimate_signal = getattr(host_panel, "payload_estimate_display_changed", None)
            if estimate_signal is not None:
                estimate_signal.connect(self.editor.set_payload_estimate_text)
                self.editor.set_payload_estimate_text(
                    host_panel.payload_estimate_label.text(),
                    host_panel.payload_estimate_details_label.text(),
                )
            presence_signal = getattr(host_panel, "payload_presence_display_changed", None)
            if presence_signal is not None:
                presence_signal.connect(self.editor.set_payload_presence_text)
                presence_label = getattr(host_panel, "payload_presence_label", None)
                if presence_label is not None:
                    self.editor.set_payload_presence_text(presence_label.text())
            self.host_controller = SFCHostController(
                host_panel, self.editor.chart,
                physical_dispatch_authorized=physical_dispatch_authorized,
                authorized_backend=authorized_backend,
                allowed_backends=self._allowed_backends,
                commissioning_test=commissioning_test,
                operator_test=operator_test,
                embedded=embedded,
                parent=self,
            )
            self.host_controller.runtime_status_changed.connect(self.editor.set_runtime_status)
            self.host_controller.activity_changed.connect(self._host_activity_changed)
            if embedded:
                layout.addWidget(self.host_controller)
        self.virtual_inputs_notice = QLabel(
            "Virtual DI controls feed simulation only; physical SFC uses validated controller DI samples."
        )
        self.virtual_inputs_notice.setWordWrap(True)
        self.details_panel = QWidget(self)
        details = QVBoxLayout(self.details_panel)
        details.setContentsMargins(4, 0, 4, 4)
        details.setSpacing(4)
        details.addWidget(self.virtual_inputs_notice)
        if embedded:
            # Keep payload diagnostics available under Details without taking
            # vertical space from the program graph in the embedded workspace.
            details.addWidget(self.editor.payload_estimate_group)
            estimate = self.editor.payload_estimate_label
            estimate.setWordWrap(False)
            estimate.setMinimumWidth(0)
            estimate.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            bar.addWidget(estimate, 2)
        inputs = QGridLayout()
        inputs.setSpacing(2)
        self._inputs = []
        for index in range(16):
            checkbox = QCheckBox(f"DI{index + 1}")
            checkbox.toggled.connect(lambda value, channel=index + 1: self._set_input(channel, value))
            inputs.addWidget(checkbox, index // 8, index % 8)
            self._inputs.append(checkbox)
        details.addLayout(inputs)
        self.status = QLabel("Stopped")
        self.status.setWordWrap(True)
        self.status_scroll = QScrollArea(self)
        self.status_scroll.setWidgetResizable(True)
        self.status_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.status_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.status_scroll.setMinimumHeight(50)
        self.status_scroll.setMaximumHeight(128)
        self.status_scroll.setWidget(self.status)
        details.addWidget(self.status_scroll)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(256)
        self.log.setMinimumHeight(48)
        self.log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.log.setMaximumHeight(155)
        details.addWidget(self.log)
        if embedded and self.host_controller is not None:
            self.host_controller.details_panel.show()
            details.addWidget(self.host_controller.details_panel)
        if not embedded and self.host_controller is not None:
            diagnostics_row = QHBoxLayout()
            diagnostics_row.addWidget(self.host_controller, 1)
            diagnostics_row.addWidget(self.details_panel, 1)
            layout.addLayout(diagnostics_row)
        else:
            layout.addWidget(self.details_panel)
        if embedded:
            self.details_panel.hide()
        else:
            self.details_button.setChecked(True)
        self.status_line = QLabel("Simulation stopped · No controller command sent")
        self.status_line.setWordWrap(False)
        self.status_line.setMinimumHeight(22)
        self.status_line.setMaximumHeight(30)
        self.status_line.setToolTip(self.status_line.text())
        if embedded:
            self.status_line.setMinimumWidth(0)
            self.status_line.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
            )
            self.status_line.setAccessibleDescription(self.status_line.text())
            bar.addWidget(self.status_line, 1)
        else:
            layout.addWidget(self.status_line)
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self._tick)
        self._example()
        self._apply_run_lock()

    @property
    def is_dirty(self) -> bool:
        """Whether committed edits or a staged inspector form need saving."""
        return self._dirty or self.editor.inspector.dirty

    @property
    def path(self) -> Path | None:
        """Current project path, or ``None`` for an untitled document."""
        return self._path

    @staticmethod
    def _now() -> int:
        return time.monotonic_ns() // 1_000_000

    def _changed(self, *_args) -> None:
        self._dirty = True
        self.document_changed.emit()

    def _discard_allowed(self) -> bool:
        return not self.is_dirty or QMessageBox.question(
            self, "Unsaved SFC", "Discard unsaved chart changes?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Discard

    def _document_busy(self) -> bool:
        if self.host_controller is not None and self.host_controller.active:
            self.status_line.setText("Controller SFC owns the chart · Stop it before replacing this document")
            self.status_line.setToolTip(self.status_line.text())
            return True
        if self._simulation_running:
            self.status_line.setText("Simulation is active · Stop it before replacing this document")
            self.status_line.setToolTip(self.status_line.text())
            return True
        return False

    def can_replace_document(self) -> bool:
        """Return whether the active document may be discarded or replaced."""
        return not self._document_busy() and self._discard_allowed()

    def _can_replace_document(self, *, confirm_discard: bool) -> bool:
        if self._document_busy():
            return False
        return not confirm_discard or self._discard_allowed()

    def _set_path(self, path: Path | None, *, always_emit: bool = False) -> None:
        if path is not None:
            path = Path(path)
        changed = path != self._path
        self._path = path
        if changed or always_emit:
            self.path_changed.emit(path)

    def _replace_document(self, chart: SFCChart, path: Path | None) -> None:
        self.editor.set_chart(chart)
        self._set_path(path, always_emit=True)
        self._dirty = False
        self._clear_import_report()
        self.status_line.setText(f"Loaded · {chart.name}")
        self.status_line.setToolTip(self.status_line.text())
        self.document_changed.emit()

    def new_chart(self) -> bool:
        """Create a fresh, actionless chart without starting a controller run."""
        if not self.can_replace_document():
            return False
        step = Step(f"step_{uuid.uuid4().hex[:10]}", "Step 1", (), 600_000)
        chart = SFCChart(
            schema_version=3,
            program_kind="sfc",
            chart_id=f"sfc_{uuid.uuid4().hex[:12]}",
            name="New SFC",
            revision=1,
            execution_owner="studio_hosted",
            initial_step_id=step.id,
            points=(),
            tools=(),
            steps=(step,),
            transitions=(),
        )
        self._replace_document(chart, None)
        return True

    def load_chart(
        self, chart: SFCChart, *, path: str | Path | None = None,
        confirm_discard: bool = True,
    ) -> bool:
        """Load a validated chart, optionally associating a saved project path."""
        if type(confirm_discard) is not bool:
            raise TypeError("confirm_discard must be an explicit boolean")
        try:
            validate_chart(chart)
        except ValueError as exc:
            self._error(exc)
            return False
        if not self._can_replace_document(confirm_discard=confirm_discard):
            return False
        self._replace_document(chart, Path(path) if path is not None else None)
        return True

    def save_project(self, path: str | Path | None = None) -> bool:
        """Atomically save the current chart, committing staged inspector edits."""
        if self._document_busy():
            return False
        destination = Path(path) if path is not None else self._path
        if destination is None:
            name, _ = QFileDialog.getSaveFileName(
                self, "Save SFC chart", "chart.sfc.json", "SFC chart (*.sfc.json)",
            )
            if not name:
                return False
            destination = Path(name)
        temporary = None
        try:
            payload = dumps_chart(self.editor.chart())
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=destination.parent, delete=False,
            ) as stream:
                temporary = stream.name
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
            temporary = None
            self._set_path(destination)
            self._dirty = False
            self.status_line.setText(f"Saved · {destination.name}")
            self.status_line.setToolTip(self.status_line.text())
            self.document_changed.emit()
            return True
        except (OSError, TypeError, ValueError) as exc:
            self._error(exc)
            return False
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def _toggle_details(self, expanded: bool) -> None:
        self.details_panel.setVisible(expanded)
        self.details_button.setText("Hide details" if expanded else "Details")

    def _example(self) -> None:
        try:
            example = "sfc_direct_di_test.json" if self._commissioning_test else "sfc_pick_place.json"
            raw = files("scara_studio").joinpath(f"data/examples/{example}").read_text(encoding="utf-8")
            self.load_chart(loads_chart(raw))
        except Exception as exc:
            self._error(exc)

    def _open(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Open SFC chart", "", "SFC chart (*.sfc.json);;JSON (*.json)")
        if not name:
            return
        try:
            path = Path(name)
            if path.stat().st_size > 2_000_000:
                raise ValueError("Chart exceeds the 2 MB limit")
            chart = loads_chart(path.read_bytes())
            self.load_chart(chart, path=path)
        except Exception as exc:
            self._error(exc)

    def _save(self) -> None:
        self.save_project()

    def _import_sequence(self) -> None:
        if not self.can_replace_document():
            return
        name, _ = QFileDialog.getOpenFileName(
            self, "Import legacy Sequence as a new SFC copy", "",
            "Sequence (*.scara.json);;JSON (*.json)",
        )
        if not name:
            return
        try:
            path = Path(name)
            if path.stat().st_size > 2_000_000:
                raise ValueError("Sequence exceeds the 2 MB limit")
            result = import_legacy(json.loads(path.read_bytes()))
            if result.chart is None or result.issues:
                raise ValueError("Sequence was not imported:\n" + "\n".join(result.issues))
            if not self.load_chart(result.chart, confirm_discard=False):
                return
            self._import_result = result
            self.import_report_button.setEnabled(True)
            self.import_report_button.setVisible(True)
            # A new document must get a new Save destination. Never overwrite
            # the legacy file through the SFC save workflow.
            self._dirty = True
            self.document_changed.emit()
            lines = [f"Imported a new SFC copy from {path.name}."]
            lines.extend(str(item) for item in result.report.warnings)
            lines.extend(
                f"{item.source_path} → {item.step_id} / {item.action_id or item.transition_id}"
                for item in result.occurrences
            )
            self.log.setPlainText("\n".join(lines))
            self.status.setText("Imported copy · Review transitions and deadlines before running · Original Sequence unchanged")
        except Exception as exc:
            self._error(exc)

    def _clear_import_report(self) -> None:
        self._import_result = None
        self.import_report_button.setEnabled(False)
        if self._embedded:
            self.import_report_button.hide()

    def _export_import_report(self) -> None:
        result = self._import_result
        if result is None:
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "Export original Sequence import mapping", "sfc_import_mapping.json", "JSON (*.json)",
        )
        if not name:
            return
        try:
            payload = {
                "chart_id": result.chart.chart_id,
                "imported_revision": result.chart.revision,
                "note": "Original import mapping; later chart edits are not remapped.",
                "report": asdict(result.report),
                "occurrences": [asdict(item) for item in result.occurrences],
            }
            Path(name).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            self._error(exc)

    def _set_input(self, channel: int, value: bool) -> None:
        if self._simulation is not None:
            self._simulation.set_input(channel, value)

    def _run(self) -> None:
        if self.host_controller is not None and self.host_controller.active:
            self._error(ValueError("The controller SFC owns this chart; stop it before simulation"))
            return
        try:
            simulation = SfcSimulation(self.editor.chart())
            for channel, checkbox in enumerate(self._inputs, 1):
                simulation.set_input(channel, checkbox.isChecked())
            self._simulation = simulation
            self._render(simulation.start(self._now()))
            self._set_running(True)
            self.timer.start()
        except Exception as exc:
            self._fail(exc)

    def _set_running(self, running: bool) -> None:
        self._simulation_running = running
        if self.host_controller is not None:
            self.host_controller.set_simulation_active(running)
        self._apply_run_lock()
        self._emit_activity()

    def _host_activity_changed(self, _active: bool) -> None:
        self._apply_run_lock()
        self._emit_activity()

    def _emit_activity(self) -> None:
        active = self._simulation_running or bool(
            self.host_controller is not None and self.host_controller.active
        )
        if active != self._reported_activity:
            self._reported_activity = active
            self.activity_changed.emit(active)

    def _apply_run_lock(self) -> None:
        hosted_active = self.host_controller is not None and self.host_controller.active
        locked = self._simulation_running or hosted_active
        self.editor.setEnabled(not locked)
        self.run_button.setEnabled(not locked)
        self.stop_button.setEnabled(self._simulation_running)
        for checkbox in self._inputs:
            checkbox.setEnabled(not hosted_active)
        for button in self._edit_buttons:
            button.setEnabled(not locked)

    def _tick(self) -> None:
        try:
            if self._simulation is not None:
                self._render(self._simulation.tick(self._now()))
        except Exception as exc:
            self._fail(exc)

    def _render(self, snapshot) -> None:
        runtime = snapshot.runtime
        self.editor.set_runtime_status(runtime)
        outputs = " · ".join(f"DO{i} {'ON' if value else 'OFF'}" for i, value in enumerate(snapshot.digital_outputs, 1))
        summary = (
            f"{runtime.state.value} · Step {runtime.active_step_id or '—'} · "
            f"{runtime.reason or runtime.input_reason or 'Simulation'}"
        )
        status_lines = [
            summary,
            *runtime_diagnostic_lines(runtime),
            outputs,
        ]
        self.status_line.setText(summary)
        self.status_line.setToolTip("\n".join(status_lines))
        self.status.setText("\n".join(status_lines))
        self.log.setPlainText("\n".join(f"{event.sequence} · {event.kind.value} · {event.message}" for event in runtime.events))
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
        if runtime.state in (RuntimeState.COMPLETED, RuntimeState.STOPPED, RuntimeState.FAULTED):
            self.timer.stop()
            self._set_running(False)

    def _stop(self) -> None:
        self.timer.stop()
        if self._simulation is not None:
            self._render(self._simulation.stop(self._now()))
        self._set_running(False)

    def _fail(self, exc: Exception) -> None:
        self.timer.stop()
        self.status_line.setText(f"Simulation error · {exc}")
        self.status_line.setToolTip(str(exc))
        try:
            self._stop()
        except Exception as stop_error:
            self.status.setText(f"Simulation stopped after error: {exc}; cleanup: {stop_error}")
        finally:
            self._set_running(False)
            self._error(exc)

    def _error(self, exc: Exception) -> None:
        QMessageBox.warning(self, "SFC", str(exc))

    def closeEvent(self, event) -> None:
        if self.host_controller is not None and self.host_controller.active:
            QMessageBox.information(
                self, "SFC still owns control",
                "Stop the controller SFC before closing this view. An unresolved result retains its lease; use the main Studio connection controls for recovery.",
            )
            event.ignore()
            return
        if not self._discard_allowed():
            event.ignore()
            return
        self._stop()
        if self.host_controller is not None and not self.host_controller.detach():
            event.ignore()
            return
        event.accept()

    def reject(self) -> None:
        # Escape follows the same dirty-edit and active-lease policy as X.
        self.close()
