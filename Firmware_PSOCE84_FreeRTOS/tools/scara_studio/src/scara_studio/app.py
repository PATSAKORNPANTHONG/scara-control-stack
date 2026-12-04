"""SCARA Studio offline-first desktop application entry point."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from threading import Lock

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QFont,
    QFontDatabase,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .build_channel import (
    BUILD_CHANNEL_LABEL,
    SFC_OPERATOR_TEST_AUTHORIZED,
    SFC_OPERATOR_TEST_BACKENDS,
)
from .compiler import compile_project
from .domain import (
    ProgramValidationError,
    execution_mode,
    uses_count_backend,
    validate_execution_mode,
    validate_project,
)
from .execution import CodesysSequenceMode, CodesysSequencePhase, RequestPhase
from .installation_profile import load_installation_profile, save_installation_profile
from .live_eligibility import (
    MAX_LIVE_STATUS_AGE_MS,
    LiveDraftAnalysis,
    analyze_live_draft,
    evaluate_live_eligibility,
)
from .live_monitor import LiveStatus
from .live_runtime_events import LiveRuntimeEventProjector
from .manual_simulation import SimulationManualService
from .models import ProgramPoint, VacuumTool
from .opcua_worker import OpcUaReadOnlyMonitorWorker
from .parameter_commit import SettingsCommitCoordinator, SettingsCommitState
from .parameters import SettingsCandidate, SettingsSnapshot
from .persistence import load_project, save_project
from .profile_preview import evaluate_profile_preview
from .protocol import (
    CAP_RETAINED_SETTINGS,
    CAP_VERIFIED_BINDING,
    ControlRequest,
    Operation,
    crc32_words,
    make_upload_chunks,
    required_capabilities,
)
from .protocol import ActionPhase as PlcActionPhase
from .protocol import ProgramState as PlcProgramState
from .runtime_mapping import resolve_live_source
from .settings import (
    AppPreferences,
    load_preferences,
    save_preferences,
    validate_opcua_endpoint,
)
from .simulation import ProgramState, SimulationBackend, SimulationFault
from .teaching import (
    TeachCaptureError,
    capture_direct_teach_point,
    capture_teach_point,
    direct_teach_capture_block_reason,
    teach_capture_block_reason,
)
from .ui.controller_parameters import (
    ControllerParametersPage,
    is_valid_nonzero_even_generation,
    settings_apply_blocker,
)
from .ui.do_names import do_names_for_display
from .ui.execution_status_panel import ExecutionStatusPanel
from .ui.industrial_theme import apply_role, build_stylesheet, configure_light_palette
from .ui.industrial_workspace import IndustrialWorkspace
from .ui.legacy_telemetry_view import LegacyTelemetryView
from .ui.psoc_direct_panel import DirectPsocPanel
from .ui.project_type_picker import NewProjectDialog, ProjectTypePicker
from .ui.sequence_editor import SequenceEditor
from .ui_text import status_label, translate
from .user_paths import configure_logging, projects_directory
from .upload import UploadRejected

LOGGER = logging.getLogger("scara_studio")
_CODESYS_SEQUENCE_WRITE_OPERATIONS = frozenset({
    Operation.HELLO,
    Operation.HEARTBEAT,
    Operation.RELEASE_SESSION,
    Operation.BEGIN_UPLOAD,
    Operation.UPLOAD_CHUNK,
    Operation.COMMIT_UPLOAD,
    Operation.CANCEL_UPLOAD,
    Operation.RUN,
    Operation.PAUSE,
    Operation.RESUME,
    Operation.STOP,
})


def _application_icon() -> QIcon:
    """Load the bundled SCARA Studio icon for both the app and its main window."""
    icon_path = files("scara_studio").joinpath("data", "scara_studio.ico")
    return QIcon(str(icon_path))


def _load_bundled_example() -> dict:
    raw = files("scara_studio.data").joinpath("example.simulation.json").read_text(encoding="utf-8")
    return json.loads(raw)


def _new_default_document() -> dict:
    return {
        "schema_version": 1,
        "document_id": f"project_{uuid.uuid4().hex[:16]}",
        "name": "Minimal Direct PSoC Program",
        "description": "Minimal starter with a 100 ms delay only; it contains no physical actions.",
        "revision": 1,
        "simulation_only": True,
        "machine_binding": None,
        "execution_mode": "direct_psoc",
        "points": [],
        "tools": [],
        "blocks": [{"id": "wait_initial", "type": "wait_time", "duration_ms": 100}],
        "editor_layout": {"preferred_view": "sequence", "zoom": 1.0},
    }


def _connected_count_profile_target(document: dict, backend_mode: str | None) -> str | None:
    """Return a connected backend profile only when the count recipe is compatible."""
    current_mode = execution_mode(document)
    if backend_mode not in {"codesys", "direct_psoc"} or backend_mode == current_mode:
        return None

    candidate = copy.deepcopy(document)
    if backend_mode == "codesys" and current_mode == "direct_psoc":
        candidate["execution_mode"] = "codesys"
        candidate["codesys_execution"] = "encoder_counts"
    elif (
        backend_mode == "direct_psoc"
        and current_mode == "codesys"
        and candidate.get("codesys_execution") == "encoder_counts"
    ):
        candidate["execution_mode"] = "direct_psoc"
        candidate.pop("codesys_execution", None)
    else:
        return None

    # This check decides whether the same count blocks can use the other
    # profile. Physical eligibility and damaged-channel gates still run at Run.
    candidate["simulation_only"] = False
    try:
        validated = validate_project(candidate)
    except (ProgramValidationError, TypeError, ValueError):
        return None
    if validate_execution_mode(
        validated, backend_mode, damaged_do_channels=(),
        allow_hosted_codesys_count_payload_estimate=True,
    ):
        return None
    return backend_mode


def _configure_ui_font(app: QApplication, language: str = "en") -> str:
    """Use installed Windows UI fonts, including a family with Thai glyphs."""
    windows_dir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    families = set(QFontDatabase.families())
    for filename, expected_family in (("segoeui.ttf", "Segoe UI"), ("tahoma.ttf", "Tahoma")):
        if expected_family in families:
            continue
        font_path = windows_dir / "Fonts" / filename
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            if font_id >= 0:
                families.update(QFontDatabase.applicationFontFamilies(font_id))

    preferred = "Tahoma" if language == "th" else "Segoe UI"
    if preferred not in families:
        preferred = "Tahoma" if "Tahoma" in families else ("Segoe UI" if "Segoe UI" in families else app.font().family())
    app.setFont(QFont(preferred, 10))
    return preferred


def _enum_label(enum_type, value: int) -> str:
    try:
        return enum_type(value).name
    except ValueError:
        return f"UNKNOWN({value})"


def _new_opcua_control_client(endpoint: str):
    """Construct the separate validated control session, never the read-only monitor."""
    from .opcua_control import OpcUaControlClient

    return OpcUaControlClient(endpoint)


def _new_opcua_control_service(client):
    from .opcua_control import OpcUaControlService

    return OpcUaControlService(client)


class PosePreview(QWidget):
    """Endpoint-only preview; intentionally not a kinematic or safety checker."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pose_mm = (0.0, 0.0, 0.0)
        self.language = "en"
        self.setMinimumHeight(320)

    def set_language(self, language: str):
        self.language = language
        self.update()

    def set_pose(self, pose_mm):
        self.pose_mm = pose_mm
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), Qt.GlobalColor.white)
        rect = self.rect().adjusted(22, 28, -22, -28)
        painter.setPen(QPen(Qt.GlobalColor.lightGray, 1))
        for step in range(1, 10):
            x = rect.left() + rect.width() * step / 10
            y = rect.top() + rect.height() * step / 10
            painter.drawLine(int(x), rect.top(), int(x), rect.bottom())
            painter.drawLine(rect.left(), int(y), rect.right(), int(y))
        painter.setPen(QPen(Qt.GlobalColor.darkGray, 1))
        painter.drawLine(rect.left(), rect.center().y(), rect.right(), rect.center().y())
        painter.drawLine(rect.center().x(), rect.top(), rect.center().x(), rect.bottom())
        painter.drawText(8, 18, translate("preview.graph_label", self.language))
        painter.drawText(rect.left(), rect.bottom() + 18, "-250")
        painter.drawText(rect.right() - 30, rect.bottom() + 18, "+250")

        x_mm, y_mm, _z_mm = self.pose_mm
        px = rect.center().x() + max(-250.0, min(250.0, x_mm)) / 250 * rect.width() / 2
        py = rect.center().y() - max(-250.0, min(250.0, y_mm)) / 250 * rect.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(Qt.GlobalColor.darkGreen)
        painter.drawEllipse(int(px) - 7, int(py) - 7, 14, 14)
        painter.setPen(QPen(Qt.GlobalColor.darkGreen, 1))


class MainWindow(QMainWindow):
    def __init__(self, *, settings_path: str | Path | None = None):
        super().__init__()
        self.setWindowIcon(_application_icon())
        loaded_preferences = load_preferences(settings_path)
        self._settings_path = settings_path
        self._layout_settings = (
            QSettings(str(Path(settings_path).with_name("scara-studio-layout.ini")), QSettings.Format.IniFormat)
            if settings_path is not None
            else QSettings("SCARA Studio", "SCARA Studio")
        )
        self._settings_can_persist = loaded_preferences.can_persist
        self._preferences = loaded_preferences.preferences
        self._damaged_do_channels = frozenset(self._preferences.damaged_do_channels)
        self.language = self._preferences.language
        self._localized_controls = []
        ui_font = _configure_ui_font(QApplication.instance(), self.language)
        configure_light_palette(QApplication.instance())
        self.setWindowTitle(translate("app.title", self.language))
        self.setMinimumSize(800, 480)
        screen = QApplication.primaryScreen()
        compact_display = False
        if screen is not None:
            available = screen.availableGeometry().size()
            compact_display = available.width() < 1000 or available.height() < 700
            initial_width = min(1450, int(available.width() * 0.92))
            initial_height = min(920, int(available.height() * 0.90))
        else:
            initial_width, initial_height = 1450, 920
        self._compact_display = compact_display
        self._initial_window_size = (max(800, initial_width), max(480, initial_height))
        self.resize(*self._initial_window_size)
        self.setStyleSheet(build_stylesheet(ui_font))
        self.document = _new_default_document()
        self._sequence_document = self.document
        self._saved_teach_points_by_id: dict[str, dict] = {}
        self._sequence_saved_teach_points_by_id: dict[str, dict] = {}
        self._sfc_saved_teach_points_by_id: dict[str, dict] = {}
        self.file_path: Path | None = None
        self._sequence_file_path: Path | None = None
        self.program_kind = "welcome"
        self._sfc_workbench = None
        self.simulation = SimulationBackend()
        self.simulation.connect()
        self.manual_simulation = SimulationManualService(self.simulation)
        self.monitor_worker: OpcUaReadOnlyMonitorWorker | None = None
        # Both status and I/O telemetry arrive from the same OPC UA frame.
        self.legacy_telemetry_worker: OpcUaReadOnlyMonitorWorker | None = None
        self._monitor_requested = False
        self._legacy_telemetry_requested = False
        self._monitor_connected = False
        self._profile_export_pending = False
        self._installation_profile: dict | None = None
        self._installation_profile_path: Path | None = None
        self._installation_profile_load_error: str | None = None
        self._profile_preview_report = None
        self._last_legacy_telemetry_received_monotonic: float | None = None
        self._last_legacy_telemetry_error: str | None = None
        self._latest_legacy_telemetry = None
        self._controller_settings_snapshot: SettingsSnapshot | None = None
        self._settings_read_pending = False
        self._settings_readback_pending = False
        self._settings_transaction_active = False
        self._settings_reconciliation_required = False
        self._settings_authorized_requests: set[ControlRequest] = set()
        self._settings_coordinator: SettingsCommitCoordinator | None = None
        self._settings_transaction_candidate: SettingsCandidate | None = None
        self._settings_expected_boot_id: int | None = None
        self._settings_last_state_text: str | None = None
        self._last_live_received_monotonic: float | None = None
        self._last_monitor_error: str | None = None
        self._latest_live_status = None
        self._last_captured_teach_point_id: str | None = None
        self._live_source_map_detail = ""
        self._live_compile_cache_key: tuple[str, int] | None = None
        self._live_compile_cache = None
        self._live_runtime_event_projector = LiveRuntimeEventProjector()
        self._codesys_sequence_mode = None
        self._codesys_authorized_requests: set[ControlRequest] = set()
        self._codesys_authorized_requests_lock = Lock()
        self._codesys_sequence_gate_open = False
        self._codesys_required_capabilities = 0
        self._codesys_sequence_request_published = False
        self._codesys_sequence_request_may_have_reached_plc = False
        self._codesys_sequence_outcome_unknown: str | None = None
        self._sequence_document_locked = False
        self._direct_sequence_state = "idle"
        self._direct_last_active_node_id: str | None = None
        self._live_source_block_id: str | None = None
        self._live_draft_analysis_key: tuple[str, int] | None = None
        self._live_draft_analysis: LiveDraftAnalysis | None = None
        self._live_details_base = translate("monitor.no_snapshot", self.language)
        self.snapshot = self.simulation.snapshot()
        self._shown_event_sequence = 0

        central = QWidget(self)
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(4, 4, 4, 2)
        central_layout.setSpacing(0)

        self.buttons: dict[str, QPushButton] = {}
        for key, slot in (
            ("new", self.new_project), ("open", self.open_project), ("save", self.save_project),
            ("validate", self.validate), ("compile", self.compile_preview),
            ("run", self.run_simulation), ("step", self.step_simulation),
            ("pause", self.toggle_pause), ("stop", self.stop_simulation), ("reset", self.reset_simulation),
        ):
            button = QPushButton(translate(f"button.{key}", self.language), self)
            button.setAccessibleName(translate(f"button.{key}", self.language))
            button.clicked.connect(slot)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setToolTip(self._workspace_copy(f"tooltip_{key}"))
            self.buttons[key] = button
        self.buttons["run"].setObjectName("primary")
        self.buttons["stop"].setObjectName("stop")

        self.file_toolbar = QToolBar(self._workspace_copy("toolbar_file"), self)
        self.file_toolbar.setObjectName("fileToolbar")
        self.file_toolbar.setMovable(False)
        self.file_toolbar.setFloatable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.file_toolbar)
        for key in ("new", "open", "save"):
            self.file_toolbar.addWidget(self.buttons[key])

        self.program_toolbar = QToolBar(self._workspace_copy("toolbar_program"), self)
        self.program_toolbar.setObjectName("programToolbar")
        self.program_toolbar.setMovable(False)
        self.program_toolbar.setFloatable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.program_toolbar)
        self.program_toolbar.addSeparator()
        for key in ("validate", "compile"):
            self.program_toolbar.addWidget(self.buttons[key])
        self.sequence_execute_button = QPushButton(
            "Run sequence" if self.language == "en" else "เริ่มลำดับงาน", self
        )
        self.sequence_execute_button.setObjectName("runSequence")
        self.sequence_execute_button.setAccessibleName(self.sequence_execute_button.text())
        self.sequence_execute_button.setToolTip(
            "Run the selected sequence in the selected execution mode; physical modes require explicit confirmation."
            if self.language == "en" else
            "เริ่มลำดับงานตามโหมดที่เลือก โหมดเครื่องจริงต้องยืนยันก่อนทุกครั้ง"
        )
        self.sequence_execute_button.clicked.connect(self._run_active_program)
        self.sequence_execute_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.program_toolbar.addWidget(self.sequence_execute_button)

        self.simulation_toolbar = QToolBar(self._workspace_copy("toolbar_simulation"), self)
        self.simulation_toolbar.setObjectName("simulationToolbar")
        self.simulation_toolbar.setMovable(False)
        self.simulation_toolbar.setFloatable(False)
        for key in ("run", "step", "pause", "stop", "reset"):
            self.simulation_toolbar.addWidget(self.buttons[key])

        self.workspace_tabs = QTabWidget(central)
        self.workspace_tabs.setObjectName("workspaceTabs")
        self.workspace_tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.workspace_tabs.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        central_layout.addWidget(self.workspace_tabs, 1)

        self.program_workspace = QWidget(self.workspace_tabs)
        self.program_workspace.setObjectName("programWorkspace")
        program_layout = QVBoxLayout(self.program_workspace)
        program_layout.setContentsMargins(6, 6, 6, 6)

        self.program_stack = QStackedWidget(self.program_workspace)
        self.program_stack.setObjectName("programKindStack")
        program_layout.addWidget(self.program_stack, 1)

        self.project_type_picker = ProjectTypePicker(
            self.program_stack, language=self.language
        )
        self.project_type_picker.kind_selected.connect(self._create_project_of_kind)
        self.project_type_picker.open_requested.connect(self.open_project)
        self.program_stack.addWidget(self.project_type_picker)

        self.sequence_workspace = QWidget(self.program_stack)
        self.sequence_workspace.setObjectName("sequenceWorkspace")
        sequence_layout = QVBoxLayout(self.sequence_workspace)
        sequence_layout.setContentsMargins(0, 0, 0, 0)

        self.program_controls = QWidget(self.sequence_workspace)
        self.program_controls.setObjectName("programControls")
        program_controls_layout = QHBoxLayout(self.program_controls)
        program_controls_layout.setContentsMargins(0, 0, 0, 0)
        self.program_connect_button = QPushButton(self.program_controls)
        self.program_disconnect_button = QPushButton(self.program_controls)
        self.program_arm_button = QPushButton(self.program_controls)
        self.program_disarm_button = QPushButton(self.program_controls)
        self.program_reset_fault_button = QPushButton(self.program_controls)
        self.program_control_status_label = QLabel(self.program_controls)
        self.program_control_status_label.setObjectName("programControlStatus")
        self.program_control_status_label.setWordWrap(True)
        for button in (
            self.program_connect_button,
            self.program_disconnect_button,
            self.program_arm_button,
            self.program_disarm_button,
            self.program_reset_fault_button,
        ):
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            program_controls_layout.addWidget(button)
        program_controls_layout.addWidget(self.program_control_status_label, 1)
        sequence_layout.addWidget(self.program_controls, 0)

        self.program_relay_recovery_row = QWidget(self.sequence_workspace)
        self.program_relay_recovery_row.setObjectName("sequenceRelayRecoveryRow")
        relay_recovery_layout = QHBoxLayout(self.program_relay_recovery_row)
        relay_recovery_layout.setContentsMargins(0, 0, 0, 0)
        relay_recovery_layout.setSpacing(6)
        self.program_relay_recovery_status = QLabel(self.program_relay_recovery_row)
        self.program_relay_recovery_status.setObjectName("sequenceRelayRecoveryStatus")
        self.program_relay_recovery_status.setWordWrap(True)
        self.program_relay_recovery_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.program_relay_recovery_button = QPushButton(self.program_relay_recovery_row)
        self.program_relay_recovery_button.setObjectName("sequenceRelayRecoveryButton")
        self.program_relay_recovery_button.setMinimumHeight(32)
        self.program_relay_recovery_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        apply_role(self.program_relay_recovery_button, "secondary")
        relay_recovery_layout.addWidget(self.program_relay_recovery_status, 1)
        relay_recovery_layout.addWidget(self.program_relay_recovery_button)
        sequence_layout.addWidget(self.program_relay_recovery_row, 0)
        self.program_relay_recovery_row.hide()

        self.editor = SequenceEditor(self.document, self.sequence_workspace, language=self.language)
        self.editor.set_damaged_do_channels(self._damaged_do_channels)
        sequence_layout.addWidget(self.editor, 1)
        self.execution_status_panel = ExecutionStatusPanel(self.language, self.sequence_workspace)
        self.execution_status_panel.stop_requested.connect(self.stop_sequence)
        sequence_layout.addWidget(self.execution_status_panel, 0)
        self.program_stack.addWidget(self.sequence_workspace)
        self.workspace_tabs.addTab(self.program_workspace, self._workspace_copy("workspace_program"))

        self.simulation_workspace = QWidget(self.workspace_tabs)
        self.simulation_workspace.setObjectName("simulationWorkspace")
        simulation_layout = QVBoxLayout(self.simulation_workspace)
        simulation_layout.setContentsMargins(6, 4, 6, 6)
        simulation_layout.setSpacing(6)
        simulation_layout.addWidget(self.simulation_toolbar)
        safety = self._label("safety.offline", self.simulation_workspace)
        safety.setObjectName("safetyNote")
        safety.setWordWrap(True)
        simulation_layout.addWidget(safety)

        self.right_tabs = QTabWidget(self.simulation_workspace)
        self.right_tabs.setObjectName("simulationViews")
        self.right_tabs.setMinimumSize(0, 0)
        virtual_cell_page = QWidget(self.right_tabs)
        virtual_cell_layout = QHBoxLayout(virtual_cell_page)
        virtual_cell_layout.setContentsMargins(6, 6, 6, 6)
        virtual_cell_splitter = QSplitter(Qt.Orientation.Horizontal, virtual_cell_page)
        virtual_cell_layout.addWidget(virtual_cell_splitter)

        preview_panel = QWidget(virtual_cell_splitter)
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(4, 4, 4, 4)
        preview_layout.addWidget(self._label("preview.title", preview_panel))
        self.pose_view = PosePreview(preview_panel)
        self.pose_view.setMinimumHeight(220)
        preview_layout.addWidget(self.pose_view, 1)
        self.position_summary = QLabel("X 0.000 · Y 0.000 · Z 0.000 mm", preview_panel)
        self.position_summary.setMinimumHeight(30)
        preview_layout.addWidget(self.position_summary)
        outputs_note = self._label("preview.outputs_note", preview_panel)
        outputs_note.setWordWrap(True)
        preview_layout.addWidget(outputs_note)
        self.action_status = QLabel(translate("preview.action_idle", self.language), preview_panel)
        self.action_status.setObjectName("statusCard")
        self.action_status.setWordWrap(True)
        preview_layout.addWidget(self.action_status)

        simulation_controls = self._group_box("simulation.inputs", virtual_cell_splitter)
        simulation_controls_layout = QVBoxLayout(simulation_controls)
        di_grid = QGridLayout()
        di_grid.setHorizontalSpacing(12)
        di_grid.setVerticalSpacing(8)
        self.di_checkboxes: list[QCheckBox] = []
        for channel in range(1, 17):
            checkbox = QCheckBox(f"{translate('label.digital_input', self.language)}{channel}", simulation_controls)
            checkbox.toggled.connect(lambda value, ch=channel: self._set_virtual_di(ch, value))
            self.di_checkboxes.append(checkbox)
            di_grid.addWidget(checkbox, (channel - 1) // 4, (channel - 1) % 4)
        simulation_controls_layout.addLayout(di_grid)
        fault_box = QGroupBox(simulation_controls)
        fault_box.setTitle(self._workspace_copy("virtual_faults"))
        fault_layout = QVBoxLayout(fault_box)
        fault_row = QHBoxLayout()
        self.fault_node_combo = QComboBox(fault_box)
        self.fault_type_combo = QComboBox(fault_box)
        for fault in SimulationFault:
            self.fault_type_combo.addItem(translate(f"fault.{fault.value}", self.language), fault.value)
        self.inject_fault_button = QPushButton(translate("button.fault_queue", self.language), fault_box)
        self._localize(self.inject_fault_button, "setText", "button.fault_queue")
        self.inject_fault_button.clicked.connect(self._queue_simulation_fault)
        fault_row.addWidget(self.fault_node_combo, 2)
        fault_row.addWidget(self.fault_type_combo, 1)
        fault_layout.addLayout(fault_row)
        fault_layout.addWidget(self._label("simulation.next_node", fault_box))
        fault_buttons = QHBoxLayout()
        self.clear_faults_button = QPushButton(translate("button.fault_clear", self.language), fault_box)
        self._localize(self.clear_faults_button, "setText", "button.fault_clear")
        self.clear_faults_button.clicked.connect(self._clear_simulation_faults)
        fault_buttons.addWidget(self.inject_fault_button)
        fault_buttons.addWidget(self.clear_faults_button)
        fault_layout.addLayout(fault_buttons)
        simulation_controls_layout.addWidget(fault_box)

        manual_preview = self._group_box("manual.title", virtual_cell_splitter)
        manual_preview_layout = QVBoxLayout(manual_preview)
        jog_row = QGridLayout()
        jog_row.setHorizontalSpacing(8)
        jog_row.setVerticalSpacing(6)
        increment_label = self._label("manual.increment", manual_preview)
        increment_label.setWordWrap(True)
        jog_row.addWidget(increment_label, 0, 0, 1, 2)
        self.manual_jog_step = QDoubleSpinBox(manual_preview)
        self.manual_jog_step.setRange(0.1, 100.0)
        self.manual_jog_step.setDecimals(1)
        self.manual_jog_step.setSingleStep(1.0)
        self.manual_jog_step.setValue(10.0)
        self.manual_jog_step.setObjectName("manualJogStep")
        jog_row.addWidget(self.manual_jog_step, 1, 0, 1, 2)
        self.manual_jog_buttons: list[QPushButton] = []
        for axis, axis_name in enumerate("XYZ"):
            minus = QPushButton(f"{axis_name} −", manual_preview)
            plus = QPushButton(f"{axis_name} +", manual_preview)
            minus.setObjectName(f"manualJog{axis_name}Minus")
            plus.setObjectName(f"manualJog{axis_name}Plus")
            minus.setAccessibleName(f"Virtual {axis_name} jog minus")
            plus.setAccessibleName(f"Virtual {axis_name} jog plus")
            minus.clicked.connect(lambda _checked=False, ax=axis: self._manual_jog(ax, -1))
            plus.clicked.connect(lambda _checked=False, ax=axis: self._manual_jog(ax, 1))
            jog_row.addWidget(minus, axis + 2, 0)
            jog_row.addWidget(plus, axis + 2, 1)
            self.manual_jog_buttons.extend((minus, plus))
        manual_preview_layout.addLayout(jog_row)
        self.set_preview_origin_button = QPushButton(translate("button.preview_origin", self.language), manual_preview)
        self._localize(self.set_preview_origin_button, "setText", "button.preview_origin")
        self.set_preview_origin_button.setObjectName("setVirtualPreviewOrigin")
        self.set_preview_origin_button.clicked.connect(self._set_virtual_preview_origin)
        manual_preview_layout.addWidget(self.set_preview_origin_button)
        self.manual_preview_status = QLabel(translate("manual.safety", self.language), manual_preview)
        self._manual_preview_status_key = "manual.safety"
        self._localize(self.manual_preview_status, "setText", "manual.safety")
        self.manual_preview_status.setWordWrap(True)
        self.manual_preview_status.setStyleSheet("color:#6f3d00;background:#fff4db;padding:6px")
        manual_preview_layout.addWidget(self.manual_preview_status)

        do_grid = QGridLayout()
        do_grid.setHorizontalSpacing(12)
        do_grid.setVerticalSpacing(8)
        self.virtual_do_checkboxes: list[QCheckBox] = []
        for channel in range(1, 17):
            checkbox = QCheckBox(f"{translate('label.digital_output_virtual', self.language)}{channel}", manual_preview)
            checkbox.setObjectName(f"virtualDO{channel}")
            checkbox.toggled.connect(lambda value, ch=channel: self._set_virtual_do(ch, value))
            self.virtual_do_checkboxes.append(checkbox)
            do_grid.addWidget(checkbox, (channel - 1) // 2, (channel - 1) % 2)
        manual_output_note = self._label("manual.output_note", manual_preview)
        manual_output_note.setWordWrap(True)
        manual_preview_layout.addWidget(manual_output_note)
        manual_preview_layout.addLayout(do_grid)

        virtual_cell_splitter.addWidget(preview_panel)
        virtual_cell_splitter.addWidget(simulation_controls)
        manual_scroll = QScrollArea(virtual_cell_splitter)
        manual_scroll.setWidgetResizable(True)
        manual_scroll.setWidget(manual_preview)
        virtual_cell_splitter.addWidget(manual_scroll)
        virtual_cell_splitter.setChildrenCollapsible(False)
        virtual_cell_splitter.setSizes([420, 420, 420])
        for panel, minimum in ((preview_panel, 250), (simulation_controls, 250), (manual_preview, 250)):
            panel.setMinimumWidth(minimum)
        self.right_tabs.addTab(virtual_cell_page, translate("tab.virtual_cell", self.language))
        self.simulation_view_scroll = QScrollArea(self.simulation_workspace)
        self.simulation_view_scroll.setObjectName("simulationViewScroll")
        self.simulation_view_scroll.setWidgetResizable(True)
        self.simulation_view_scroll.setMinimumSize(0, 0)
        self.simulation_view_scroll.setWidget(self.right_tabs)
        simulation_layout.addWidget(self.simulation_view_scroll, 1)
        # Keep simulator widgets available to legacy/internal APIs without
        # letting this non-tab child cover the single-page Program workspace.
        self.simulation_workspace.hide()

        self.monitor_workspace = QWidget(self.workspace_tabs)
        self.monitor_workspace.setObjectName("monitorWorkspace")
        monitor_layout = QVBoxLayout(self.monitor_workspace)
        monitor_layout.setContentsMargins(6, 6, 6, 6)
        self.monitor_tabs = QTabWidget(self.monitor_workspace)
        self.monitor_tabs.setObjectName("monitorTabs")
        monitor_layout.addWidget(self.monitor_tabs, 1)

        monitor_live_page = QWidget(self.monitor_tabs)
        monitor_live_layout = QVBoxLayout(monitor_live_page)
        monitor_live_layout.setContentsMargins(10, 10, 10, 10)
        endpoint_group = QGroupBox(self._workspace_copy("controller_endpoint"), monitor_live_page)
        endpoint_controls = QGridLayout(endpoint_group)
        endpoint_controls.setHorizontalSpacing(10)
        endpoint_controls.setVerticalSpacing(8)
        opcua_endpoint_label = QLabel("OPC UA endpoint", endpoint_group)
        self.opcua_endpoint_edit = QLineEdit(self._preferences.opcua_endpoint, endpoint_group)
        self.opcua_endpoint_edit.setObjectName("opcuaEndpoint")
        self.opcua_endpoint_edit.setPlaceholderText("opc.tcp://127.0.0.1:4840")
        self.opcua_endpoint_edit.setToolTip(
            "Anonymous SecurityNone is limited to localhost or loopback IP addresses."
        )
        endpoint_controls.addWidget(opcua_endpoint_label, 0, 0)
        endpoint_controls.addWidget(self.opcua_endpoint_edit, 0, 1, 1, 7)

        self.connect_monitor_button = QPushButton(translate("button.monitor_connect", self.language), endpoint_group)
        self._localize(self.connect_monitor_button, "setText", "button.monitor_connect")
        self.connect_monitor_button.clicked.connect(self.connect_monitor)
        self.disconnect_monitor_button = QPushButton(translate("button.monitor_disconnect", self.language), endpoint_group)
        self._localize(self.disconnect_monitor_button, "setText", "button.monitor_disconnect")
        self.disconnect_monitor_button.setEnabled(False)
        self.disconnect_monitor_button.clicked.connect(self.disconnect_monitor)
        self.export_profile_button = QPushButton(translate("button.profile_export", self.language), endpoint_group)
        self.export_profile_button.setObjectName("exportInstallationProfile")
        self._localize(self.export_profile_button, "setText", "button.profile_export")
        self.export_profile_button.setEnabled(False)
        self.export_profile_button.clicked.connect(self.export_installation_profile)
        monitor_button_row = QHBoxLayout()
        monitor_button_row.setSpacing(8)
        monitor_button_row.addWidget(self.connect_monitor_button)
        monitor_button_row.addWidget(self.disconnect_monitor_button)
        monitor_button_row.addWidget(self.export_profile_button)
        endpoint_controls.addLayout(monitor_button_row, 1, 0, 1, 8)
        monitor_live_layout.addWidget(endpoint_group)

        self.live_status_label = QLabel(translate("monitor.disconnected", self.language), monitor_live_page)
        self.live_status_label.setWordWrap(True)
        self.live_status_label.setStyleSheet("font-weight:700;padding:5px 2px")
        self.live_status_details = QLabel(translate("monitor.no_snapshot", self.language), monitor_live_page)
        self.live_status_details.setWordWrap(True)
        self.live_status_details.setStyleSheet("color:#475467")
        self.live_precheck_label = self._label("live_precheck.waiting", monitor_live_page)
        self.live_precheck_label.setObjectName("livePrecheck")
        self.live_precheck_label.setWordWrap(True)
        self.live_precheck_label.setStyleSheet(
            "color:#6f3d00;background:#fff4db;border:1px solid #e5c37b;padding:7px;font-weight:600"
        )
        monitor_live_layout.addWidget(self.live_status_label)
        monitor_live_layout.addWidget(self.live_status_details)
        monitor_live_layout.addWidget(self.live_precheck_label)
        monitor_safety = self._label("safety.monitor", monitor_live_page)
        monitor_safety.setWordWrap(True)
        monitor_safety.setStyleSheet("color:#344054;background:#e9f2f8;border:1px solid #bfd3e2;padding:7px")
        monitor_live_layout.addWidget(monitor_safety)
        monitor_live_layout.addStretch(1)
        self.monitor_tabs.addTab(monitor_live_page, self._workspace_copy("monitor_status_tab"))

        self.legacy_telemetry_view = LegacyTelemetryView(
            self.monitor_tabs, external_connection=True
        )
        self.legacy_telemetry_view.status_label.setText(
            "OPC UA TELEMETRY · Connect the read-only monitor above to show controller I/O."
        )
        self.legacy_telemetry_view.status_label.setToolTip(
            "Read-only telemetry is included in the OPC UA monitor frame."
        )
        self.legacy_telemetry_scroll = QScrollArea(self.monitor_tabs)
        self.legacy_telemetry_scroll.setObjectName("legacyTelemetryScroll")
        self.legacy_telemetry_scroll.setWidgetResizable(True)
        self.legacy_telemetry_scroll.setWidget(self.legacy_telemetry_view)
        self.monitor_tabs.addTab(self.legacy_telemetry_scroll, "I/O & Trends")

        profile_page = QWidget(self.monitor_tabs)
        profile_layout = QVBoxLayout(profile_page)
        profile_layout.setContentsMargins(10, 10, 10, 10)
        profile_preview = QGroupBox(self._profile_preview_copy("title"), profile_page)
        self.profile_preview_group = profile_preview
        profile_preview.setObjectName("installationProfilePreview")
        profile_preview_layout = QVBoxLayout(profile_preview)
        profile_load_row = QHBoxLayout()
        self.load_profile_button = QPushButton(self._profile_preview_copy("load"), profile_preview)
        self.load_profile_button.setObjectName("loadInstallationProfile")
        self.load_profile_button.clicked.connect(self.load_profile_for_preview)
        self.profile_preview_status = QLabel(self._profile_preview_copy("missing"), profile_preview)
        self.profile_preview_status.setObjectName("profilePreviewStatus")
        self.profile_preview_status.setWordWrap(True)
        profile_load_row.addWidget(self.load_profile_button)
        profile_load_row.addWidget(self.profile_preview_status, 1)
        profile_preview_layout.addLayout(profile_load_row)
        self.profile_preview_path = QLabel(self._profile_preview_copy("no_path"), profile_preview)
        self.profile_preview_path.setObjectName("profilePreviewPath")
        self.profile_preview_path.setWordWrap(True)
        profile_preview_layout.addWidget(self.profile_preview_path)
        self.profile_preview_issues = QLabel(self._profile_preview_copy("no_checks"), profile_preview)
        self.profile_preview_issues.setObjectName("profilePreviewIssues")
        self.profile_preview_issues.setWordWrap(True)
        profile_preview_layout.addWidget(self.profile_preview_issues)
        self.profile_preview_advisory = QLabel(self._profile_preview_copy("advisory"), profile_preview)
        self.profile_preview_advisory.setObjectName("profilePreviewAdvisory")
        self.profile_preview_advisory.setWordWrap(True)
        self.profile_preview_advisory.setStyleSheet(
            "color:#6f3d00;background:#fff4db;border:1px solid #e5c37b;padding:7px;font-weight:600"
        )
        profile_preview_layout.addWidget(self.profile_preview_advisory)
        profile_binding_row = QHBoxLayout()
        self.bind_profile_button = QPushButton(self._profile_preview_copy("bind_button"), profile_preview)
        self.bind_profile_button.setObjectName("bindInstallationProfile")
        self.bind_profile_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.bind_profile_button.setEnabled(False)
        self.bind_profile_button.clicked.connect(self.bind_profile_to_document)
        self.profile_binding_status = QLabel(self._profile_preview_copy("binding_unavailable").format(
            reason=self._profile_preview_copy("binding_reason_profile_missing")
        ), profile_preview)
        self.profile_binding_status.setObjectName("profileBindingStatus")
        self.profile_binding_status.setWordWrap(True)
        profile_binding_row.addWidget(self.bind_profile_button)
        profile_binding_row.addWidget(self.profile_binding_status, 1)
        profile_preview_layout.addLayout(profile_binding_row)
        profile_layout.addWidget(profile_preview)

        profile_layout.addStretch(1)
        self.monitor_tabs.addTab(profile_page, self._workspace_copy("profile_teach_tab"))

        self.controller_parameters_page = ControllerParametersPage(
            self.monitor_tabs, language=self.language
        )
        self.controller_parameters_page.set_apply_gate_provider(
            self._current_settings_apply_blocker
        )
        self.controller_parameters_page.read_requested.connect(self._request_controller_settings)
        self.controller_parameters_page.apply_requested.connect(self._begin_settings_apply)
        self.monitor_tabs.addTab(
            self.controller_parameters_page,
            self._workspace_copy("controller_parameters_tab"),
        )
        self.workspace_tabs.addTab(self.monitor_workspace, self._workspace_copy("workspace_monitor"))

        from .ui.teach_workspace import build_teach_workspace
        build_teach_workspace(self)

        self.physical_workspace = QWidget(self.workspace_tabs)
        self.physical_workspace.setObjectName("physicalControlsWorkspace")
        physical_workspace_layout = QVBoxLayout(self.physical_workspace)
        physical_workspace_layout.setContentsMargins(12, 12, 12, 12)
        physical_controls = self._group_box("physical.title", self.physical_workspace)
        physical_controls.setObjectName("physicalManualControls")
        physical_controls_layout = QVBoxLayout(physical_controls)
        physical_disabled_reason = self._label("physical.disabled_reason", physical_controls)
        physical_disabled_reason.setObjectName("physicalControlsDisabledReason")
        physical_disabled_reason.setWordWrap(True)
        physical_disabled_reason.setStyleSheet(
            "color:#6f3d00;background:#fff4db;border:1px solid #e5c37b;padding:7px;font-weight:600"
        )
        physical_controls_layout.addWidget(physical_disabled_reason)
        self.physical_manual_buttons: list[QPushButton] = []
        home_offset = QPushButton(translate("physical.home_offset", self.language), physical_controls)
        home_offset.setObjectName("physicalHomeOffset")
        home_offset.setEnabled(False)
        self._localize(home_offset, "setText", "physical.home_offset")
        self.physical_manual_buttons.append(home_offset)
        physical_controls_layout.addWidget(home_offset)
        joint_jog_grid = QGridLayout()
        for axis_index, axis in enumerate(("j1", "j2", "j3"), start=1):
            for direction, column in (("minus", 1), ("plus", 2)):
                key = f"physical.{axis}_{direction}"
                button = QPushButton(translate(key, self.language), physical_controls)
                button.setObjectName(f"physical{axis.upper()}Jog{direction.title()}")
                button.setEnabled(False)
                self._localize(button, "setText", key)
                self.physical_manual_buttons.append(button)
                joint_jog_grid.addWidget(button, axis_index - 1, column)
        physical_controls_layout.addLayout(joint_jog_grid)
        drive_row = QHBoxLayout()
        for key, object_name in (
            ("physical.drive_enable", "physicalDriveEnable"),
            ("physical.drive_disable", "physicalDriveDisable"),
        ):
            button = QPushButton(translate(key, self.language), physical_controls)
            button.setObjectName(object_name)
            button.setEnabled(False)
            self._localize(button, "setText", key)
            self.physical_manual_buttons.append(button)
            drive_row.addWidget(button)
        physical_controls_layout.addLayout(drive_row)
        physical_workspace_layout.addWidget(physical_controls)
        physical_workspace_layout.addStretch(1)
        self.workspace_tabs.addTab(self.physical_workspace, self._workspace_copy("workspace_physical"))
        self.direct_psoc_panel = DirectPsocPanel(
            self.workspace_tabs,
            can_connect=lambda: not (
                self._monitor_requested or self._legacy_telemetry_requested
            ),
            settings=self._layout_settings,
        )
        self.direct_psoc_panel.set_language(self.language)
        self.direct_psoc_panel.payload_estimate_display_changed.connect(
            self.editor.set_payload_estimate_text
        )
        self.direct_psoc_panel.payload_presence_display_changed.connect(
            self.editor.set_payload_presence_text
        )
        self.editor.set_payload_estimate_text(
            self.direct_psoc_panel.payload_estimate_label.text(),
            self.direct_psoc_panel.payload_estimate_details_label.text(),
        )
        self.editor.set_payload_presence_text(
            self.direct_psoc_panel.payload_presence_label.text()
        )
        self.direct_psoc_panel.teach_drive_state_changed.connect(
            self._refresh_teach_drive_controls
        )
        self.teach_drive_controls.release_requested.connect(
            lambda mask: self._request_teach_drive_state(False, mask)
        )
        self.teach_drive_controls.hold_requested.connect(
            lambda mask: self._request_teach_drive_state(True, mask)
        )
        self.teach_drive_controls.selection_changed.connect(
            lambda _mask: self._refresh_teach_drive_controls()
        )
        self.direct_psoc_panel.set_damaged_do_channels(self._damaged_do_channels)
        self.direct_psoc_panel.damaged_do_channels_changed.connect(
            self._do_hardware_status_changed
        )
        self.direct_psoc_panel.status_changed.connect(self._direct_status_changed)
        self.direct_psoc_panel.connection_changed.connect(self._direct_connection_changed)
        self.direct_psoc_panel.relay_recovery_state_changed.connect(
            self._direct_sequence_relay_recovery_state_changed
        )
        self.program_relay_recovery_button.clicked.connect(
            self.direct_psoc_panel._resume_relay_recovery
        )
        self._direct_relay_recovery_pending = False
        self._direct_relay_recovery_ready = False
        self._direct_relay_recovery_message = ""
        self._refresh_direct_sequence_relay_recovery_ui()
        direct_sequence_status = getattr(self.direct_psoc_panel, "sequence_status_changed", None)
        if direct_sequence_status is not None:
            direct_sequence_status.connect(self._direct_sequence_status_received)
        self.workspace_tabs.addTab(
            self.direct_psoc_panel,
            "ทดสอบ PSoC โดยตรง" if self.language == "th" else "Direct PSoC Test",
        )

        self.program_connect_button.clicked.connect(self._program_connect_control)
        self.program_disconnect_button.clicked.connect(self._program_disconnect_control)
        self.program_arm_button.clicked.connect(self._program_arm_controls)
        self.program_disarm_button.clicked.connect(self._program_disarm_controls)
        self.program_reset_fault_button.clicked.connect(self._program_reset_fault)

        self.setCentralWidget(central)

        self.program_status = QLabel("PROGRAM · READY", self)
        self.robot_status = QLabel("ROBOT · VIRTUAL ENDPOINT", self)
        self.binding_status = self._label("status.binding_unbound", self)
        self.draft_status = QLabel(translate("status.draft.not_saved", self.language), self)
        for status_label_widget in (self.program_status, self.robot_status, self.binding_status, self.draft_status):
            status_label_widget.setObjectName("statusCard")
        self.mode_label = QLabel(translate("mode.simulation_only", self.language), self)
        self.mode_label.setToolTip(translate("safety.offline", self.language))
        self.language_combo = QComboBox(self)
        self.language_combo.setObjectName("uiLanguage")
        self.language_combo.addItem(translate("language.en", "en"), "en")
        self.language_combo.addItem(translate("language.th", "th"), "th")
        self.language_combo.setCurrentIndex(self.language_combo.findData(self.language))
        self._localize(self.language_combo, "setToolTip", "language.tooltip")
        self.statusBar().addPermanentWidget(self.program_status)
        self.statusBar().addPermanentWidget(self.robot_status)
        self.statusBar().addPermanentWidget(self.binding_status)
        self.statusBar().addPermanentWidget(self.draft_status)
        self.statusBar().addPermanentWidget(self.mode_label)
        self.statusBar().addPermanentWidget(self.language_combo)

        self.log_dock = QDockWidget(self._workspace_copy("events_title"), self)
        self.log_dock.setObjectName("eventLogDock")
        self.log_dock.setAllowedAreas(Qt.DockWidgetArea.BottomDockWidgetArea)
        self.log_dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable | QDockWidget.DockWidgetFeature.DockWidgetMovable)
        log_panel = QWidget(self.log_dock)
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(5, 3, 5, 5)
        self.log = QPlainTextEdit(log_panel)
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setMinimumHeight(40)
        log_layout.addWidget(self.log)
        self.log_dock.setWidget(log_panel)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.log_dock)
        self.resizeDocks([self.log_dock], [100], Qt.Orientation.Vertical)
        if compact_display:
            self.log_dock.hide()

        self.industrial_workspace = IndustrialWorkspace(self)
        self._set_program_kind("welcome")

        self._build_native_menus()
        self._restore_window_layout()

        self.language_combo.currentIndexChanged.connect(self._set_language)

        self.editor.documentChanged.connect(self._document_changed)
        self.editor.undo_stack.cleanChanged.connect(self._update_draft_status)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._log_message("SCARA Studio opened with no controller connected or controls enabled.")
        self._update_snapshot(self.simulation.snapshot())
        self._refresh_program_controls(refresh_execution_status=True)
        self._refresh_endpoint_controls()
        self._refresh_simulation_controls()
        self._update_draft_status()
        self._refresh_profile_preview()
        self._refresh_teach_capture_controls()
        self._refresh_teach_points()
        self._sync_direct_do_names()
        self._refresh_teach_workspace_live_status()
        self._refresh_settings_apply_gate()

    def _workspace_copy(self, key: str, language: str | None = None) -> str:
        language = language or self.language
        english = {
            "toolbar_file": "File",
            "toolbar_program": "Program",
            "toolbar_simulation": "Simulation",
            "workspace_program": "Program",
            "workspace_simulation": "Simulation",
            "workspace_monitor": "Monitor",
            "workspace_teach": "Teach",
            "workspace_physical": "Physical Controls",
            "project_title": "Project",
            "project_root": "Project",
            "nav_controller": "Controller",
            "nav_group_program": "Program",
            "nav_group_monitor": "Monitor",
            "nav_data_collection": "Data collection",
            "nav_group_settings": "Settings",
            "nav_status": "Controller status",
            "nav_program": "Program",
            "nav_teach": "Teach",
            "nav_io": "I/O",
            "nav_digital_io": "Digital I/O",
            "nav_analog_io": "Analog I/O",
            "nav_drives": "Drives",
            "nav_home_speed": "Home Speed",
            "nav_monitor": "Monitor",
            "nav_trends": "Trends",
            "nav_payload": "Payload capture",
            "nav_profile": "Installation Profile",
            "nav_diagnostics": "Diagnostics",
            "nav_parameters": "Parameters",
            "controller_title": "Controller",
            "properties_title": "Properties",
            "messages_title": "Messages",
            "properties_toggle": "Properties",
            "properties_toggle_tip": "Show or hide Properties",
            "controller_run_sequence": "Run sequence",
            "sequence_relay_recovery_button": "Verify relays & resume Direct Sequence",
            "controller_stop_unavailable": "STOP ALL is available when a run or motion can be stopped.",
            "codesys_direct_actions_unavailable": "CODESYS telemetry is read-only. Direct PSoC I/O writes, Jog, and Home are unavailable.",
            "direct_mode_locked_connected": "Direct connected: disconnect before changing the backend.",
            "direct_mode_locked_active": "Direct action active: STOP, disarm, then disconnect to change backend.",
            "direct_parameters_unavailable": "Read-only: controller parameters require the CODESYS backend. Direct PSoC Home offsets are on Drives.",
            "settings_transaction_backend_locked": "Backend selection is locked while a controller settings transaction is active.",
            "codesys_arm_unavailable": "Enable is not available through the read-only CODESYS monitor.",
            "codesys_disarm_unavailable": "Disable is not available through the read-only CODESYS monitor.",
            "codesys_reset_fault_unavailable": "Fault reset is not available through the read-only CODESYS monitor.",
            "properties_nav_program": "Sequence properties",
            "properties_nav_teach": "Teach points and live feedback",
            "properties_nav_io": "Digital and analog I/O",
            "properties_nav_digital_io": "Digital I/O channels",
            "properties_nav_analog_io": "Analog I/O channels",
            "properties_nav_drives": "Drive status and actions",
            "properties_nav_home_speed": "Direct PSoC Home Speed settings · no movement",
            "properties_nav_monitor": "Controller status and monitor views",
            "properties_nav_trends": "Axis telemetry trends",
            "properties_nav_payload": "Passive DeepCraft payload capture and dataset export",
            "properties_nav_profile": "Installation profile preview",
            "properties_nav_diagnostics": "Controller diagnostics",
            "properties_nav_parameters": "Retained controller parameters",
            "monitor_status_tab": "Controller Monitor",
            "profile_teach_tab": "Installation Profile",
            "controller_parameters_tab": "Controller Parameters",
            "controller_endpoint": "Controller endpoint · read-only",
            "virtual_faults": "Virtual fault injection",
            "teach.points_title": "Draft points · local",
            "teach.point_name": "Name",
            "teach.point_x": "X (mm)",
            "teach.point_y": "Y (mm)",
            "teach.point_z": "Z (mm)",
            "teach.point_saved": "Saved",
            "teach.saved": "Saved",
            "teach.unsaved": "Unsaved",
            "teach.count_unit": "counts",
            "teach.mm_unit": "mm",
            "teach.unavailable": "—",
            "teach.direct_ready": "Direct Teach · fresh J1/J2/J3 feedback",
            "teach.direct_blocked": "Direct Teach blocked",
            "events_title": "Event Log",
            "menu_file": "File",
            "menu_edit": "Edit",
            "menu_program": "Program",
            "menu_simulation": "Simulation",
            "menu_view": "View",
            "menu_help": "Help",
            "menu_undo": "Undo",
            "menu_redo": "Redo",
            "menu_exit": "Exit",
            "menu_about": "About SCARA Studio",
            "about_version": "Version",
            "menu_event_log": "Event Log",
            "menu_reset_layout": "Reset Layout",
            "menu_validate": "Validate",
            "menu_compile": "Compile preview",
            "tooltip_new": "Create a new local simulation draft.",
            "tooltip_open": "Open a local SCARA program file.",
            "tooltip_save": "Save the local program draft.",
            "tooltip_validate": "Check the draft structure and compiler constraints.",
            "tooltip_compile": "Build a local preview image; this does not upload to a controller.",
            "tooltip_run": "Run this program in the local simulator only.",
            "tooltip_step": "Advance one instruction in the local simulator.",
            "tooltip_pause": "Pause or resume the local simulation.",
            "tooltip_stop": "Stop the local simulation.",
            "tooltip_reset": "Reset the local simulation to its ready state.",
            "about_text": (
                "SCARA Studio · offline-first visual program editor\n\n"
                "Program and simulation work locally. Controller monitoring is read-only. "
                "Physical controls remain disabled until commissioning and machine-safety approval."
            ),
        }
        thai = {
            "toolbar_file": "ไฟล์",
            "toolbar_program": "โปรแกรม",
            "toolbar_simulation": "จำลอง",
            "workspace_program": "โปรแกรม",
            "workspace_simulation": "จำลอง",
            "workspace_monitor": "มอนิเตอร์",
            "workspace_teach": "สอนจุด",
            "workspace_physical": "การควบคุมทางกายภาพ",
            "project_title": "โปรเจกต์",
            "project_root": "โปรเจกต์",
            "nav_controller": "คอนโทรลเลอร์",
            "nav_group_program": "โปรแกรม",
            "nav_group_monitor": "มอนิเตอร์",
            "nav_data_collection": "เก็บข้อมูล",
            "nav_group_settings": "ตั้งค่า",
            "nav_status": "สถานะระบบ",
            "nav_program": "โปรแกรม",
            "nav_teach": "สอนจุด",
            "nav_io": "I/O",
            "nav_digital_io": "Digital I/O",
            "nav_analog_io": "Analog I/O",
            "nav_drives": "ไดรฟ์",
            "nav_home_speed": "ความเร็ว Home",
            "nav_monitor": "มอนิเตอร์",
            "nav_trends": "แนวโน้ม",
            "nav_payload": "บันทึกข้อมูล Payload",
            "nav_profile": "โปรไฟล์การติดตั้ง",
            "nav_diagnostics": "การวินิจฉัย",
            "nav_parameters": "พารามิเตอร์",
            "controller_title": "คอนโทรลเลอร์",
            "properties_title": "คุณสมบัติ",
            "messages_title": "ข้อความ",
            "properties_toggle": "คุณสมบัติ",
            "properties_toggle_tip": "แสดงหรือซ่อนคุณสมบัติ",
            "controller_run_sequence": "เริ่มลำดับงาน",
            "sequence_relay_recovery_button": "ตรวจสอบรีเลย์และทำ Direct Sequence ต่อ",
            "controller_stop_unavailable": "ใช้ STOP ALL ได้เมื่อมีงานหรือลำดับที่หยุดได้",
            "codesys_direct_actions_unavailable": "ข้อมูล CODESYS อ่านอย่างเดียว ไม่รองรับการเขียน I/O การ Jog หรือ Home ของ Direct PSoC",
            "direct_mode_locked_connected": "เชื่อมต่อ Direct อยู่: ยกเลิกการเชื่อมต่อก่อนเปลี่ยนแบ็กเอนด์",
            "direct_mode_locked_active": "Direct กำลังทำงาน: กด STOP ปิดใช้งาน แล้วตัดการเชื่อมต่อก่อนเปลี่ยนแบ็กเอนด์",
            "direct_parameters_unavailable": "อ่านอย่างเดียว: พารามิเตอร์คอนโทรลเลอร์ต้องใช้แบ็กเอนด์ CODESYS ส่วนค่า Home Offset ของ Direct PSoC อยู่ในหน้า Drives",
            "settings_transaction_backend_locked": "ล็อกการเลือกแบ็กเอนด์ระหว่างทำธุรกรรมค่าตั้งคอนโทรลเลอร์",
            "codesys_arm_unavailable": "ไม่สามารถเปิดใช้ผ่านมอนิเตอร์ CODESYS แบบอ่านอย่างเดียว",
            "codesys_disarm_unavailable": "ไม่สามารถปิดใช้ผ่านมอนิเตอร์ CODESYS แบบอ่านอย่างเดียว",
            "codesys_reset_fault_unavailable": "ไม่สามารถรีเซ็ต Fault ผ่านมอนิเตอร์ CODESYS แบบอ่านอย่างเดียว",
            "properties_nav_program": "คุณสมบัติลำดับงาน",
            "properties_nav_teach": "จุดสอนและข้อมูลป้อนกลับแบบสด",
            "properties_nav_io": "Digital และ analog I/O",
            "properties_nav_digital_io": "ช่อง Digital I/O",
            "properties_nav_analog_io": "ช่อง Analog I/O",
            "properties_nav_drives": "สถานะและคำสั่งไดรฟ์",
            "properties_nav_home_speed": "ตั้งความเร็ว Home ใน Direct PSoC · ไม่เคลื่อนที่",
            "properties_nav_monitor": "สถานะคอนโทรลเลอร์และมุมมองมอนิเตอร์",
            "properties_nav_trends": "กราฟข้อมูลแต่ละแกน",
            "properties_nav_payload": "บันทึกข้อมูล Payload จาก DeepCraft และส่งออกชุดข้อมูล",
            "properties_nav_profile": "ตัวอย่างโปรไฟล์การติดตั้ง",
            "properties_nav_diagnostics": "การวินิจฉัยคอนโทรลเลอร์",
            "properties_nav_parameters": "พารามิเตอร์คอนโทรลเลอร์ที่คงค่าไว้",
            "monitor_status_tab": "ตรวจสอบคอนโทรลเลอร์",
            "profile_teach_tab": "โปรไฟล์เครื่องจักร",
            "controller_parameters_tab": "ค่าคอนโทรลเลอร์",
            "controller_endpoint": "ปลายทางคอนโทรลเลอร์ · อ่านอย่างเดียว",
            "virtual_faults": "จำลองการขัดข้อง",
            "teach.points_title": "จุดในฉบับร่าง · ภายในเครื่อง",
            "teach.point_name": "ชื่อ",
            "teach.point_x": "X (มม.)",
            "teach.point_y": "Y (มม.)",
            "teach.point_z": "Z (มม.)",
            "teach.point_saved": "สถานะบันทึก",
            "teach.saved": "บันทึกแล้ว",
            "teach.unsaved": "ยังไม่บันทึก",
            "teach.count_unit": "counts",
            "teach.mm_unit": "มม.",
            "teach.unavailable": "—",
            "teach.direct_ready": "สอนจุดโดยตรง · ข้อมูล J1/J2/J3 เป็นปัจจุบัน",
            "teach.direct_blocked": "สอนจุดโดยตรงไม่ได้",
            "events_title": "บันทึกเหตุการณ์",
            "menu_file": "ไฟล์",
            "menu_edit": "แก้ไข",
            "menu_program": "โปรแกรม",
            "menu_simulation": "จำลอง",
            "menu_view": "มุมมอง",
            "menu_help": "ช่วยเหลือ",
            "menu_undo": "เลิกทำ",
            "menu_redo": "ทำซ้ำ",
            "menu_exit": "ออก",
            "menu_about": "เกี่ยวกับ SCARA Studio",
            "about_version": "เวอร์ชัน",
            "menu_event_log": "บันทึกเหตุการณ์",
            "menu_reset_layout": "รีเซ็ตเค้าโครง",
            "menu_validate": "ตรวจสอบ",
            "menu_compile": "ดูตัวอย่างการคอมไพล์",
            "tooltip_new": "สร้างฉบับร่างจำลองในเครื่อง",
            "tooltip_open": "เปิดไฟล์โปรแกรม SCARA ในเครื่อง",
            "tooltip_save": "บันทึกฉบับร่างโปรแกรมในเครื่อง",
            "tooltip_validate": "ตรวจโครงสร้างฉบับร่างและข้อกำหนดของคอมไพเลอร์",
            "tooltip_compile": "สร้างภาพตัวอย่างในเครื่อง โดยไม่อัปโหลดไปยังคอนโทรลเลอร์",
            "tooltip_run": "รันโปรแกรมในตัวจำลองภายในเครื่องเท่านั้น",
            "tooltip_step": "เลื่อนไปหนึ่งคำสั่งในตัวจำลองภายในเครื่อง",
            "tooltip_pause": "พักหรือทำงานจำลองต่อ",
            "tooltip_stop": "หยุดการจำลองในเครื่อง",
            "tooltip_reset": "รีเซ็ตการจำลองในเครื่องให้พร้อมเริ่ม",
            "about_text": (
                "SCARA Studio · โปรแกรมภาพแบบทำงานในเครื่อง\n\n"
                "โปรแกรมและการจำลองทำงานในเครื่อง การตรวจคอนโทรลเลอร์เป็นแบบอ่านอย่างเดียว "
                "ส่วนควบคุมเครื่องจริงยังปิดใช้งานจนกว่าจะผ่านการทดสอบระบบและอนุมัติความปลอดภัย"
            ),
        }
        catalog = thai if language == "th" else english
        return catalog[key]

    def _build_native_menus(self):
        self._menus = {}
        self._menu_actions = {}

        def menu(key: str):
            result = self.menuBar().addMenu(self._workspace_copy(f"menu_{key}"))
            self._menus[key] = result
            return result

        def action(target_menu, key: str, label: str, callback, shortcut: str | QKeySequence | None = None):
            result = QAction(label, self)
            if shortcut is not None:
                result.setShortcut(QKeySequence(shortcut))
            result.triggered.connect(lambda _checked=False, handler=callback: handler())
            target_menu.addAction(result)
            self._menu_actions[key] = result
            return result

        file_menu = menu("file")
        for key, shortcut in (("new", QKeySequence.StandardKey.New), ("open", QKeySequence.StandardKey.Open), ("save", QKeySequence.StandardKey.Save)):
            action(file_menu, key, translate(f"button.{key}", self.language), getattr(self, f"{key}_project"), shortcut)
        file_menu.addSeparator()
        action(file_menu, "exit", self._workspace_copy("menu_exit"), self.close, QKeySequence("Alt+F4"))

        edit_menu = menu("edit")
        action(edit_menu, "undo", self._workspace_copy("menu_undo"), self._undo_program, QKeySequence.StandardKey.Undo)
        action(edit_menu, "redo", self._workspace_copy("menu_redo"), self._redo_program, QKeySequence.StandardKey.Redo)
        self.editor.undo_stack.canUndoChanged.connect(self._refresh_edit_actions)
        self.editor.undo_stack.canRedoChanged.connect(self._refresh_edit_actions)

        program_menu = menu("program")
        action(program_menu, "validate", self._workspace_copy("menu_validate"), self.validate, QKeySequence("F7"))
        action(program_menu, "compile", self._workspace_copy("menu_compile"), self.compile_preview, QKeySequence("Ctrl+F7"))
        action(program_menu, "sequence_designer", "Sequence Designer", self._switch_to_sequence_context)
        action(program_menu, "sfc_designer", "SFC Designer…", self._open_sfc_designer)

        view_menu = menu("view")
        for index, key in enumerate((
            "workspace_program", "workspace_monitor", "workspace_teach", "workspace_physical",
        )):
            label = self._workspace_copy(key)
            action(view_menu, f"view_{index}", label, lambda page=index: self.workspace_tabs.setCurrentIndex(page), f"Ctrl+{index + 1}")
        view_menu.addSeparator()
        self._menu_actions["event_log"] = self.log_dock.toggleViewAction()
        self._menu_actions["event_log"].setText(self._workspace_copy("menu_event_log"))
        view_menu.addAction(self._menu_actions["event_log"])
        action(view_menu, "reset_layout", self._workspace_copy("menu_reset_layout"), self._reset_window_layout)

        help_menu = menu("help")
        action(help_menu, "about", self._workspace_copy("menu_about"), self._show_about)

    def _ensure_sfc_workbench(self):
        workbench = getattr(self, "_sfc_workbench", None)
        if workbench is not None:
            return workbench
        from .ui.sfc_workbench import SFCWorkbench

        # The embedded workbench remains owned by the Program page for the
        # lifetime of Studio. Navigation never closes or detaches its lease owner.
        workbench = SFCWorkbench(
            self,
            host_panel=self.direct_psoc_panel,
            physical_dispatch_authorized=SFC_OPERATOR_TEST_AUTHORIZED,
            allowed_backends=SFC_OPERATOR_TEST_BACKENDS,
            operator_test=SFC_OPERATOR_TEST_AUTHORIZED,
            embedded=True,
        )
        self._sfc_workbench = workbench
        self.program_stack.addWidget(workbench)
        workbench.document_changed.connect(self._sfc_document_changed)
        workbench.path_changed.connect(self._sfc_path_changed)
        workbench.activity_changed.connect(self._refresh_edit_actions)
        workbench.editor.undo_stack.canUndoChanged.connect(self._refresh_edit_actions)
        workbench.editor.undo_stack.canRedoChanged.connect(self._refresh_edit_actions)
        return workbench

    def _set_program_kind(self, kind: str):
        if kind not in {"welcome", "sequence", "sfc"}:
            raise ValueError(f"unsupported program kind: {kind!r}")
        workbench = self._ensure_sfc_workbench() if kind == "sfc" else None
        self.program_kind = kind
        if kind == "welcome":
            self.program_stack.setCurrentWidget(self.project_type_picker)
        elif kind == "sequence":
            self.program_stack.setCurrentWidget(self.sequence_workspace)
            if hasattr(self, "_sequence_document"):
                self.document = self._sequence_document
                self.file_path = self._sequence_file_path
                self._saved_teach_points_by_id = copy.deepcopy(
                    self._sequence_saved_teach_points_by_id
                )
        else:
            self.program_stack.setCurrentWidget(workbench)
            if workbench.path is None:
                self._sfc_saved_teach_points_by_id = {}
            elif not workbench.is_dirty:
                chart = self._sfc_committed_chart(workbench)
                self._sfc_saved_teach_points_by_id = {
                    str(point["id"]): copy.deepcopy(point)
                    for point in chart.to_mapping()["points"]
                    if point.get("id") is not None
                }
            self._sync_sfc_teach_reference_mirror()
            self.file_path = workbench.path
        if hasattr(self, "industrial_workspace"):
            self.industrial_workspace.set_program_kind(kind, workbench)
        if hasattr(self, "program_connect_button"):
            self._refresh_program_controls(refresh_execution_status=kind == "sequence")
        if hasattr(self, "capture_teach_button"):
            self._refresh_teach_capture_controls()
            self._refresh_teach_points()
        if hasattr(self, "sequence_execute_button"):
            label = "Run SFC" if kind == "sfc" else "Run sequence"
            if self.language == "th":
                label = "เริ่ม SFC" if kind == "sfc" else "เริ่มลำดับงาน"
            self.sequence_execute_button.setText(label)
            self.sequence_execute_button.setAccessibleName(label)
            self.sequence_execute_button.setToolTip(
                "Run the active SFC through its gated controller path."
                if kind == "sfc" else
                "Run the selected sequence in the selected execution mode; physical modes require explicit confirmation."
            )
        self._refresh_edit_actions()
        if hasattr(self, "_update_draft_status"):
            self._update_draft_status()
        self._refresh_direct_sequence_relay_recovery_ui()

    def _sync_sfc_teach_reference_mirror(self):
        workbench = getattr(self, "_sfc_workbench", None)
        if workbench is None or self.program_kind != "sfc":
            return
        chart = self._sfc_committed_chart(workbench)
        if chart is None:
            return
        mapping = chart.to_mapping()
        # Keep the existing Sequence editor model isolated. This shadow is only
        # the Teach workspace's reference view while SFC is the active project.
        if getattr(self, "_sfc_teach_chart_id", None) != mapping["chart_id"]:
            self._sfc_teach_document = _new_default_document()
            self._sfc_teach_chart_id = mapping["chart_id"]
        self.document = self._sfc_teach_document
        self.document["points"] = copy.deepcopy(mapping["points"])
        self.document["tools"] = copy.deepcopy(mapping["tools"])
        self._saved_teach_points_by_id = copy.deepcopy(self._sfc_saved_teach_points_by_id)
        self._sync_direct_do_names()

    def _update_sfc_teach_references(self, *, points=None, tools=None, remove_point_id=None) -> bool:
        workbench = getattr(self, "_sfc_workbench", None)
        if workbench is None or self.program_kind != "sfc":
            return False
        try:
            chart = workbench.editor.chart()
            if remove_point_id is not None:
                from .sfc.contract import _iter_actions

                point = next((point for point in chart.points if point.id == remove_point_id), None)
                if point is None:
                    return False
                if any(
                    getattr(action, "point_id", None) == remove_point_id
                    for step in chart.steps for action in _iter_actions(step.entry_actions)
                ):
                    self.statusBar().showMessage(
                        translate("teach.delete_point_in_use", self.language).format(name=point.name), 8000
                    )
                    return False
                updated_points = tuple(point for point in chart.points if point.id != remove_point_id)
            else:
                updated_points = tuple(
                    ProgramPoint.from_mapping(point)
                    for point in (points if points is not None else self.document.get("points", []))
                )
            candidate = replace(
                chart,
                points=updated_points,
                tools=tuple(
                    VacuumTool.from_mapping(tool)
                    for tool in (tools if tools is not None else self.document.get("tools", []))
                ),
            )
            # _push_chart records an undoable, validated SFC edit and emits the
            # workbench's normal dirty/document signals.
            workbench.editor._push_chart(candidate)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            self.statusBar().showMessage(f"Could not update SFC Teach references: {exc}", 8000)
            return False
        return True

    def _sfc_document_changed(self):
        if self.program_kind == "sfc":
            self._sync_sfc_teach_reference_mirror()
            self.file_path = self._sfc_workbench.path
            if self.file_path is not None and not self._sfc_workbench.is_dirty:
                chart = self._sfc_committed_chart(self._sfc_workbench)
                self._sfc_saved_teach_points_by_id = {
                    str(point["id"]): copy.deepcopy(point)
                    for point in chart.to_mapping()["points"]
                    if point.get("id") is not None
                }
                self._saved_teach_points_by_id = copy.deepcopy(
                    self._sfc_saved_teach_points_by_id
                )
            self._refresh_teach_points()
            self._update_draft_status()
        self._refresh_edit_actions()

    def _sfc_path_changed(self, path):
        if self.program_kind == "sfc":
            self.file_path = Path(path) if path is not None else None
            if self.file_path is not None:
                chart = self._sfc_committed_chart(self._sfc_workbench)
                self._sfc_saved_teach_points_by_id = {
                    str(point["id"]): copy.deepcopy(point)
                    for point in chart.to_mapping()["points"]
                    if point.get("id") is not None
                }
                self._saved_teach_points_by_id = copy.deepcopy(
                    self._sfc_saved_teach_points_by_id
                )
            else:
                self._sfc_saved_teach_points_by_id = {}
                self._saved_teach_points_by_id = {}
            self._update_draft_status()

    @staticmethod
    def _sfc_committed_chart(workbench):
        """Read the committed chart without applying a staged inspector form."""
        editor = getattr(workbench, "editor", None)
        peek = getattr(editor, "peek_chart", None)
        if callable(peek):
            return peek()
        # SFCEditor.chart() deliberately commits pending edits. The host shell
        # needs a non-mutating view while switching context, so use its current
        # committed snapshot and leave the inspector's staged fields untouched.
        return getattr(editor, "_chart", None)

    def _active_undo_stack(self):
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            return getattr(getattr(workbench, "editor", None), "undo_stack", None)
        return getattr(getattr(self, "editor", None), "undo_stack", None)

    def _refresh_edit_actions(self, *_args):
        actions = getattr(self, "_menu_actions", {})
        stack = self._active_undo_stack()
        locked = bool(self._sequence_document_locked)
        if self.program_kind == "sfc":
            locked = locked or bool(
                getattr(getattr(self, "_sfc_workbench", None), "_simulation_running", False)
                or getattr(getattr(getattr(self, "_sfc_workbench", None), "host_controller", None), "active", False)
            )
        for key, capability in (("undo", "canUndo"), ("redo", "canRedo")):
            action = actions.get(key)
            if action is not None:
                enabled = bool(stack is not None and getattr(stack, capability)())
                action.setEnabled(enabled and not locked)

    def _program_edits_are_locked(self) -> bool:
        if getattr(self, "_sequence_document_locked", False):
            return True
        if getattr(self, "program_kind", "sequence") == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            return bool(
                getattr(workbench, "_simulation_running", False)
                or getattr(getattr(workbench, "host_controller", None), "active", False)
            )
        return False

    def _sequence_document_is_dirty(self):
        editor = getattr(self, "editor", None)
        stack = getattr(editor, "undo_stack", None)
        inspector = getattr(editor, "inspector", None)
        return bool(
            (stack is not None and not stack.isClean())
            or getattr(inspector, "dirty", False)
        )

    def _sequence_execution_is_active(self):
        panel = getattr(self, "direct_psoc_panel", None)
        state = getattr(getattr(self, "simulation", None), "snapshot", lambda: None)()
        return bool(
            getattr(self, "_sequence_document_locked", False)
            or getattr(panel, "sequence_active", False)
            or self._codesys_sequence_is_unreleased()
            or getattr(state, "state", None) in (ProgramState.RUNNING, ProgramState.PAUSED)
        )

    def _can_replace_sequence_document(self) -> bool:
        if self._sequence_execution_is_active():
            QMessageBox.information(
                self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
            )
            return False
        if not self._sequence_document_is_dirty():
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved Sequence",
            "Discard unsaved Sequence changes, including staged Properties edits?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Discard

    def _confirm_sequence_context_switch(self) -> bool:
        if self._sequence_execution_is_active():
            QMessageBox.information(
                self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
            )
            return False
        if not self._sequence_document_is_dirty():
            return True
        return QMessageBox.question(
            self,
            "Unsaved Sequence",
            "Switch to SFC while this Sequence has unsaved changes, including staged Properties edits? The Sequence draft will be kept for when you return.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes

    def _confirm_sfc_context_switch(self) -> bool:
        workbench = getattr(self, "_sfc_workbench", None)
        if workbench is None:
            return True
        if getattr(workbench, "_simulation_running", False) or bool(
            getattr(getattr(workbench, "host_controller", None), "active", False)
        ):
            workbench.status_line.setText(
                "SFC is active · stop it and resolve its terminal outcome before switching projects"
            )
            return False
        if not getattr(workbench, "is_dirty", False):
            return True
        return QMessageBox.question(
            self,
            "Unsaved SFC",
            "Switch to Sequence while this SFC has unsaved changes, including staged Properties edits? The SFC chart will remain open for when you return.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) == QMessageBox.StandardButton.Yes

    def _reset_sfc_after_project_replacement(self, workbench) -> bool:
        """Clear the cached chart after a confirmed New/Open Sequence replacement."""
        from .sfc.contract import SFCChart, Step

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
        # Keep the embedded workbench and its host-controller subscriptions
        # alive, while making a confirmed discard irreversible in this session.
        return workbench.load_chart(chart, path=None, confirm_discard=False)

    def _can_replace_active_document(self, target_kind: str) -> bool:
        if self._sequence_execution_is_active():
            QMessageBox.information(
                self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
            )
            return False
        if self.program_kind in {"sequence", "welcome"} and target_kind != "sequence":
            if not self._confirm_sequence_context_switch():
                return False
        if self.program_kind == "sfc" and target_kind != "sfc":
            if not self._confirm_sfc_context_switch():
                return False
        return True

    def _open_sfc_designer(self):
        if self.program_kind != "sfc" and not self._can_replace_active_document("sfc"):
            return
        workbench = self._ensure_sfc_workbench()
        self._set_program_kind("sfc")
        self.workspace_tabs.setCurrentWidget(self.program_workspace)
        workbench.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def _switch_to_sequence_context(self):
        if self._sequence_execution_is_active():
            QMessageBox.information(
                self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
            )
            return
        if self.program_kind == "sfc":
            if not self._confirm_sfc_context_switch():
                return
        self._set_program_kind("sequence")
        self.workspace_tabs.setCurrentWidget(self.program_workspace)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def _forget_sfc_workbench(self, window):
        if getattr(self, "_sfc_workbench", None) is window:
            self._sfc_workbench = None

    def _show_about(self):
        message = (
            f"{self._workspace_copy('about_text')}\n\n"
            f"{self._workspace_copy('about_version')}: {__version__}"
        )
        if SFC_OPERATOR_TEST_AUTHORIZED:
            message += (
                f"\n\nBuild channel: {BUILD_CHANNEL_LABEL}. "
                "Operator-test use only; target behavior has not been verified."
            )
        QMessageBox.information(self, self._workspace_copy("menu_about"), message)

    def _teach_point_headers(self) -> list[str]:
        if uses_count_backend(self.document):
            return [
                self._workspace_copy("teach.point_name"),
                "J1 / X",
                "J2 / Y",
                "J3 / Z",
                self._workspace_copy("teach.point_saved"),
            ]
        return [
            self._workspace_copy("teach.point_name"),
            self._workspace_copy("teach.point_x"),
            self._workspace_copy("teach.point_y"),
            self._workspace_copy("teach.point_z"),
            self._workspace_copy("teach.point_saved"),
        ]

    def _refresh_teach_points(self):
        points = self.document.get("points", [])
        self.teach_points_table.setHorizontalHeaderLabels(self._teach_point_headers())
        self.teach_points_table.setRowCount(len(points))
        for row, point in enumerate(points):
            provenance = point.get("provenance", {})
            point_id = str(point.get("id", ""))
            counts = point.get("encoder_counts")
            if (
                isinstance(counts, list) and len(counts) == 3
                and all(type(value) is int for value in counts)
            ):
                positions = [f"{value} {self._workspace_copy('teach.count_unit')}" for value in counts]
            else:
                pose = point.get("pose_mm")
                positions = []
                direct_mode = uses_count_backend(self.document)
                for axis in ("x", "y", "z"):
                    value = pose.get(axis) if isinstance(pose, dict) else None
                    if value is None:
                        positions.append(self._workspace_copy("teach.unavailable"))
                        continue
                    try:
                        formatted = f"{float(value):.3f}"
                        if direct_mode:
                            formatted += f" {self._workspace_copy('teach.mm_unit')}"
                        positions.append(formatted)
                    except (TypeError, ValueError, OverflowError):
                        positions.append(self._workspace_copy("teach.unavailable"))
            values = [
                str(point.get("name", "")),
                *positions,
                self._workspace_copy(
                    "teach.saved"
                    if point_id and self._saved_teach_points_by_id.get(point_id) == point
                    else "teach.unsaved"
                ),
            ]
            source = str(provenance.get("source", ""))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, point_id)
                if source:
                    item.setToolTip(f"Source: {source}")
                self.teach_points_table.setItem(row, column, item)

        from .ui.teach_workspace import refresh_teach_workspace_state
        refresh_teach_workspace_state(self)
        self._refresh_teach_delete_button()

    def _reset_window_layout(self, *, show_messages: bool = True):
        if hasattr(self, "industrial_workspace"):
            self.industrial_workspace.reset_layout(show_messages=show_messages)
        else:
            self.showNormal()
            self.resize(*self._initial_window_size)
            self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.file_toolbar)
            self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.program_toolbar)
            self.log_dock.setFloating(False)
            self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.log_dock)
            self.teach_splitter.setSizes([210, 450])
            self.resizeDocks([self.log_dock], [100], Qt.Orientation.Vertical)
            if self._compact_display:
                self.log_dock.hide()
            else:
                self.log_dock.show()
        self._save_window_layout()

    def _restore_window_layout(self):
        geometry = self._layout_settings.value("window/geometry")
        state = self._layout_settings.value("window/state")
        splitter = self._layout_settings.value("window/teach_splitter")
        version = self._layout_settings.value("window/layout_version", -1)
        try:
            version = int(version)
        except (TypeError, ValueError):
            version = -1
        restored = False
        if (
            version == self.industrial_workspace.LAYOUT_VERSION
            and geometry and state
        ):
            try:
                restored = (
                    self.restoreGeometry(geometry)
                    and self.restoreState(state, self.industrial_workspace.LAYOUT_VERSION)
                )
                if restored and splitter:
                    self.teach_splitter.restoreState(splitter)
            except (TypeError, ValueError):
                restored = False
        if not restored:
            self._reset_window_layout(show_messages=False)
        else:
            self.industrial_workspace.ensure_embedded_pages()

    def _save_window_layout(self):
        self._layout_settings.setValue("window/geometry", self.saveGeometry())
        self._layout_settings.setValue("window/layout_version", self.industrial_workspace.LAYOUT_VERSION)
        self._layout_settings.setValue(
            "window/state", self.saveState(self.industrial_workspace.LAYOUT_VERSION)
        )
        self._layout_settings.setValue("window/teach_splitter", self.teach_splitter.saveState())
        self._layout_settings.sync()
        if self._layout_settings.status() != QSettings.Status.NoError:
            LOGGER.warning("Could not save SCARA Studio window layout")

    def _localize(self, widget, setter_name: str, key: str):
        """Register a presentation-only widget string for language switching."""
        self._localized_controls.append((widget, setter_name, key))
        return widget

    def _label(self, key: str, parent=None) -> QLabel:
        return self._localize(QLabel(translate(key, self.language), parent), "setText", key)

    def _group_box(self, key: str, parent=None) -> QGroupBox:
        return self._localize(QGroupBox(translate(key, self.language), parent), "setTitle", key)

    def _set_manual_preview_status(self, key: str):
        self._manual_preview_status_key = key
        self.manual_preview_status.setText(translate(key, self.language))

    def _profile_preview_copy(self, key: str) -> str:
        """Return a short bilingual label for the profile advisory panel."""
        english = {
            "title": "Installation profile preview · read-only",
            "load": "Load installation profile…",
            "missing": "PROFILE PREVIEW · MISSING",
            "no_path": "No installation profile loaded.",
            "no_checks": "No profile range checks are available.",
            "invalid_issue": "Issue: the selected profile could not be loaded or validated.",
            "missing_reason": "Load a validated installation profile to check local targets.",
            "disconnected_reason": "No connected read-only PLC snapshot is available for comparison.",
            "unavailable_reason": "Local range checks are unavailable because the status is {reason}.",
            "advisory": (
                "Local geometry/joint/Z range advisory only. The tool map is uncommissioned. "
                "This does not validate collisions, tool offsets, or safe motion. Motion authorization: NO."
            ),
            "prefix": "PROFILE PREVIEW",
            "unavailable": "UNAVAILABLE",
            "motion_no": "MOTION AUTHORIZATION: NO",
            "range_issues": "Range issues: ",
            "no_issue_count": "No geometry/joint/Z range issue reported across {count} target(s).",
            "more_issues": "… and {count} more range issue(s)",
            "invalid": "UNAVAILABLE · INVALID PROFILE",
            "loaded": "Loaded locally: {path} · machine label {machine_id}",
            "invalid_path": "{path} · {reason}",
            "state_missing": "MISSING",
            "state_profile_missing": "PROFILE MISSING",
            "state_profile_invalid": "INVALID PROFILE",
            "state_plc_disconnected": "PLC DISCONNECTED",
            "state_invalid": "INVALID",
            "state_status_missing": "STATUS MISSING",
            "state_stale": "STALE",
            "state_status_stale": "STATUS STALE",
            "state_snapshot_stale": "SNAPSHOT STALE",
            "state_incoherent": "INCOHERENT",
            "state_snapshot_incoherent": "INCOHERENT SNAPSHOT",
            "state_identity_mismatch": "IDENTITY MISMATCH",
            "state_fingerprint_mismatch": "FINGERPRINT MISMATCH",
            "state_ready": "READY FOR LOCAL PREVIEW",
            "fingerprint": " · fingerprint {fingerprint}",
            "bind_button": "Bind profile to this recipe · local only",
            "binding_available": "Ready after confirmation. This edits only the open local recipe and sends no command to the controller.",
            "binding_unavailable": "Local binding unavailable: {reason}",
            "binding_confirm_title": "Bind profile to local recipe",
            "binding_confirm": (
                "Bind machine label {machine_id} to this open local recipe using calibration {calibration} "
                "and live tool fingerprint {tool}? This writes a binding to this local recipe only. "
                "It sends no command to the controller and does not enable physical controls."
            ),
            "binding_saved": "Profile binding added to the local recipe; no controller command was sent.",
            "binding_reason_profile_missing": "load a validated installation profile",
            "binding_reason_profile_invalid": "the installation profile is invalid",
            "binding_reason_plc_disconnected": "connect the read-only PLC monitor",
            "binding_reason_status_missing": "a current PLC snapshot is unavailable",
            "binding_reason_status_stale": "the PLC snapshot is stale",
            "binding_reason_snapshot_stale": "the PLC snapshot generation is stale",
            "binding_reason_snapshot_incoherent": "the FC04 snapshot is not coherent",
            "binding_reason_identity_mismatch": "the PLC snapshot identities do not match",
            "binding_reason_fingerprint_mismatch": "live calibration does not match the profile",
            "binding_reason_boot_mismatch": "the profile boot ID does not match the current controller boot",
            "binding_reason_capability_missing": "the controller does not advertise verified machine binding",
            "binding_reason_tool_fingerprint_unavailable": "control/runtime tool fingerprints must be equal and nonzero",
            "binding_reason_already_bound": "this recipe already has this profile binding",
            "binding_reason_sequence_active": "a sequence is active; wait until it stops",
        }
        thai = {
            "title": "ตัวอย่างโปรไฟล์ติดตั้ง · อ่านอย่างเดียว",
            "load": "โหลดโปรไฟล์การติดตั้ง…",
            "missing": "ตัวอย่างโปรไฟล์ · ไม่มีโปรไฟล์",
            "no_path": "ยังไม่ได้โหลดโปรไฟล์การติดตั้ง",
            "no_checks": "ไม่มีผลตรวจช่วงค่าของโปรไฟล์",
            "invalid_issue": "ปัญหา: โหลดหรือตรวจสอบโปรไฟล์ที่เลือกไม่สำเร็จ",
            "missing_reason": "โหลดโปรไฟล์การติดตั้งที่ถูกต้องเพื่อตรวจเป้าหมายในเครื่อง",
            "disconnected_reason": "ไม่มีภาพสถานะ PLC แบบอ่านอย่างเดียวที่เชื่อมต่ออยู่สำหรับเปรียบเทียบ",
            "unavailable_reason": "ไม่มีผลตรวจช่วงค่าในเครื่อง เนื่องจากสถานะ {reason}",
            "advisory": (
                "คำแนะนำช่วงเรขาคณิต/ข้อต่อ/Z สำหรับตัวอย่างในเครื่องเท่านั้น แผนผังเครื่องมือยังไม่ผ่านการทดสอบใช้งานจริง "
                "ไม่ได้ตรวจการชน ออฟเซ็ตเครื่องมือ หรือความปลอดภัยของการเคลื่อนที่ ไม่อนุญาตการเคลื่อนที่"
            ),
            "prefix": "ตัวอย่างโปรไฟล์",
            "unavailable": "ใช้ไม่ได้",
            "motion_no": "อนุญาตการเคลื่อนที่: ไม่",
            "range_issues": "ปัญหาช่วงค่า: ",
            "no_issue_count": "ไม่พบปัญหาช่วงเรขาคณิต/ข้อต่อ/Z ในเป้าหมาย {count} รายการ",
            "more_issues": "… และปัญหาช่วงค่าอีก {count} รายการ",
            "invalid": "ใช้ไม่ได้ · โปรไฟล์ไม่ถูกต้อง",
            "loaded": "โหลดในเครื่องแล้ว: {path} · ชื่อเครื่อง {machine_id}",
            "invalid_path": "{path} · {reason}",
            "state_missing": "ไม่มีโปรไฟล์",
            "state_profile_missing": "ไม่มีโปรไฟล์",
            "state_profile_invalid": "โปรไฟล์ไม่ถูกต้อง",
            "state_plc_disconnected": "ไม่ได้เชื่อมต่อ PLC",
            "state_invalid": "ไม่ถูกต้อง",
            "state_status_missing": "ไม่มีสถานะ PLC",
            "state_stale": "ข้อมูลเก่า",
            "state_status_stale": "สถานะเก่า",
            "state_snapshot_stale": "ภาพสถานะเก่า",
            "state_incoherent": "ข้อมูลไม่สอดคล้องกัน",
            "state_snapshot_incoherent": "ภาพสถานะไม่สอดคล้องกัน",
            "state_identity_mismatch": "ตัวตนไม่ตรงกัน",
            "state_fingerprint_mismatch": "ลายนิ้วมือไม่ตรงกัน",
            "state_ready": "พร้อมสำหรับตัวอย่างในเครื่อง",
            "fingerprint": " · ลายนิ้วมือ {fingerprint}",
            "bind_button": "ผูกโปรไฟล์กับสูตรนี้ · ในเครื่องเท่านั้น",
            "binding_available": "พร้อมหลังยืนยัน การดำเนินการนี้แก้ไขเฉพาะสูตรในเครื่องและไม่ส่งคำสั่งไปยังตัวควบคุม",
            "binding_unavailable": "ยังผูกในเครื่องไม่ได้: {reason}",
            "binding_confirm_title": "ผูกโปรไฟล์กับสูตรในเครื่อง",
            "binding_confirm": (
                "ผูกชื่อเครื่อง {machine_id} กับสูตรในเครื่องที่เปิดอยู่ โดยใช้ calibration {calibration} "
                "และลายนิ้วมือเครื่องมือสด {tool} หรือไม่ การดำเนินการนี้เขียนการผูกลงในสูตรในเครื่องเท่านั้น "
                "ไม่ส่งคำสั่งไปยังตัวควบคุมและไม่เปิดใช้งานปุ่มควบคุมจริง"
            ),
            "binding_saved": "เพิ่มการผูกโปรไฟล์ลงในสูตรในเครื่องแล้ว ไม่มีการส่งคำสั่งไปยังตัวควบคุม",
            "binding_reason_profile_missing": "โหลดโปรไฟล์การติดตั้งที่ตรวจสอบแล้ว",
            "binding_reason_profile_invalid": "โปรไฟล์การติดตั้งไม่ถูกต้อง",
            "binding_reason_plc_disconnected": "เชื่อมต่อมอนิเตอร์ PLC แบบอ่านอย่างเดียว",
            "binding_reason_status_missing": "ไม่มี snapshot ปัจจุบันจาก PLC",
            "binding_reason_status_stale": "snapshot จาก PLC เก่าแล้ว",
            "binding_reason_snapshot_stale": "generation ของ snapshot จาก PLC เก่าแล้ว",
            "binding_reason_snapshot_incoherent": "snapshot FC04 ไม่สอดคล้องกัน",
            "binding_reason_identity_mismatch": "ตัวตนใน snapshot ของ PLC ไม่ตรงกัน",
            "binding_reason_fingerprint_mismatch": "calibration สดไม่ตรงกับโปรไฟล์",
            "binding_reason_boot_mismatch": "boot ID ของโปรไฟล์ไม่ตรงกับ boot ปัจจุบันของตัวควบคุม",
            "binding_reason_capability_missing": "ตัวควบคุมไม่ได้แจ้งความสามารถการผูกเครื่องที่ยืนยันแล้ว",
            "binding_reason_tool_fingerprint_unavailable": "ลายนิ้วมือเครื่องมือของ control/runtime ต้องตรงกันและไม่เป็นศูนย์",
            "binding_reason_already_bound": "สูตรนี้มีการผูกโปรไฟล์นี้อยู่แล้ว",
            "binding_reason_sequence_active": "มีลำดับงานกำลังทำงาน รอให้หยุดก่อน",
        }
        catalog = thai if self.language == "th" else english
        return catalog[key]

    def _set_language(self, index: int):
        language = self.language_combo.itemData(index)
        if language not in ("en", "th") or language == self.language:
            return
        self.language = language
        ui_font = _configure_ui_font(QApplication.instance(), language)
        self.setStyleSheet(build_stylesheet(ui_font))
        self.setWindowTitle(translate("app.title", language))
        for widget, setter_name, key in self._localized_controls:
            getattr(widget, setter_name)(translate(key, language))
        self.file_toolbar.setWindowTitle(self._workspace_copy("toolbar_file"))
        self.program_toolbar.setWindowTitle(self._workspace_copy("toolbar_program"))
        self.simulation_toolbar.setWindowTitle(self._workspace_copy("toolbar_simulation"))
        for tab_index, key in enumerate((
            "workspace_program", "workspace_monitor", "workspace_teach", "workspace_physical",
        )):
            self.workspace_tabs.setTabText(tab_index, self._workspace_copy(key))
        self.monitor_tabs.setTabText(0, self._workspace_copy("monitor_status_tab"))
        self.monitor_tabs.setTabText(1, translate("tab.legacy_trends", language))
        self.monitor_tabs.setTabText(2, self._workspace_copy("profile_teach_tab"))
        self.monitor_tabs.setTabText(3, self._workspace_copy("controller_parameters_tab"))
        self.right_tabs.setTabText(0, translate("tab.virtual_cell", language))
        self.log_dock.setWindowTitle(self._workspace_copy("events_title"))
        for menu_key, target_menu in self._menus.items():
            target_menu.setTitle(self._workspace_copy(f"menu_{menu_key}"))
        self._menu_actions["new"].setText(translate("button.new", language))
        self._menu_actions["open"].setText(translate("button.open", language))
        self._menu_actions["save"].setText(translate("button.save", language))
        self._menu_actions["exit"].setText(self._workspace_copy("menu_exit"))
        self._menu_actions["undo"].setText(self._workspace_copy("menu_undo"))
        self._menu_actions["redo"].setText(self._workspace_copy("menu_redo"))
        self._menu_actions["validate"].setText(self._workspace_copy("menu_validate"))
        self._menu_actions["compile"].setText(self._workspace_copy("menu_compile"))
        for tab_index, key in enumerate((
            "workspace_program", "workspace_monitor", "workspace_teach", "workspace_physical",
        )):
            self._menu_actions[f"view_{tab_index}"].setText(self._workspace_copy(key))
        self._menu_actions["event_log"].setText(self._workspace_copy("menu_event_log"))
        self._menu_actions["reset_layout"].setText(self._workspace_copy("menu_reset_layout"))
        teach_points_title = getattr(self, "teach_points_title_label", None)
        if teach_points_title is not None:
            teach_points_title.setText(self._workspace_copy("teach.points_title"))
        elif hasattr(self, "teach_points_group"):
            self.teach_points_group.setTitle(self._workspace_copy("teach.points_title"))
        self._refresh_teach_points()
        self._menu_actions["about"].setText(self._workspace_copy("menu_about"))
        for key, button in self.buttons.items():
            if key == "pause":
                state = self.snapshot.state
                text_key = "button.resume" if state == ProgramState.PAUSED else "button.pause"
            else:
                text_key = f"button.{key}"
            button.setText(translate(text_key, language))
            button.setAccessibleName(button.text())
            button.setToolTip(self._workspace_copy(f"tooltip_{key}"))
        self.editor.set_language(language)
        self.project_type_picker.set_language(language)
        self.pose_view.set_language(language)
        self.legacy_telemetry_view.set_language(language)
        self.direct_psoc_panel.set_language(language)
        self._refresh_direct_sequence_relay_recovery_ui()
        self._direct_connection_changed(self.direct_psoc_panel.is_connected)
        self.industrial_workspace.set_language(language)
        run_label = (
            ("เริ่ม SFC" if self.program_kind == "sfc" else "เริ่มลำดับงาน")
            if language == "th" else
            ("Run SFC" if self.program_kind == "sfc" else "Run sequence")
        )
        self.sequence_execute_button.setText(run_label)
        self.sequence_execute_button.setAccessibleName(run_label)
        self.workspace_tabs.setTabText(
            self.workspace_tabs.indexOf(self.direct_psoc_panel),
            (
                "ควบคุม CODESYS" if language == "th" else "CODESYS Control"
            ) if self.direct_psoc_panel.backend_mode == "codesys" else (
                "ทดสอบ PSoC โดยตรง" if language == "th" else "Direct PSoC Test"
            ),
        )
        self.controller_parameters_page.set_language(language)
        self.fault_type_combo.blockSignals(True)
        for fault_index in range(self.fault_type_combo.count()):
            value = str(self.fault_type_combo.itemData(fault_index))
            self.fault_type_combo.setItemText(fault_index, translate(f"fault.{value}", language))
        self.fault_type_combo.blockSignals(False)
        self._set_manual_preview_status(self._manual_preview_status_key)
        self.profile_preview_group.setTitle(self._profile_preview_copy("title"))
        self.load_profile_button.setText(self._profile_preview_copy("load"))
        self.bind_profile_button.setText(self._profile_preview_copy("bind_button"))
        self.bind_profile_button.setAccessibleName(self.bind_profile_button.text())
        self.profile_preview_advisory.setText(self._profile_preview_copy("advisory"))
        self.teach_drive_controls.set_language(language)
        if self.monitor_worker is None and self._latest_live_status is None and not self._last_monitor_error:
            self.live_status_label.setText(translate("monitor.disconnected", language))
            self._live_details_base = translate("monitor.no_snapshot", language)
            self.live_status_details.setText(self._live_details_base)
        for channel, checkbox in enumerate(self.di_checkboxes, 1):
            checkbox.setText(f"{translate('label.digital_input', language)}{channel}")
        for channel, checkbox in enumerate(self.virtual_do_checkboxes, 1):
            checkbox.setText(f"{translate('label.digital_output_virtual', language)}{channel}")
        self._refresh_teach_capture_controls()
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        self._refresh_endpoint_controls()
        self._refresh_settings_apply_gate()
        if self._latest_live_status is not None:
            self._live_status_received(self._latest_live_status)
        else:
            self._refresh_teach_workspace_live_status()
        self._update_snapshot(self.snapshot)
        self._update_draft_status()

    def connect_monitor(self):
        if self.direct_psoc_panel.is_connected:
            self.statusBar().showMessage(
                "Disconnect the active controller control panel before connecting the read-only monitor.", 6000
            )
            return
        if self._monitor_requested:
            return
        worker = self.monitor_worker
        if worker is not None and worker.isRunning():
            self.statusBar().showMessage(
                "The OPC UA monitor is retiring; wait for it to close before reconnecting.",
                6000,
            )
            return
        try:
            endpoint = validate_opcua_endpoint(self.opcua_endpoint_edit.text())
        except ValueError as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self._last_monitor_error = None
        self._monitor_connected = False
        self._controller_settings_snapshot = None
        self.controller_parameters_page.invalidate_snapshot()
        self._last_live_received_monotonic = None
        self._live_details_base = translate("monitor.waiting_snapshot", self.language)
        self.live_status_details.setText(self._live_details_base)
        self._refresh_profile_preview()
        self._monitor_requested = True
        self._legacy_telemetry_requested = True
        self._last_legacy_telemetry_error = None
        self._last_legacy_telemetry_received_monotonic = None
        self._latest_legacy_telemetry = None
        self.legacy_telemetry_view.begin_session()
        self.legacy_telemetry_view.status_label.setText(
            "OPC UA TELEMETRY · CONNECTING · READ-ONLY"
        )
        worker = self._opcua_monitor_worker()
        self.legacy_telemetry_worker = worker
        worker.connect_opcua(endpoint)
        if not worker.isRunning():
            worker.start()
        self._refresh_endpoint_controls()
        self.connect_monitor_button.setEnabled(False)
        self.disconnect_monitor_button.setEnabled(True)
        self.live_status_label.setText(f"PLC MONITOR · CONNECTING · OPC UA · READ-ONLY · {endpoint}")
        self._log_message(
            f"Read-only CODESYS OPC UA monitor requested at {endpoint}. "
            "Status and I/O telemetry use the same validated frame; no writes or fallback connection are available."
        )

    def disconnect_monitor(self):
        worker = self.monitor_worker
        if worker is None or not self._monitor_requested:
            self._monitor_worker_finished()
            return
        worker.disconnect_extension()
        self.disconnect_monitor_button.setEnabled(False)
        self.live_status_label.setText("PLC MONITOR · DISCONNECTING · OPC UA · READ-ONLY")

    def _direct_connection_changed(self, connected: bool):
        self._refresh_endpoint_controls()
        self._refresh_program_controls(refresh_execution_status=not self.direct_psoc_panel.sequence_active)
        if hasattr(self, "capture_teach_button"):
            self._refresh_teach_capture_controls()
            self._refresh_teach_workspace_live_status()

    def _direct_status_changed(self, message: str):
        self._log_message(message)
        refresh_controls = getattr(self, "_refresh_program_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        if hasattr(self, "teach_live_status"):
            self._refresh_teach_workspace_live_status()

    def _program_control_text(self, key: str) -> str:
        text = {
            "connect_direct": ("Connect", "เชื่อมต่อ"),
            "connect_codesys": ("Connect", "เชื่อมต่อ"),
            "disconnect": ("Disconnect", "ตัดการเชื่อมต่อ"),
            "arm": ("Enable", "เปิดใช้"),
            "disarm": ("Disable", "ปิดใช้"),
            "reset_fault": ("Reset Fault", "รีเซ็ต Fault"),
            "connect_direct_tip": ("Connect to Direct PSoC.", "เชื่อมต่อ Direct PSoC"),
            "connect_codesys_tip": (
                "Connect to the CODESYS read-only monitor.",
                "เชื่อมต่อมอนิเตอร์ CODESYS แบบอ่านอย่างเดียว",
            ),
            "connect_codesys_control_tip": (
                "Connect to the explicit CODESYS OPC UA count-control interface.",
                "เชื่อมต่อส่วนควบคุม CODESYS OPC UA สำหรับคำสั่งแบบ encoder count",
            ),
            "direct": ("Direct PSoC", "PSoC โดยตรง"),
            "codesys": ("CODESYS monitor", "มอนิเตอร์ CODESYS"),
            "connected": ("Connected", "เชื่อมต่อแล้ว"),
            "connecting": ("Connecting", "กำลังเชื่อมต่อ"),
            "disconnected": ("Disconnected", "ตัดการเชื่อมต่อแล้ว"),
            "armed": ("controls enabled", "เปิดใช้ตัวควบคุมแล้ว"),
            "disarmed": ("controls disabled", "ปิดใช้ตัวควบคุมแล้ว"),
            "read_only": ("read-only", "อ่านอย่างเดียว"),
            "control": ("control", "ควบคุม"),
        }
        english, thai = text[key]
        return thai if self.language == "th" else english

    def _selected_control_backend(self) -> str | None:
        mode = getattr(getattr(self, "editor", None), "execution_mode", None)
        if mode == "direct_psoc":
            return "direct_psoc"
        if mode == "codesys":
            return "codesys"
        return None

    def _control_panel_matches_document(self) -> bool:
        expected = self._selected_control_backend()
        actual = getattr(self.direct_psoc_panel, "backend_mode", expected)
        return bool(expected and actual == expected)

    def _refresh_program_controls(self, *, refresh_execution_status: bool = False):
        if not hasattr(self, "program_connect_button") or not hasattr(self, "direct_psoc_panel"):
            return
        direct_mode = self.editor.execution_mode == "direct_psoc"
        codesys_mode = self.editor.execution_mode == "codesys"
        codesys_count_mode = bool(codesys_mode and uses_count_backend(self.document))
        control_mode = direct_mode or codesys_mode
        expected_backend = "direct_psoc" if direct_mode else "codesys"
        direct = self.direct_psoc_panel
        valid_codesys_endpoint = False
        if codesys_mode:
            try:
                configured_endpoint = validate_opcua_endpoint(self.opcua_endpoint_edit.text())
                valid_codesys_endpoint = True
            except ValueError:
                configured_endpoint = None
        else:
            configured_endpoint = None
        if not direct.is_connected and not direct.sequence_active:
            try:
                if direct_mode and direct.backend_mode != "direct_psoc":
                    direct.configure_backend("direct_psoc")
                elif codesys_mode and configured_endpoint and (
                    direct.backend_mode != "codesys"
                    or direct.backend_endpoint != configured_endpoint
                ):
                    direct.configure_backend(
                        "codesys",
                        client_factory=lambda selected=configured_endpoint: _new_opcua_control_client(selected),
                        service_factory=_new_opcua_control_service,
                        endpoint=configured_endpoint,
                    )
            except (RuntimeError, ValueError):
                pass
        if direct.backend_mode == "codesys":
            tab_title = "CODESYS Control" if self.language != "th" else "ควบคุม CODESYS"
        else:
            tab_title = "ทดสอบ PSoC โดยตรง" if self.language == "th" else "Direct PSoC Test"
        self.workspace_tabs.setTabText(self.workspace_tabs.indexOf(direct), tab_title)
        direct_connected = direct.is_connected
        backend_matches = direct.backend_mode == expected_backend
        sequence_recovery = direct.sequence_recovery_pending and control_mode and backend_matches
        monitor_requested = self._monitor_requested or self._legacy_telemetry_requested
        legacy_cartesian_codesys = codesys_mode and not codesys_count_mode
        if self.program_kind == "welcome":
            self.sequence_execute_button.setEnabled(False)
            self.sequence_execute_button.setToolTip("Choose Sequence or SFC before running a program.")
        elif self.program_kind == "sfc":
            controller = getattr(getattr(self, "_sfc_workbench", None), "host_controller", None)
            self.sequence_execute_button.setEnabled(
                not self._sequence_document_locked
                and bool(getattr(getattr(controller, "run_button", None), "isEnabled", lambda: False)())
            )
            self.sequence_execute_button.setToolTip(
                "Run the active SFC through its gated controller path."
                if self.language == "en" else "เริ่ม SFC ผ่านช่องทางควบคุมที่มี gate"
            )
        else:
            self.sequence_execute_button.setEnabled(not self._sequence_document_locked)
        if self.program_kind == "sequence" and legacy_cartesian_codesys:
            self.sequence_execute_button.setToolTip(
                "CODESYS control uses encoder counts. Create a CODESYS count recipe before running; existing Cartesian points are not converted."
                if self.language == "en" else
                "การควบคุม CODESYS ใช้ encoder counts ให้สร้างสูตร CODESYS แบบ count ก่อนเริ่ม โดยไม่มีการแปลงจุด Cartesian เดิม"
            )
        elif self.program_kind == "sequence":
            self.sequence_execute_button.setToolTip(
                "Run the selected sequence in the selected execution mode; physical modes require explicit confirmation."
                if self.language == "en" else
                "เริ่มลำดับงานตามโหมดที่เลือก โหมดเครื่องจริงต้องยืนยันก่อนทุกครั้ง"
            )
        self.program_connect_button.setText(
            ("รีเฟรชสถานะ" if self.language == "th" else "Refresh status")
            if sequence_recovery and not direct_connected
            else self._program_control_text("connect_direct" if direct_mode else "connect_codesys")
        )
        self.program_connect_button.setAccessibleName(self.program_connect_button.text())
        self.program_connect_button.setToolTip(
            ("เชื่อมต่อช่องทางเดิมเพื่ออ่านสถานะ โดยยังล็อกการรันอยู่"
             if self.language == "th" else
             "Reconnect to the same controller to read status. Execution remains locked.")
            if sequence_recovery and not direct_connected
            else self._program_control_text(
                "connect_direct_tip" if direct_mode else
                "connect_codesys_control_tip" if codesys_mode else
                "connect_codesys_tip"
            )
        )
        self.program_connect_button.setEnabled(
            not monitor_requested
            and not direct_connected
            and (
                not direct.sequence_active
                or sequence_recovery
                or (bool(getattr(direct, "sfc_recovery_pending", False)) and backend_matches)
            )
        )
        direct.connect_button.setEnabled(
            not direct_connected
            and backend_matches
            and (not codesys_mode or valid_codesys_endpoint)
        )
        self.program_disconnect_button.setText(self._program_control_text("disconnect"))
        self.program_disconnect_button.setAccessibleName(self.program_disconnect_button.text())
        self.program_disconnect_button.setEnabled(
            direct_connected or monitor_requested
        )
        for button, key, source in (
            (self.program_arm_button, "arm", direct.arm_button),
            (self.program_disarm_button, "disarm", direct.disarm_button),
            (self.program_reset_fault_button, "reset_fault", direct.reset_fault_button),
        ):
            button.setText(self._program_control_text(key))
            button.setAccessibleName(button.text())
            button.setEnabled(control_mode and backend_matches and source.isEnabled())

        if direct_mode or codesys_mode:
            connection = (
                "connected" if getattr(direct, "_connected", False) and backend_matches else
                "connecting" if direct_connected else "disconnected"
            )
            arm_state = "armed" if getattr(direct, "_armed", False) else "disarmed"
            endpoint = (
                direct.backend_endpoint if codesys_mode else
                direct.connect_button.text().partition("·")[2].strip()
            )
            mode_label = (
                self._program_control_text("direct") if direct_mode else "CODESYS OPC UA control"
            )
            backend_warning = (
                " · disconnect to switch transport" if direct_connected and not backend_matches else ""
            )
            self.program_control_status_label.setText(
                f"{mode_label} · "
                f"{self._program_control_text(connection)} · "
                f"{self._program_control_text(arm_state)} · {endpoint}{backend_warning}"
            )
            self.mode_label.setText(f"MODE · {mode_label}")
            self.mode_label.setToolTip(mode_label)
            link = self._program_control_text(connection).upper()
            armed = self._program_control_text(arm_state).upper()
            self.robot_status.setText(f"ROBOT · {mode_label} · {link} · {armed}")
            self.program_status.setText(f"PROGRAM · {mode_label} · {self._direct_sequence_state.upper()}")
            if refresh_execution_status and not direct.sequence_active:
                self.execution_status_panel.set_status({
                    "mode": mode_label,
                    "state": "idle",
                    "message": self.program_control_status_label.text(),
                    "stop_enabled": direct_connected and backend_matches and direct.stop_button.isEnabled(),
                })
            if not direct.sequence_active:
                self.execution_status_panel.stop_button.setEnabled(
                    direct_connected and backend_matches and direct.stop_button.isEnabled()
                )
            if hasattr(self, "industrial_workspace"):
                self.industrial_workspace.refresh_controller_controls()
            return

        connection = (
            "connected" if self._monitor_connected and not self._last_monitor_error else
            "connecting" if monitor_requested else "disconnected"
        )
        endpoint = f"OPC UA · {self.opcua_endpoint_edit.text().strip()}"
        self.program_control_status_label.setText(
            f"{self._program_control_text('codesys')} · "
            f"{self._program_control_text(connection)} · "
            f"{self._program_control_text('read_only')} · {endpoint}"
            + (
                f" · Direct PSoC {self._program_control_text('connected')}, "
                f"{self._program_control_text('armed' if getattr(direct, '_armed', False) else 'disarmed')}"
                if direct_connected else ""
            )
        )
        self.mode_label.setText(f"MODE · CODESYS · {self._program_control_text('read_only')}")
        self.mode_label.setToolTip(self._program_control_text('read_only'))
        self.robot_status.setText(f"ROBOT · CODESYS · {self._program_control_text(connection).upper()} · READ-ONLY")
        if self._codesys_sequence_mode is None:
            self.program_status.setText("PROGRAM · CODESYS · IDLE")
            if refresh_execution_status:
                self.execution_status_panel.set_status({
                    "mode": "CODESYS",
                    "state": "idle",
                    "message": self.program_control_status_label.text(),
                    "stop_enabled": False,
                })
        else:
            mode = self._codesys_sequence_mode
            state = self._sequence_status_state(mode.status.phase, mode.status.request_phase)
            if self._codesys_sequence_outcome_unknown is not None:
                state = "fault"
            self.program_status.setText(f"PROGRAM · CODESYS · {state.upper()}")
        if hasattr(self, "industrial_workspace"):
            self.industrial_workspace.refresh_controller_controls()

    def _program_connect_control(self):
        mode = getattr(getattr(self, "editor", None), "execution_mode", None)
        if getattr(self.direct_psoc_panel, "sequence_recovery_pending", False):
            if (self._selected_control_backend() == self.direct_psoc_panel.backend_mode
                    and not self.direct_psoc_panel.is_connected):
                self.direct_psoc_panel.connect_direct()
                self._refresh_program_controls()
            return
        if bool(getattr(self.direct_psoc_panel, "sfc_recovery_pending", False)):
            expected = "direct_psoc" if mode == "direct_psoc" else "codesys" if mode == "codesys" else None
            if self.direct_psoc_panel.backend_mode != expected:
                self.statusBar().showMessage(
                    "Reconnect the original backend to observe the unresolved SFC. Backend changes remain blocked.", 6000
                )
                return
            # Recover the existing transport configuration, without replacing
            # its command owner or declaring the previous physical outcome safe.
            self.direct_psoc_panel.connect_direct()
            self._refresh_program_controls()
            return
        if mode == "direct_psoc":
            configure = getattr(self.direct_psoc_panel, "configure_backend", None)
            if callable(configure):
                try:
                    configure("direct_psoc")
                except RuntimeError as exc:
                    self.statusBar().showMessage(str(exc), 6000)
                    return
            if hasattr(self, "workspace_tabs"):
                direct_title = "ทดสอบ PSoC โดยตรง" if self.language == "th" else "Direct PSoC Test"
                self.workspace_tabs.setTabText(
                    self.workspace_tabs.indexOf(self.direct_psoc_panel), direct_title
                )
            self.direct_psoc_panel.connect_direct()
        elif mode == "codesys":
            try:
                endpoint = validate_opcua_endpoint(self.opcua_endpoint_edit.text())
                self.direct_psoc_panel.configure_backend(
                    "codesys",
                    client_factory=lambda selected=endpoint: _new_opcua_control_client(selected),
                    service_factory=_new_opcua_control_service,
                    endpoint=endpoint,
                )
            except (ValueError, RuntimeError) as exc:
                self.statusBar().showMessage(str(exc), 8000)
                return
            self.direct_psoc_panel.connect_direct()
            self._refresh_endpoint_controls()
            tab_title = "CODESYS Control" if self.language != "th" else "ควบคุม CODESYS"
            self.workspace_tabs.setTabText(
                self.workspace_tabs.indexOf(self.direct_psoc_panel), tab_title
            )
        else:
            self.connect_monitor()
        self._refresh_program_controls()

    def _program_disconnect_control(self):
        if self.direct_psoc_panel.is_connected:
            self.direct_psoc_panel.disconnect()
        elif self._monitor_requested or self._legacy_telemetry_requested:
            self.disconnect_monitor()
        self._refresh_program_controls()

    def _program_arm_controls(self):
        if self._selected_control_backend() is not None:
            if not self._control_panel_matches_document():
                self.statusBar().showMessage(
                    "Connect the control panel using the selected project backend first.", 6000
                )
                return
            self.direct_psoc_panel.arm_button.click()

    def _program_disarm_controls(self):
        if self._selected_control_backend() is not None:
            if not self._control_panel_matches_document():
                self.statusBar().showMessage(
                    "Connect the control panel using the selected project backend first.", 6000
                )
                return
            self.direct_psoc_panel.disarm_button.click()

    def _program_reset_fault(self):
        if self._selected_control_backend() is not None:
            if not self._control_panel_matches_document():
                self.statusBar().showMessage(
                    "Connect the control panel using the selected project backend first.", 6000
                )
                return
            self.direct_psoc_panel.reset_fault_button.click()

    def connect_legacy_telemetry(self):
        """Compatibility entry point; I/O telemetry shares the OPC UA session."""
        self.connect_monitor()

    def disconnect_legacy_telemetry(self):
        """Compatibility entry point; the central OPC UA session owns telemetry."""
        self.disconnect_monitor()

    def _opcua_monitor_worker(self) -> OpcUaReadOnlyMonitorWorker:
        worker = self.monitor_worker
        if worker is None or not worker.isRunning():
            worker = OpcUaReadOnlyMonitorWorker(parent=self)
            worker.status_received.connect(self._live_status_received)
            worker.connection_state.connect(self._live_connection_state)
            worker.error_message.connect(self._live_monitor_error)
            worker.telemetry_received.connect(self._legacy_telemetry_received)
            worker.legacy_connection_state.connect(self._legacy_telemetry_connection_state)
            worker.legacy_error_message.connect(self._legacy_telemetry_error)
            worker.finished.connect(self._monitor_worker_finished)
            self.monitor_worker = worker
        return worker

    def _using_opcua_transport(self) -> bool:
        return True

    def _codesys_sequence_write_gate(self, request: ControlRequest, status) -> bool:
        """Consume only one exact request issued by the active sequence owner."""
        with self._codesys_authorized_requests_lock:
            authorized = request in self._codesys_authorized_requests
            if authorized:
                self._codesys_authorized_requests.discard(request)
            gate_open = self._codesys_sequence_gate_open
        if (
            not authorized
            or not gate_open
            or self._using_opcua_transport()
            or request.operation not in _CODESYS_SEQUENCE_WRITE_OPERATIONS
            or status is None
            or self._status_is_prototype(status)
        ):
            return False

        try:
            now = time.monotonic()
            transport_age_ms = (now - status.received_monotonic_s) * 1000.0
            snapshot_age_ms = status.snapshot_age_ms(now)
            control = status.control
            runtime = status.runtime
            boot_id = request.boot_id
            if (
                not math.isfinite(transport_age_ms)
                or not 0 <= transport_age_ms <= MAX_LIVE_STATUS_AGE_MS
                or not math.isfinite(snapshot_age_ms)
                or not 0 <= snapshot_age_ms <= MAX_LIVE_STATUS_AGE_MS
                or type(boot_id) is not int
                or boot_id == 0
                or control.boot_id != boot_id
                or runtime.boot_id != boot_id
                or control.boot_id != runtime.boot_id
                or control.capabilities & self._codesys_required_capabilities
                != self._codesys_required_capabilities
            ):
                return False

            if request.operation == Operation.HELLO:
                return bool(
                    request.session_id != 0
                    and control.session_id == runtime.session_id == 0
                    and control.command_owner == runtime.command_owner == 0
                    and runtime.error == 0
                    and runtime.controller_fault_word == 0
                    and runtime.program_state in {
                        int(PlcProgramState.EMPTY),
                        int(PlcProgramState.READY),
                        int(PlcProgramState.DONE),
                        int(PlcProgramState.ABORTED),
                    }
                )

            if (
                control.session_id != request.session_id
                or runtime.session_id != request.session_id
                or request.session_id == 0
            ):
                return False
            if request.operation != Operation.STOP and (
                control.lease_remaining_ms <= 0
                or runtime.error != 0
                or runtime.controller_fault_word != 0
            ):
                return False
            return True
        except (AttributeError, TypeError, ValueError, OverflowError):
            return False

    def _queue_codesys_sequence_request(self, request: ControlRequest) -> bool:
        """Route a lifecycle-owned request through the shared serialized worker."""
        if self._using_opcua_transport():
            return False
        worker = self.monitor_worker
        with self._codesys_authorized_requests_lock:
            if (
                not self._codesys_sequence_gate_open
                or self._codesys_sequence_mode is None
                or request.operation not in _CODESYS_SEQUENCE_WRITE_OPERATIONS
            ):
                return False
            self._codesys_authorized_requests.add(request)
        if (
            worker is None
            or not worker.isRunning()
            or not self._monitor_connected
            or self._last_monitor_error
        ):
            with self._codesys_authorized_requests_lock:
                self._codesys_authorized_requests.discard(request)
            return False
        try:
            accepted = worker.queue_extension_request(request)
        except (RuntimeError, TypeError, ValueError):
            accepted = False
        if accepted:
            # The worker may publish as soon as the queue wakes it. From this
            # point onward a lost reply is an unknown PLC outcome, not proof
            # that the request never arrived.
            self._codesys_sequence_request_may_have_reached_plc = True
        if not accepted:
            with self._codesys_authorized_requests_lock:
                self._codesys_authorized_requests.discard(request)
        return accepted

    def _codesys_request_published(self, request: ControlRequest):
        with self._codesys_authorized_requests_lock:
            self._codesys_authorized_requests.discard(request)
        self._codesys_sequence_request_published = True
        mode = self._codesys_sequence_mode
        if mode is not None:
            mode.request_published(request)
            self._refresh_codesys_sequence_status()

    def _codesys_request_rejected(self, request: ControlRequest, reason: str):
        with self._codesys_authorized_requests_lock:
            self._codesys_authorized_requests.discard(request)
        if not self._codesys_sequence_request_published:
            # This callback is emitted before the worker calls the transport;
            # if nothing has been published yet the PLC cannot own this run.
            self._codesys_sequence_request_may_have_reached_plc = False
        mode = self._codesys_sequence_mode
        if mode is not None:
            mode.request_rejected(request, reason)
            self._log_message(
                f"CODESYS sequence request {request.operation.name}#{request.request_id} rejected: {reason}"
            )
            self._refresh_codesys_sequence_status()

    def _codesys_write_error(self, message: str):
        with self._codesys_authorized_requests_lock:
            self._codesys_sequence_gate_open = False
            self._codesys_authorized_requests.clear()
        if self._codesys_sequence_request_may_have_reached_plc:
            self._codesys_sequence_outcome_unknown = (
                "PLC write outcome is uncertain. Studio closed the write gate; "
                "it will not replay the request. Reconnect and inspect PLC ownership, "
                "or let the PLC watchdog return it to SAFE."
            )
        self._log_message(
            "CODESYS sequence transport write failed; result may be uncertain and no request will be replayed: "
            + str(message)
        )
        if self._codesys_sequence_mode is not None:
            self.execution_status_panel.set_status({
                "mode": "CODESYS",
                "state": "fault",
                "current_block_id": self._live_source_block_id,
                "message": "PLC write result is uncertain; Studio closed the write gate and will not retry.",
            })
            self._set_sequence_document_locked(True)

    def _refresh_codesys_sequence_status(self):
        mode = self._codesys_sequence_mode
        if mode is None:
            return
        status = mode.status
        phase = status.phase
        lifecycle_released = mode.lifecycle.state.name == "RELEASED"
        if lifecycle_released:
            self._codesys_sequence_outcome_unknown = None
            self._codesys_sequence_request_may_have_reached_plc = False
        instruction_count = status.instruction_count
        active_pc = status.active_pc
        progress_value = None
        if (
            type(instruction_count) is int and instruction_count > 0
            and type(active_pc) is int and 0 <= active_pc <= instruction_count
        ):
            progress_value = active_pc / instruction_count
        message = status.error or status.detail
        state = self._sequence_status_state(phase, status.request_phase)
        if phase == CodesysSequencePhase.PAUSED:
            message = f"{message} · PLC run is paused"
        elif instruction_count is not None:
            message = f"{message} · PLC PC {active_pc}/{instruction_count}"
        if self._codesys_sequence_outcome_unknown is not None:
            state = "fault"
            message = self._codesys_sequence_outcome_unknown
        stop_enabled = self._codesys_sequence_stop_available(mode)
        self.execution_status_panel.set_status({
            "mode": "CODESYS",
            "state": state,
            "current_block_id": self._live_source_block_id,
            "message": message,
            "progress_value": progress_value,
            "progress_label": "PLC instructions",
            "stop_enabled": stop_enabled,
        })
        safely_not_started = (
            phase in (CodesysSequencePhase.IDLE, CodesysSequencePhase.FAILED)
            and not self._codesys_sequence_request_may_have_reached_plc
        )
        active = (
            self._codesys_sequence_outcome_unknown is not None
            or not lifecycle_released and not safely_not_started
        )
        self._set_sequence_document_locked(active)
        with self._codesys_authorized_requests_lock:
            if lifecycle_released or safely_not_started:
                self._codesys_sequence_gate_open = False
                self._codesys_authorized_requests.clear()

    def _codesys_sequence_stop_available(self, mode) -> bool:
        """Enable STOP only while this lifecycle owns a fresh, active PLC run."""
        if (
            self._codesys_sequence_outcome_unknown is not None
            or not self._codesys_sequence_gate_open
            or not self._monitor_connected
            or self._last_monitor_error
        ):
            return False
        if mode.lifecycle.state.name != "EXECUTING" or mode.status.phase not in (
            CodesysSequencePhase.RUNNING,
            CodesysSequencePhase.PAUSING,
            CodesysSequencePhase.PAUSED,
            CodesysSequencePhase.RESUMING,
        ):
            return False
        status = self._latest_live_status
        if status is None or self._status_is_prototype(status):
            return False
        try:
            transport_age_ms = (time.monotonic() - self._last_live_received_monotonic) * 1000
            snapshot_age_ms = status.snapshot_age_ms(time.monotonic())
        except (AttributeError, TypeError, ValueError):
            return False
        return (
            math.isfinite(transport_age_ms)
            and math.isfinite(snapshot_age_ms)
            and 0 <= transport_age_ms <= MAX_LIVE_STATUS_AGE_MS
            and 0 <= snapshot_age_ms <= MAX_LIVE_STATUS_AGE_MS
        )

    @staticmethod
    def _sequence_status_state(phase, request_phase):
        if phase == CodesysSequencePhase.IDLE:
            return "idle"
        if phase == CodesysSequencePhase.RUNNING:
            return "running"
        if phase == CodesysSequencePhase.PAUSED:
            return "running"
        if phase == CodesysSequencePhase.COMPLETED:
            return "completed"
        if phase in (CodesysSequencePhase.FAULTED, CodesysSequencePhase.FAILED):
            return "fault"
        if request_phase == RequestPhase.ACCEPTED:
            return "accepted"
        return "pending"

    def _set_sequence_document_locked(self, locked: bool):
        locked = bool(locked)
        if self._sequence_document_locked == locked:
            return
        self._sequence_document_locked = locked
        self.editor.set_execution_locked(locked)
        for key in ("new", "open", "save"):
            self.buttons[key].setEnabled(not locked)
            action = self._menu_actions.get(key) if hasattr(self, "_menu_actions") else None
            if action is not None:
                action.setEnabled(not locked)
        for key in ("undo", "redo"):
            action = self._menu_actions.get(key) if hasattr(self, "_menu_actions") else None
            if action is not None:
                action.setEnabled(not locked and (
                    self.editor.undo_stack.canUndo() if key == "undo"
                    else self.editor.undo_stack.canRedo()
                ))
        self.sequence_execute_button.setEnabled(not locked)
        self._refresh_program_controls()
        if hasattr(self, "bind_profile_button"):
            self._refresh_profile_binding_controls()
        if hasattr(self, "capture_teach_button"):
            self._refresh_teach_capture_controls()

    def _set_edit_action_enabled(self, key: str, enabled: bool):
        action = self._menu_actions.get(key) if hasattr(self, "_menu_actions") else None
        if action is not None:
            action.setEnabled(bool(enabled) and not self._sequence_document_locked)

    def _undo_program(self):
        if not self._program_edits_are_locked():
            stack = self._active_undo_stack()
            if stack is not None:
                stack.undo()

    def _redo_program(self):
        if not self._program_edits_are_locked():
            stack = self._active_undo_stack()
            if stack is not None:
                stack.redo()

    def _run_active_program(self):
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            controller = getattr(workbench, "host_controller", None)
            if controller is None:
                self.statusBar().showMessage("SFC controller path is unavailable.", 6000)
                return
            controller._run()
            return
        if self.program_kind == "sequence":
            self.execute_sequence()
            return
        self.statusBar().showMessage("Choose Sequence or SFC before running a program.", 5000)

    def execute_sequence(self):
        """Start the selected physical sequence mode after its own fresh gates."""
        if getattr(self, "program_kind", "sequence") != "sequence":
            self.statusBar().showMessage(
                "The active project is not a Sequence; the hidden Sequence editor was not run.", 6000
            )
            return
        if self._sequence_document_locked:
            self.statusBar().showMessage("A sequence is active; editing is locked until it stops.", 6000)
            return
        mode_name = self.editor.execution_mode
        count_backend_mode = bool(
            mode_name == "codesys" and uses_count_backend(self.document)
        )
        if mode_name == "codesys" and not count_backend_mode:
            self._show_sequence_start_blocker(
                "CODESYS OPC UA control",
                "This control interface runs encoder-count recipes only. Create a CODESYS count recipe before running; existing Cartesian points are not converted.",
            )
            return
        run_document = copy.deepcopy(self.document)
        if uses_count_backend(run_document):
            run_document["simulation_only"] = False
        try:
            validated = validate_project(run_document)
        except (ProgramValidationError, TypeError, ValueError) as exc:
            self._show_sequence_start_blocker(mode_name, str(exc))
            return
        blockers = validate_execution_mode(
            validated, mode_name, damaged_do_channels=self._damaged_do_channels,
            allow_hosted_codesys_count_payload_estimate=count_backend_mode,
        )
        if blockers:
            self._show_sequence_start_blocker(mode_name, " ".join(blockers))
            return

        if mode_name == "direct_psoc":
            if self._monitor_requested or self._legacy_telemetry_requested:
                self._show_sequence_start_blocker(
                    "Direct PSoC",
                    "Disconnect the CODESYS monitor and legacy telemetry worker before Direct PSoC execution.",
                )
                return
            if not self.direct_psoc_panel.is_connected:
                self._show_sequence_start_blocker(
                    "Direct PSoC",
                    "Connect Direct PSoC and enable physical controls first. Studio will not connect or enable controls automatically.",
                )
                return
            if getattr(self.direct_psoc_panel, "backend_mode", "direct_psoc") != "direct_psoc":
                self._show_sequence_start_blocker(
                    "Direct PSoC",
                    "The active panel is connected to another backend. Disconnect it, then reconnect Direct PSoC.",
                )
                return
            answer = QMessageBox.warning(
                self,
                "Confirm Direct PSoC sequence",
                "This will send the selected supported blocks to the connected PSoC. "
                "Confirm that every other command producer is stopped and the cell is clear. "
                "Studio will not enable drives or claim physical completion from a Modbus write echo.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self._direct_last_active_node_id = None
            clear_direct_marker = getattr(self.editor, "set_direct_active_node", None)
            if callable(clear_direct_marker):
                clear_direct_marker(None)
            self.direct_psoc_panel.start_sequence(
                validated.data,
                confirmed_exclusive_control=True,
            )
            return

        if mode_name != "codesys":
            self._show_sequence_start_blocker(mode_name, f"Unsupported execution mode {mode_name!r}.")
            return
        if count_backend_mode:
            if self._monitor_requested or self._legacy_telemetry_requested:
                self._show_sequence_start_blocker(
                    "CODESYS OPC UA count",
                    "Disconnect the read-only monitor before using the CODESYS control session. The control panel owns the only OPC UA command and telemetry session.",
                )
                return
            if not self.direct_psoc_panel.is_connected:
                self._show_sequence_start_blocker(
                    "CODESYS OPC UA count",
                    "Connect the CODESYS OPC UA control panel and enable controls first. Studio will not connect or enable controls automatically.",
                )
                return
            if self.direct_psoc_panel.backend_mode != "codesys":
                self._show_sequence_start_blocker(
                    "CODESYS OPC UA count",
                    "The active panel is connected to another backend. Disconnect it, then connect CODESYS OPC UA control.",
                )
                return
            if not self.direct_psoc_panel._armed:
                self._show_sequence_start_blocker(
                    "CODESYS OPC UA count",
                    "Enable controls from the connected CODESYS OPC UA panel first.",
                )
                return
            answer = QMessageBox.warning(
                self,
                "Confirm CODESYS count sequence",
                "This sends the selected encoder-count blocks through the CODESYS manual-control interface. "
                "Cartesian CODESYS programs are not translated or run by this count backend. "
                "Confirm that every other command producer is stopped and the cell is clear. "
                "Studio will not enable drives or treat a mailbox acknowledgement as motion completion.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self._direct_last_active_node_id = None
            self.direct_psoc_panel.start_sequence(
                validated.data,
                confirmed_exclusive_control=True,
            )
            return
        if self.direct_psoc_panel.is_connected or self.direct_psoc_panel.sequence_active:
            self._show_sequence_start_blocker(
                "CODESYS",
                "Disconnect Direct PSoC before starting a CODESYS sequence.",
            )
            return
        status = (
            self._latest_live_status
            if self._monitor_connected and not self._last_monitor_error
            else None
        )
        if status is None or self._status_is_prototype(status):
            if not self._monitor_requested:
                self.connect_monitor()
            self._show_sequence_start_blocker(
                "CODESYS",
                "A fresh, commissioned CODESYS status snapshot is required. Connect the read-only monitor and retry after it reports live identity.",
            )
            return

        draft = analyze_live_draft(validated.data)
        eligibility = evaluate_live_eligibility(draft, status, time.monotonic())
        live_blockers = tuple(
            blocker for blocker in eligibility.blockers if blocker != "session_inactive"
        )
        if live_blockers:
            self._show_sequence_start_blocker(
                "CODESYS",
                "CODESYS live preflight blocked before any write: " + ", ".join(live_blockers),
            )
            return

        answer = QMessageBox.warning(
            self,
            "Confirm CODESYS sequence",
            "This will acquire the PLC command session, upload this exact program image, and request RUN. "
            "Confirm that every other command producer is stopped and the cell is clear.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        if self._codesys_sequence_mode is not None:
            phase = self._codesys_sequence_mode.status.phase
            lifecycle_released = self._codesys_sequence_mode.lifecycle.state.name == "RELEASED"
            safely_not_started = (
                phase in (CodesysSequencePhase.COMPLETED, CodesysSequencePhase.FAILED)
                and not self._codesys_sequence_request_published
            )
            if not lifecycle_released and not safely_not_started:
                self._show_sequence_start_blocker(
                    "CODESYS",
                    "The previous PLC session has not confirmed RELEASE_SESSION. Reconnect and inspect PLC ownership, or restart Studio after the PLC watchdog has returned it to SAFE; this run will not be replayed.",
                )
                return
        self._codesys_sequence_mode = CodesysSequenceMode(self._queue_codesys_sequence_request)
        self._codesys_required_capabilities = required_capabilities(draft.compiled.image)
        self._codesys_sequence_request_published = False
        self._codesys_sequence_request_may_have_reached_plc = False
        self._codesys_sequence_outcome_unknown = None
        with self._codesys_authorized_requests_lock:
            self._codesys_sequence_gate_open = True
            self._codesys_authorized_requests.clear()
        self._set_sequence_document_locked(True)
        try:
            self._codesys_sequence_mode.start(
                validated.data,
                status,
                execution_mode="codesys",
            )
        except (UploadRejected, RuntimeError, TypeError, ValueError) as exc:
            with self._codesys_authorized_requests_lock:
                self._codesys_sequence_gate_open = False
                self._codesys_authorized_requests.clear()
            self._set_sequence_document_locked(False)
            self._refresh_codesys_sequence_status()
            self._log_message(f"CODESYS sequence start blocked before/at queue: {exc}")
            self.statusBar().showMessage(str(exc), 10000)
            return
        self._refresh_codesys_sequence_status()

    def _show_sequence_start_blocker(self, mode_name: str, message: str):
        self.execution_status_panel.set_status({
            "mode": mode_name,
            "state": "idle",
            "message": f"Start blocked before sending a request: {message}",
        })
        self._log_message(f"Sequence start blocked · {mode_name} · {message}")
        self.statusBar().showMessage(message, 10000)

    def stop_sequence(self):
        """Stop one active selected execution through its existing owner."""
        workbench = getattr(self, "_sfc_workbench", None)
        if getattr(self, "program_kind", "sequence") == "sfc" and workbench is not None:
            # A controller owned SFC has priority over the local simulator and
            # uses the SFC controller's correlated terminal-stop path.
            controller = getattr(workbench, "host_controller", None)
            if controller is not None and getattr(controller, "active", False):
                stop_button = getattr(controller, "stop_button", None)
                if stop_button is not None:
                    stop_button.click()
                return
            if getattr(workbench, "_simulation_running", False):
                workbench._stop()
                return
        if self.direct_psoc_panel.sequence_active:
            if not self.direct_psoc_panel.stop_sequence():
                backend_name = (
                    "CODESYS OPC UA"
                    if self.direct_psoc_panel.backend_mode == "codesys"
                    else "Direct PSoC"
                )
                self.statusBar().showMessage(
                    f"{backend_name} STOP could not be queued. The runner will not retry an uncertain STOP.",
                    10000,
                )
            return
        if getattr(getattr(self, "editor", None), "execution_mode", None) == "direct_psoc":
            if self.direct_psoc_panel.is_connected:
                self.direct_psoc_panel.stop_button.click()
            else:
                self.statusBar().showMessage(
                    "Direct PSoC STOP is unavailable while disconnected; no request was sent.", 10000
                )
            return

        mode = self._codesys_sequence_mode
        lifecycle_state = mode.lifecycle.state.name if mode is not None else "IDLE"
        codesys_execution_unresolved = mode is not None and (
            self._codesys_sequence_outcome_unknown is not None
            or self._codesys_sequence_request_may_have_reached_plc
            or lifecycle_state not in {"IDLE", "RELEASED"}
            or mode.status.phase in {
                CodesysSequencePhase.ACQUIRING,
                CodesysSequencePhase.UPLOADING,
                CodesysSequencePhase.STARTING,
                CodesysSequencePhase.RUNNING,
                CodesysSequencePhase.PAUSING,
                CodesysSequencePhase.PAUSED,
                CodesysSequencePhase.RESUMING,
                CodesysSequencePhase.STOPPING,
                CodesysSequencePhase.RELEASING,
                CodesysSequencePhase.COMPLETED,
                CodesysSequencePhase.FAULTED,
            }
        )
        if codesys_execution_unresolved:
            status = (
                self._latest_live_status
                if self._monitor_connected and not self._last_monitor_error
                else None
            )
            if not self._codesys_sequence_stop_available(mode):
                self.statusBar().showMessage(
                    "CODESYS STOP is unavailable without a fresh owned PLC run; no PLC or simulation request was sent.",
                    10000,
                )
                return
            if status is None:
                self.statusBar().showMessage(
                    "CODESYS STOP blocked: no current PLC snapshot is available; no request was sent.", 10000
                )
                return
            try:
                mode.stop(status)
            except (UploadRejected, RuntimeError, TypeError, ValueError) as exc:
                self.statusBar().showMessage(f"CODESYS STOP could not be queued: {exc}", 10000)
                self._refresh_codesys_sequence_status()
                return
            self._refresh_codesys_sequence_status()
            return

        if getattr(getattr(self, "editor", None), "execution_mode", None) == "codesys":
            self.statusBar().showMessage(
                "CODESYS STOP is unavailable because no owned PLC run is active; no request was sent.",
                10000,
            )
            return

        self.stop_simulation()

    def _direct_sequence_status_received(self, status):
        state = str(getattr(status, "state", "")).lower()
        current_block_id = getattr(status, "current_block_id", None)
        editor = getattr(self, "editor", None)
        if current_block_id:
            self._direct_last_active_node_id = current_block_id
        if state in {"running", "stopping", "unresolved"}:
            self._direct_sequence_state = state
            if editor is not None and hasattr(editor, "set_direct_active_node"):
                editor.set_direct_active_node(current_block_id)
        elif state == "completed":
            self._direct_sequence_state = state
            if editor is not None and hasattr(editor, "set_direct_active_node"):
                editor.set_direct_active_node(
                    getattr(self, "_direct_last_active_node_id", None), completed=True
                )
        else:
            self._direct_sequence_state = state or "idle"
            self._direct_last_active_node_id = None
            if editor is not None and hasattr(editor, "set_direct_active_node"):
                editor.set_direct_active_node(None)
        self.execution_status_panel.set_status({
            "mode": getattr(status, "mode", "Direct PSoC"),
            "state": state,
            "current_block_id": current_block_id,
            "completed_blocks": getattr(status, "completed_blocks", None),
            "total_blocks": getattr(status, "total_blocks", None),
            "message": getattr(status, "message", None),
            "stop_enabled": state == "running",
        })
        refresh_controls = getattr(self, "_refresh_program_controls", None)
        if callable(refresh_controls):
            refresh_controls()
        # Unknown STOP/disarm outcomes retain ownership of the physical
        # command surface and keep the sequence document locked.
        active = state in {"running", "stopping", "unresolved"}
        self._set_sequence_document_locked(active)
        if state in {"failed", "stopped", "unresolved"}:
            backend = "CODESYS OPC UA" if getattr(status, "mode", None) == "codesys" else "Direct PSoC"
            self._log_message(f"{backend} sequence · {status.state} · {status.message}")

    def _direct_sequence_relay_recovery_state_changed(
        self, pending: bool, ready: bool, message: str,
    ) -> None:
        self._direct_relay_recovery_pending = pending is True
        self._direct_relay_recovery_ready = ready is True
        self._direct_relay_recovery_message = str(message or "")
        self._refresh_direct_sequence_relay_recovery_ui()

    def _refresh_direct_sequence_relay_recovery_ui(self) -> None:
        row = getattr(self, "program_relay_recovery_row", None)
        button = getattr(self, "program_relay_recovery_button", None)
        label = getattr(self, "program_relay_recovery_status", None)
        if row is None or button is None or label is None:
            return
        pending = getattr(self, "_direct_relay_recovery_pending", False) is True
        ready = getattr(self, "_direct_relay_recovery_ready", False) is True
        direct = (
            getattr(getattr(self, "direct_psoc_panel", None), "backend_mode", None)
            == "direct_psoc"
        )
        on_sequence_page = getattr(self, "program_kind", "sequence") == "sequence"
        visible = pending and direct and on_sequence_page
        message = str(getattr(self, "_direct_relay_recovery_message", ""))
        button.setText(self._workspace_copy("sequence_relay_recovery_button"))
        button.setAccessibleName(button.text())
        button.setEnabled(visible and ready)
        button.setToolTip(message)
        label.setText(message if visible else "")
        row.setVisible(visible)

    def _request_controller_settings(self):
        if self._using_opcua_transport():
            self.controller_parameters_page.set_read_status(
                "settings.read_failed", detail="OPC UA monitor transport does not expose controller settings"
            )
            return
        if self._settings_read_pending or self._settings_transaction_active:
            return
        self._settings_read_pending = True
        self.controller_parameters_page.set_read_pending(True)
        self.controller_parameters_page.set_read_status("settings.read_waiting_connection")
        if not self._monitor_requested:
            self.connect_monitor()
        if not self._monitor_requested:
            self._settings_read_pending = False
            self.controller_parameters_page.set_read_pending(False)
            self.controller_parameters_page.set_read_status(
                "settings.read_failed", detail="Controller endpoint is unavailable"
            )
            return
        if self._monitor_connected:
            self._queue_settings_snapshot_read()

    def _queue_settings_snapshot_read(self):
        if self._using_opcua_transport():
            self._settings_read_pending = False
            self.controller_parameters_page.set_read_pending(False)
            self.controller_parameters_page.set_read_status(
                "settings.read_failed", detail="OPC UA monitor transport does not expose controller settings"
            )
            return
        if not self._settings_read_pending or not self._monitor_connected:
            return
        worker = self.monitor_worker
        if worker is None or not worker.isRunning() or not worker.read_settings_snapshot():
            self._settings_read_pending = False
            self.controller_parameters_page.set_read_pending(False)
            self.controller_parameters_page.set_read_status(
                "settings.read_failed", detail="The shared worker could not queue an FC04 settings read"
            )
            return
        self.controller_parameters_page.set_read_status("settings.read_queued")

    def _settings_snapshot_received(self, snapshot: SettingsSnapshot):
        readback_was_pending = self._settings_readback_pending
        self._settings_read_pending = False
        self._settings_readback_pending = False
        self.controller_parameters_page.set_read_pending(False)
        self.controller_parameters_page.set_read_status(
            "settings.readback_received"
            if readback_was_pending
            else (
                "settings.read_prototype_received"
                if snapshot.prototype_read_only
                else "settings.read_received"
            )
        )
        coordinator = self._settings_coordinator
        was_readback = bool(
            coordinator is not None
            and coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
        )
        accepted_readback = False
        if was_readback and coordinator is not None:
            accepted_readback = coordinator.settings_snapshot_received(snapshot)
        self._controller_settings_snapshot = snapshot
        self.controller_parameters_page.set_snapshot(
            snapshot,
            force_rebase=bool(was_readback and accepted_readback),
        )
        if self._settings_reconciliation_required:
            status = self._latest_live_status if self._monitor_connected and not self._last_monitor_error else None
            if self._status_is_prototype(status):
                status = None
            blocker = settings_apply_blocker(
                status,
                snapshot,
                self._latest_legacy_telemetry
                if self._legacy_telemetry_requested and not self._last_legacy_telemetry_error
                else None,
                time.monotonic(),
            )
            if blocker is None:
                self._settings_reconciliation_required = False
                self.controller_parameters_page.set_snapshot(snapshot, force_rebase=True)
                self.controller_parameters_page.set_transaction_status("settings.transaction.reconciled")
                self._log_message("Uncertain settings result reconciled against a fresh coherent PLC settings snapshot.")
        self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _settings_snapshot_error(self, message: str):
        self._settings_read_pending = False
        readback_was_pending = self._settings_readback_pending
        self._settings_readback_pending = False
        self._controller_settings_snapshot = None
        self.controller_parameters_page.invalidate_snapshot()
        self.controller_parameters_page.set_read_pending(False)
        not_published = (
            not readback_was_pending
            and message in {
                "Prototype parameter data is not published by the PLC",
                "Could not read coherent retained settings: "
                "Prototype parameter data is not published by the PLC",
            }
        )
        self.controller_parameters_page.set_read_status(
            "settings.readback_failed"
            if readback_was_pending
            else ("settings.read_not_published" if not_published else "settings.read_failed"),
            detail=None if not_published else message,
        )
        coordinator = self._settings_coordinator
        if coordinator is not None and coordinator.state == SettingsCommitState.WAITING_FOR_READBACK:
            coordinator.settings_snapshot_failed(message)
            self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()
        self._log_message(f"Retained-settings FC04 read failed: {message}")

    def _legacy_idle_for_settings(self, now_monotonic_s: float | None = None) -> bool:
        snapshot = self._latest_legacy_telemetry
        if snapshot is None or not self._legacy_telemetry_requested or self._last_legacy_telemetry_error:
            return False
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        age_ms = (now - snapshot.received_monotonic_s) * 1000.0
        return bool(
            math.isfinite(age_ms)
            and 0 <= age_ms <= 500
            and snapshot.state in (0, 3)
            and snapshot.fault_word == 0
            and snapshot.home_phase == 0
            and snapshot.sequence == snapshot.accepted_sequence
        )

    def _refresh_settings_apply_gate(self):
        if not hasattr(self, "controller_parameters_page"):
            return
        now = time.monotonic()
        reason = self._current_settings_apply_blocker(now)
        self.controller_parameters_page.set_apply_gate(reason)
        if self._using_opcua_transport():
            self.controller_parameters_page.gate_reason_label.setText(
                "OPC UA is read-only; controller settings writes are unavailable."
            )
        self.controller_parameters_page.refresh_snapshot_age(now)

    def _refresh_settings_backend_lock(self):
        workspace = getattr(self, "industrial_workspace", None)
        if workspace is not None:
            workspace.refresh_controller_controls()

    def _current_settings_apply_blocker(self, now_monotonic_s: float | None = None) -> str | None:
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        if self._using_opcua_transport():
            return "settings.gate.control_missing"
        if self.editor.execution_mode != "codesys":
            return "settings.gate.backend_not_selected"
        if self._sequence_document_locked:
            return "settings.gate.session_active"
        status = self._latest_live_status if self._monitor_connected and not self._last_monitor_error else None
        if self._status_is_prototype(status):
            status = None
        if self._settings_reconciliation_required:
            return "settings.gate.reconciliation_required"
        return settings_apply_blocker(
            status,
            self._controller_settings_snapshot,
            self._latest_legacy_telemetry
            if self._legacy_telemetry_requested and not self._last_legacy_telemetry_error
            else None,
            now,
            settings_transaction_active=self._settings_transaction_active,
        )

    def _begin_settings_apply(self, candidate: SettingsCandidate):
        now = time.monotonic()
        status = self._latest_live_status if self._monitor_connected and not self._last_monitor_error else None
        if self._status_is_prototype(status):
            status = None
        snapshot = self._controller_settings_snapshot
        reason = self._current_settings_apply_blocker(now)
        if reason is not None or status is None or snapshot is None:
            self._refresh_settings_apply_gate()
            self.statusBar().showMessage(
                "OPC UA is read-only; controller settings writes are unavailable."
                if self._using_opcua_transport() else
                translate(reason or "settings.gate.control_missing", self.language),
                7000,
            )
            return
        if self._settings_transaction_active:
            return

        worker = self.monitor_worker
        if worker is None or not worker.isRunning():
            self.controller_parameters_page.set_apply_gate("settings.gate.control_missing")
            return
        self._settings_authorized_requests.clear()
        self._settings_transaction_active = True
        self._refresh_settings_backend_lock()
        self._settings_expected_boot_id = status.control.boot_id
        self._settings_transaction_candidate = candidate
        self._settings_coordinator = SettingsCommitCoordinator(self._queue_settings_request)
        self.controller_parameters_page.set_transaction_status(
            "settings.transaction.waiting_for_hello_publish"
        )
        self._refresh_settings_apply_gate()
        session_id = uuid.uuid4().int & 0xFFFF_FFFF
        transaction_id = uuid.uuid4().int & 0xFFFF_FFFF
        while session_id == 0:
            session_id = uuid.uuid4().int & 0xFFFF_FFFF
        while transaction_id == 0 or transaction_id == session_id:
            transaction_id = uuid.uuid4().int & 0xFFFF_FFFF
        try:
            self._settings_coordinator.start(
                status,
                snapshot,
                candidate,
                session_id=session_id,
                transaction_id=transaction_id,
                legacy_idle=self._legacy_idle_for_settings(now),
            )
        except (RuntimeError, ValueError) as exc:
            self._settings_transaction_active = False
            self._refresh_settings_backend_lock()
            self._settings_authorized_requests.clear()
            self.controller_parameters_page.set_transaction_status(
                "settings.transaction.failed", detail=str(exc)
            )
            self._log_message(f"Retained-settings transaction rejected before start: {exc}")
        self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _queue_settings_request(self, request: ControlRequest) -> bool:
        if self._using_opcua_transport():
            return False
        worker = self.monitor_worker
        if (
            worker is None
            or not worker.isRunning()
            or not self._settings_transaction_active
        ):
            return False
        self._settings_authorized_requests.add(request)
        accepted = worker.queue_settings_request(request)
        if not accepted:
            self._settings_authorized_requests.discard(request)
        return accepted

    def _settings_write_gate(self, request: ControlRequest, status) -> bool:
        """Independent settings-only publication gate for the shared worker."""
        if (
            self._using_opcua_transport()
            or self.editor.execution_mode != "codesys"
            or not self._settings_transaction_active
            or request not in self._settings_authorized_requests
            or status is None
            or self._status_is_prototype(status)
            or request.operation not in {
                Operation.HELLO,
                Operation.HEARTBEAT,
                Operation.RELEASE_SESSION,
                Operation.PREPARE_SETTINGS,
                Operation.COMMIT_SETTINGS,
                Operation.CANCEL_SETTINGS,
            }
        ):
            return False
        settings_snapshot = self._controller_settings_snapshot
        if not isinstance(settings_snapshot, SettingsSnapshot):
            return False
        now = time.monotonic()
        control, runtime = status.control, status.runtime
        try:
            transport_age = (now - status.received_monotonic_s) * 1000.0
            generation_age = status.snapshot_age_ms(now)
            settings_received = settings_snapshot.received_monotonic_s
            settings_age = (
                (now - settings_received) * 1000.0
                if settings_received is not None else math.inf
            )
            coherent = (
                math.isfinite(transport_age)
                and 0 <= transport_age <= 1500
                and math.isfinite(generation_age)
                and 0 <= generation_age <= 1500
                and math.isfinite(settings_age)
                and 0 <= settings_age <= 1500
                and is_valid_nonzero_even_generation(control.snapshot_generation)
                and is_valid_nonzero_even_generation(runtime.generation)
                and is_valid_nonzero_even_generation(settings_snapshot.generation)
                and settings_snapshot.is_control_runtime_coherent
                and (
                    request.operation not in (
                        Operation.HELLO,
                        Operation.PREPARE_SETTINGS,
                        Operation.COMMIT_SETTINGS,
                    )
                    or settings_snapshot.matches_live_identity(
                        control,
                        runtime,
                        expected_session_ids=(
                            (request.session_id,)
                            if request.operation in (
                                Operation.PREPARE_SETTINGS,
                                Operation.COMMIT_SETTINGS,
                            )
                            else None
                        ),
                    )
                )
                and control.boot_id != 0
                and control.boot_id == runtime.boot_id == settings_snapshot.boot_id == self._settings_expected_boot_id
                and control.session_id == runtime.session_id
                and control.active_revision == runtime.program_revision
                and control.active_crc32 == runtime.image_crc32
                and control.calibration_fingerprint == runtime.calibration_fingerprint
                and control.tool_fingerprint == runtime.tool_fingerprint
                and control.calibration_fingerprint == crc32_words(
                    settings_snapshot.parameters.calibration_words
                )
                and bool(control.capabilities & CAP_RETAINED_SETTINGS)
                and runtime.program_state in {int(value) for value in (
                    PlcProgramState.EMPTY, PlcProgramState.READY,
                    PlcProgramState.DONE, PlcProgramState.ABORTED,
                )}
                and runtime.action_phase in {int(value) for value in (
                    PlcActionPhase.IDLE, PlcActionPhase.SUCCESS, PlcActionPhase.FAILURE,
                )}
                and control.command_owner == runtime.command_owner == 0
                and runtime.error == 0
                and runtime.controller_fault_word == 0
                and self._legacy_idle_for_settings(now)
            )
        except (AttributeError, TypeError, ValueError, OverflowError):
            return False
        if not coherent:
            return False
        if control.result == 3 and request.operation != Operation.HEARTBEAT:
            return False
        if request.operation == Operation.HELLO:
            return bool(
                control.session_id == 0
                and runtime.session_id == 0
                and control.lease_remaining_ms == 0
            )
        if (
            control.session_id != request.session_id
            or runtime.session_id != request.session_id
            or control.lease_remaining_ms <= 0
            or request.boot_id != self._settings_expected_boot_id
        ):
            return False
        return (
            request.operation not in (Operation.COMMIT_SETTINGS, Operation.CANCEL_SETTINGS)
            or control.staging_upload_id == request.upload_id
        )

    def _settings_request_started(self, request: ControlRequest):
        coordinator = self._settings_coordinator
        if coordinator is not None:
            coordinator.request_started(request)
        self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _settings_request_published(self, request: ControlRequest):
        self._settings_authorized_requests.discard(request)
        coordinator = self._settings_coordinator
        if coordinator is not None:
            coordinator.request_published(request)
        self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _settings_request_rejected(self, request: ControlRequest, reason: str):
        self._settings_authorized_requests.discard(request)
        coordinator = self._settings_coordinator
        if coordinator is not None:
            coordinator.request_rejected(request, reason)
        self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _settings_request_uncertain(self, request: ControlRequest, reason: str):
        self._settings_authorized_requests.discard(request)
        coordinator = self._settings_coordinator
        if coordinator is not None:
            coordinator.request_uncertain(request, reason)
        self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _advance_settings_coordinator(self, status: LiveStatus):
        coordinator = self._settings_coordinator
        if coordinator is None or not self._settings_transaction_active:
            return
        if self._status_is_prototype(status):
            return
        now = time.monotonic()
        coordinator.status_received(
            status,
            legacy_idle=self._legacy_idle_for_settings(now),
            now_monotonic_s=now,
        )
        coordinator.tick(now_monotonic_s=now)
        self._refresh_settings_coordinator_status()
        if coordinator.state == SettingsCommitState.WAITING_FOR_READBACK:
            self._queue_settings_readback()

    def _queue_settings_readback(self):
        if self._settings_readback_pending or not self._settings_transaction_active:
            return
        self._settings_readback_pending = True
        self._settings_read_pending = True
        self.controller_parameters_page.set_read_pending(True)
        self.controller_parameters_page.set_read_status("settings.readback_queued")
        worker = self.monitor_worker
        if worker is None or not worker.isRunning() or not worker.read_settings_snapshot():
            self._settings_snapshot_error("The shared worker could not queue the post-COMMIT FC04 readback")

    def _refresh_settings_coordinator_status(self):
        coordinator = self._settings_coordinator
        if coordinator is None:
            return
        was_active = self._settings_transaction_active
        state = coordinator.state
        if state == SettingsCommitState.COMPLETE:
            self.controller_parameters_page.set_transaction_status("settings.transaction.complete")
            self._settings_transaction_active = False
            self._settings_authorized_requests.clear()
        elif state == SettingsCommitState.UNCERTAIN:
            self.controller_parameters_page.set_transaction_status(
                "settings.transaction.uncertain", detail=coordinator.error or ""
            )
            self._settings_transaction_active = False
            self._settings_reconciliation_required = True
            self._settings_authorized_requests.clear()
        elif state == SettingsCommitState.FAILED:
            self.controller_parameters_page.set_transaction_status(
                "settings.transaction.failed", detail=coordinator.error or ""
            )
            self._settings_transaction_active = False
            self._settings_authorized_requests.clear()
        else:
            key = f"settings.transaction.{state.value}"
            if key != self._settings_last_state_text:
                self.controller_parameters_page.set_transaction_status(key)
                self._settings_last_state_text = key
        if self._settings_transaction_active != was_active:
            self._refresh_settings_backend_lock()
        self._refresh_settings_apply_gate()

    def _abort_settings_transaction(self, reason: str):
        coordinator = self._settings_coordinator
        if coordinator is None or not self._settings_transaction_active:
            return
        coordinator.abort(reason)
        self._refresh_settings_coordinator_status()

    def _legacy_telemetry_received(self, snapshot):
        self._latest_legacy_telemetry = snapshot
        self._last_legacy_telemetry_received_monotonic = snapshot.received_monotonic_s
        self._last_legacy_telemetry_error = None
        self.legacy_telemetry_view.set_snapshot(snapshot)
        self._set_opcua_telemetry_caption()
        self._refresh_settings_apply_gate()

    def _legacy_telemetry_connection_state(self, state: str):
        if state == "disconnected":
            self._legacy_telemetry_requested = False
            self.legacy_telemetry_worker = None
            self._latest_legacy_telemetry = None
        self._refresh_endpoint_controls()
        self._refresh_settings_apply_gate()
        if state == "disconnected" and self._last_legacy_telemetry_error:
            self.legacy_telemetry_view.set_error(self._last_legacy_telemetry_error)
        else:
            self.legacy_telemetry_view.set_connection_state(state)
        self._set_opcua_telemetry_caption()
        self._log_message(f"OPC UA telemetry · {state}.")
        self._refresh_program_controls()

    def _legacy_telemetry_error(self, message: str):
        self._last_legacy_telemetry_error = message
        self._latest_legacy_telemetry = None
        self.legacy_telemetry_view.set_error(message)
        self._set_opcua_telemetry_caption()
        self._log_message(f"OPC UA read-only telemetry error: {message}")
        self.statusBar().showMessage(f"OPC UA telemetry error: {message}", 8000)
        self._refresh_endpoint_controls()
        self._refresh_settings_apply_gate()

    def _legacy_telemetry_worker_finished(self):
        worker = self.legacy_telemetry_worker
        if worker is not None and not worker.isRunning():
            self.legacy_telemetry_worker = None
            self._legacy_telemetry_requested = False
            self._latest_legacy_telemetry = None
        if self._last_legacy_telemetry_error:
            self.legacy_telemetry_view.set_error(self._last_legacy_telemetry_error)
        else:
            self.legacy_telemetry_view.set_connection_state("disconnected")
        self._set_opcua_telemetry_caption()
        self._refresh_endpoint_controls()
        self._refresh_settings_apply_gate()

    def _set_opcua_telemetry_caption(self):
        text = self.legacy_telemetry_view.status_label.text()
        if not text.startswith("OPC UA TELEMETRY"):
            self.legacy_telemetry_view.status_label.setText(f"OPC UA TELEMETRY · {text}")

    def _live_connection_state(self, state: str):
        self._monitor_connected = state.startswith("connected")
        if state == "disconnected":
            with self._codesys_authorized_requests_lock:
                self._codesys_sequence_gate_open = False
                self._codesys_authorized_requests.clear()
            if self._codesys_sequence_is_unreleased():
                self._codesys_sequence_outcome_unknown = (
                    "CODESYS monitor disconnected while this sequence may own the PLC. "
                    "Outcome is unknown; Studio closed the write gate and will not replay requests. "
                    "Reconnect and inspect PLC ownership, or let the PLC watchdog return it to SAFE."
                )
            self._monitor_requested = False
            self._latest_live_status = None
            self._controller_settings_snapshot = None
            self.controller_parameters_page.invalidate_snapshot()
            had_settings_read = self._settings_read_pending or self._settings_readback_pending
            self._settings_read_pending = False
            self._settings_readback_pending = False
            if had_settings_read:
                self.controller_parameters_page.set_read_pending(False)
                self.controller_parameters_page.set_read_status("settings.read_cancelled")
            self._live_source_map_detail = ""
            self.editor.set_live_active_node(None)
        self.connect_monitor_button.setEnabled(not self._monitor_requested)
        self.disconnect_monitor_button.setEnabled(self._monitor_requested)
        self._refresh_endpoint_controls()
        if state == "disconnected" and self._last_monitor_error:
            self.live_status_label.setText(f"PLC MONITOR · ERROR · {self._last_monitor_error}")
        elif state == "disconnected" and self._last_live_received_monotonic is not None:
            self.live_status_label.setText("PLC MONITOR · DISCONNECTED · last data retained")
        else:
            self.live_status_label.setText(f"PLC MONITOR · {state.upper()}")
        if state == "disconnected":
            self.live_status_details.setText(
                f"{self._live_details_base} · live source mapping cleared on disconnect"
            )
        self._refresh_teach_capture_controls()
        self._refresh_teach_workspace_live_status()
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        if state == "disconnected" and self._settings_transaction_active:
            self._abort_settings_transaction("PLC monitor disconnected during the settings transaction")
        if state == "disconnected" and self._codesys_sequence_mode is not None:
            self._live_source_block_id = None
            self._refresh_codesys_sequence_status()
        if state.startswith("connected") and self._settings_read_pending:
            self._queue_settings_snapshot_read()
        self._refresh_settings_apply_gate()
        if state.startswith("connected"):
            self._log_message(
                "Read-only PLC status transport connected; controller identity is classified from each snapshot."
            )
        else:
            self._log_message(f"PLC monitor · {state}.")
        self._refresh_program_controls()

    def load_profile_for_preview(self):
        """Load one local profile for advisory-only, read-only preview checks."""
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "Load installation profile",
            str(projects_directory()),
            "SCARA installation profiles (*.installation.json);;JSON files (*.json)",
        )
        if not selected:
            return
        path = Path(selected)
        try:
            profile = load_installation_profile(path)
        except (OSError, ValueError) as exc:
            self._installation_profile = None
            self._installation_profile_path = path
            self._installation_profile_load_error = str(exc)
            self._refresh_profile_preview()
            self._log_message(f"Installation profile unavailable: {exc}")
            self.statusBar().showMessage(f"Installation profile unavailable: {exc}", 8000)
            return

        self._installation_profile = profile
        self._installation_profile_path = path
        self._installation_profile_load_error = None
        self._refresh_profile_preview()
        self._log_message(
            f"Loaded local installation profile {path} · calibration fingerprint "
            f"{profile['calibration']['fingerprint']} · no PLC or machine command was sent."
        )

    @staticmethod
    def _status_is_prototype(status) -> bool:
        """Whether a snapshot is diagnostic-only and lacks commissioned identity."""
        return bool(status is not None and getattr(status, "prototype_read_only", False))

    def _profile_binding_block_reason(self, report=None) -> str | None:
        """Return a fail-closed reason unless every local binding gate is current."""
        if self._installation_profile_load_error is not None:
            return "profile_invalid"
        profile = self._installation_profile
        if profile is None:
            return "profile_missing"
        if not self._monitor_connected or self._last_monitor_error:
            return "plc_disconnected"
        status = self._latest_live_status
        if status is None:
            return "status_missing"
        if self._status_is_prototype(status):
            return "capability_missing"
        if report is None:
            report = evaluate_profile_preview(
                profile, status, self.document, time.monotonic()
            )
        if report.status != "ready":
            return str(report.status)

        try:
            captured_boot_id = int(profile["observed_boot_id"], 16)
            control = status.control
            runtime = status.runtime
            if (
                type(control.boot_id) is not int
                or type(runtime.boot_id) is not int
                or control.boot_id != captured_boot_id
                or runtime.boot_id != captured_boot_id
            ):
                return "boot_mismatch"

            capabilities = control.capabilities
            if (
                type(capabilities) is not int
                or not 0 <= capabilities <= 0xFFFF
                or not (capabilities & CAP_VERIFIED_BINDING)
            ):
                return "capability_missing"

            control_tool = control.tool_fingerprint
            runtime_tool = runtime.tool_fingerprint
            if (
                type(control_tool) is not int
                or type(runtime_tool) is not int
                or not (1 <= control_tool <= 0xFFFF_FFFF)
                or control_tool != runtime_tool
            ):
                return "tool_fingerprint_unavailable"

            binding = self.document.get("machine_binding")
            if isinstance(binding, dict) and (
                binding.get("machine_id") == profile["machine_id"]
                and binding.get("calibration_fingerprint") == profile["calibration"]["fingerprint"]
                and binding.get("tool_fingerprint") == f"{control_tool:08X}"
            ):
                return "already_bound"
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            return "profile_invalid"
        return None

    def _refresh_profile_binding_controls(self, report=None):
        if not hasattr(self, "bind_profile_button"):
            return
        reason = self._profile_binding_block_reason(report)
        if self._sequence_document_locked:
            reason = "sequence_active"
        ready = reason is None
        self.bind_profile_button.setEnabled(ready)
        if ready:
            status = self._profile_preview_copy("binding_available")
        else:
            reason_key = f"binding_reason_{reason}"
            try:
                reason_text = self._profile_preview_copy(reason_key)
            except KeyError:
                reason_text = self._profile_preview_copy("binding_reason_profile_invalid")
            status = self._profile_preview_copy("binding_unavailable").format(reason=reason_text)
        self.profile_binding_status.setText(status)
        self.bind_profile_button.setAccessibleName(self.bind_profile_button.text())
        self.bind_profile_button.setAccessibleDescription(status)

    def bind_profile_to_document(self):
        """Bind the validated profile into the open local recipe after confirmation."""
        if self._sequence_document_locked:
            self._refresh_profile_binding_controls()
            self.statusBar().showMessage(self.profile_binding_status.text(), 7000)
            return
        reason = self._profile_binding_block_reason()
        if reason is not None:
            self._refresh_profile_preview()
            self.statusBar().showMessage(self.profile_binding_status.text(), 7000)
            return

        profile = self._installation_profile
        status = self._latest_live_status
        assert profile is not None and status is not None
        calibration = profile["calibration"]["fingerprint"]
        tool_fingerprint = f"{status.control.tool_fingerprint:08X}"
        answer = QMessageBox.question(
            self,
            self._profile_preview_copy("binding_confirm_title"),
            self._profile_preview_copy("binding_confirm").format(
                machine_id=profile["machine_id"],
                calibration=calibration,
                tool=tool_fingerprint,
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        # The modal confirmation may have allowed live telemetry to age. Recheck
        # sequence ownership and all independent gates immediately before
        # changing the local document.
        if self._sequence_document_locked:
            self._refresh_profile_binding_controls()
            self.statusBar().showMessage(self.profile_binding_status.text(), 7000)
            return
        reason = self._profile_binding_block_reason()
        if reason is not None:
            self._refresh_profile_preview()
            self.statusBar().showMessage(self.profile_binding_status.text(), 7000)
            return

        profile = self._installation_profile
        status = self._latest_live_status
        assert profile is not None and status is not None
        binding = {
            "machine_id": profile["machine_id"],
            "calibration_fingerprint": profile["calibration"]["fingerprint"],
            "tool_fingerprint": f"{status.control.tool_fingerprint:08X}",
            "verified_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        # Route this metadata edit through the editor's snapshot undo command so
        # the open draft becomes dirty and remains undoable. No file is saved.
        self.editor.document["machine_binding"] = binding
        self.editor._changed()
        self.statusBar().showMessage(self._profile_preview_copy("binding_saved"), 7000)

    def _refresh_profile_preview(self):
        if not hasattr(self, "profile_preview_status"):
            return
        if self._installation_profile_load_error is not None:
            self._profile_preview_report = None
            self.profile_preview_status.setText(
                f"{self._profile_preview_copy('prefix')} · {self._profile_preview_copy('invalid')} · "
                f"{self._profile_preview_copy('motion_no')}"
            )
            self.profile_preview_path.setText(
                self._profile_preview_copy("invalid_path").format(
                    path=self._installation_profile_path,
                    reason=self._installation_profile_load_error,
                )
            )
            self.profile_preview_issues.setText(self._profile_preview_copy("invalid_issue"))
            self._refresh_profile_binding_controls()
            return

        status = (
            self._latest_live_status
            if self._monitor_connected and not self._last_monitor_error
            else None
        )
        if self._status_is_prototype(status):
            status = None
        report = evaluate_profile_preview(
            self._installation_profile,
            status,
            self.document,
            time.monotonic(),
        )
        self._profile_preview_report = report
        self._refresh_profile_binding_controls(report)
        if self._installation_profile is None:
            state_code = "profile_missing"
        elif not self._monitor_connected or self._last_monitor_error:
            state_code = "plc_disconnected"
        else:
            state_code = str(report.status or "unavailable").lower().replace(" ", "_")
        state_key = f"state_{state_code}"
        try:
            state = self._profile_preview_copy(state_key)
        except KeyError:
            state = state_code.replace("_", " ").upper()
        fingerprint = (
            self._profile_preview_copy("fingerprint").format(fingerprint=report.fingerprint)
            if report.fingerprint else ""
        )
        availability = "" if report.status == "ready" else f"{self._profile_preview_copy('unavailable')} · "
        self.profile_preview_status.setText(
            f"{self._profile_preview_copy('prefix')} · {availability}{state}{fingerprint} · "
            f"{self._profile_preview_copy('motion_no')}"
        )
        if self._installation_profile_path is None:
            self.profile_preview_path.setText(self._profile_preview_copy("no_path"))
        else:
            machine_id = self._installation_profile.get("machine_id", "unknown")
            self.profile_preview_path.setText(self._profile_preview_copy("loaded").format(
                path=self._installation_profile_path, machine_id=machine_id
            ))

        issues = tuple(report.issues)
        if issues:
            issue_lines = [
                f"{issue.node_id or 'program'} · {issue.target_kind}: {issue.detail}"
                for issue in issues[:5]
            ]
            if len(issues) > 5:
                issue_lines.append(
                    self._profile_preview_copy("more_issues").format(count=len(issues) - 5)
                )
            summary = self._profile_preview_copy("range_issues") + "; ".join(issue_lines)
        elif report.status == "profile_missing":
            summary = self._profile_preview_copy("missing_reason")
        elif state_code == "plc_disconnected":
            summary = self._profile_preview_copy("disconnected_reason")
        elif report.status != "ready":
            summary = self._profile_preview_copy("unavailable_reason").format(reason=state)
        elif report.checks:
            summary = self._profile_preview_copy("no_issue_count").format(count=len(report.checks))
        else:
            summary = self._profile_preview_copy("no_checks")
        self.profile_preview_issues.setText(summary)

    def export_installation_profile(self):
        """Capture the current retained PLC calibration through FC04 only."""
        if self._using_opcua_transport():
            self.statusBar().showMessage(
                "OPC UA monitor frames do not include the installation profile; export is unavailable.",
                7000,
            )
            return
        if not self._profile_capture_available() or self.monitor_worker is None:
            self.statusBar().showMessage(
                "A fresh, coherent read-only PLC snapshot is required before exporting calibration.", 6000
            )
            return
        machine_id, accepted = QInputDialog.getText(
            self,
            translate("profile.title", self.language),
            translate("profile.machine_id_prompt", self.language),
        )
        if not accepted:
            return
        machine_id = machine_id.strip()
        if not machine_id:
            self.statusBar().showMessage("Machine label cannot be empty.", 6000)
            return
        selected, _ = QFileDialog.getSaveFileName(
            self,
            translate("profile.title", self.language),
            str(projects_directory() / "installation-profile.json"),
            "SCARA installation profiles (*.installation.json);;JSON files (*.json)",
        )
        if not selected:
            return
        destination = Path(selected)
        if destination.suffix.lower() != ".json":
            destination = destination.with_name(destination.name + ".installation.json")
        worker = self.monitor_worker
        if worker is None or not worker.isRunning() or not worker.capture_installation_profile(
            machine_id, str(destination)
        ):
            self.statusBar().showMessage(
                "Profile capture was not queued; confirm the read-only PLC monitor is connected.", 7000
            )
            return
        self._profile_export_pending = True
        self._refresh_endpoint_controls()
        self._log_message(
            f"Read-only installation profile capture requested for {machine_id}; no PLC values will be written."
        )
        self.statusBar().showMessage("Reading a coherent retained calibration snapshot…", 5000)

    def _installation_profile_received(self, destination: str, profile: dict):
        try:
            saved = save_installation_profile(destination, profile)
        except (OSError, ValueError) as exc:
            self._installation_profile_error(f"Could not save installation profile: {exc}")
            return
        self._profile_export_pending = False
        self._refresh_endpoint_controls()
        calibration = saved["calibration"]
        self._log_message(
            f"Saved read-only calibration profile to {destination} · "
            f"fingerprint {calibration['fingerprint']} · boot {saved['observed_boot_id']} · "
            f"tool map remains uncommissioned."
        )
        self.statusBar().showMessage(f"Saved calibration profile: {destination}", 8000)
        QMessageBox.information(
            self,
            translate("profile.title", self.language),
            "The PLC calibration snapshot was saved. It is a point-in-time read-only export; "
            "the physical tool map is still uncommissioned and the file does not authorize motion.",
        )

    def _installation_profile_error(self, message: str):
        self._profile_export_pending = False
        self._refresh_endpoint_controls()
        self._log_message(f"Installation profile export failed: {message}")
        self.statusBar().showMessage(message, 10000)
        QMessageBox.warning(
            self,
            translate("profile.title", self.language),
            f"{message}\n\nNo calibration values were changed on the PLC.",
        )

    def _live_status_received(self, live_status):
        previous_status = self._latest_live_status
        is_prototype = self._status_is_prototype(live_status)
        was_prototype = self._status_is_prototype(previous_status)
        self._latest_live_status = live_status
        self._last_live_received_monotonic = live_status.received_monotonic_s
        self._last_monitor_error = None
        self._live_source_block_id = None
        control = live_status.control
        runtime = live_status.runtime
        program_state = _enum_label(PlcProgramState, runtime.program_state)
        action_phase = _enum_label(PlcActionPhase, runtime.action_phase)
        if is_prototype:
            self.live_status_label.setText(translate("monitor.prototype_connected", self.language))
        else:
            self.live_status_label.setText(
                f"PLC READ-ONLY · {program_state} · {action_phase} · "
                f"run={runtime.run_id} · PC={runtime.active_pc} · capabilities=0x{control.capabilities:04X}"
            )
        feedback_age = "unknown" if runtime.feedback_age_ms == 0xFFFF_FFFF else f"{runtime.feedback_age_ms} ms"
        if runtime.pose_valid and runtime.motion_feedback_fresh:
            x_um, y_um, z_um = runtime.pose_um
            pose_detail = (
                f"Live pose {x_um / 1000:.3f}, {y_um / 1000:.3f}, "
                f"{z_um / 1000:.3f} mm"
            )
        elif runtime.pose_valid:
            pose_detail = translate("monitor.pose_stale", self.language)
        else:
            pose_detail = translate("monitor.pose_unavailable", self.language)
        if is_prototype:
            snapshot_age_ms = max(0, int(live_status.snapshot_age_ms(time.monotonic())))
            di_age = "unknown" if runtime.di_age_ms == 0xFFFF else f"{runtime.di_age_ms} ms"
            di_state = translate(f"monitor.di_state.{runtime.di_state.lower()}", self.language)
            self._live_details_base = translate("monitor.prototype_details", self.language).format(
                pose=pose_detail,
                uptime_ms=runtime.uptime_ms,
                generation=runtime.generation,
                digital_inputs=runtime.digital_inputs,
                di_quality=runtime.di_quality,
                di_state=di_state,
                di_age=di_age,
                snapshot_age_ms=snapshot_age_ms,
            )
            self._live_runtime_event_projector = LiveRuntimeEventProjector()
            self._live_source_map_detail = ""
            self.editor.set_live_active_node(None)
            if not was_prototype:
                self._log_message(
                    "Prototype PLC status connected: read-only diagnostics are available; "
                    "boot identity is unavailable and correlated controls remain disabled."
                )
        else:
            self._live_details_base = (
                f"{pose_detail} · "
                f"source node {runtime.source_ordinal} · action {runtime.action_id} · "
                f"owner {runtime.command_owner} · fault {runtime.error} · feedback age {feedback_age} · "
                f"DI 0x{runtime.digital_inputs:04X} {runtime.di_state} "
                f"({runtime.di_age_ms if runtime.di_age_ms != 0xFFFF else 'unknown'} ms) · "
                f"snapshot generation {runtime.generation}"
            )
            compiled = self._compiled_draft_for_live()
            for event in self._live_runtime_event_projector.observe(
                live_status,
                compiled,
                now_monotonic_s=time.monotonic(),
            ):
                self._log_message(event.message)
            highlight = resolve_live_source(
                live_status,
                compiled,
                now_monotonic_s=time.monotonic(),
            )
            if highlight:
                self._live_source_block_id = highlight.source_node_id
                self.editor.set_live_active_node(
                    highlight.source_node_id,
                    highlight.occurrence_ordinal,
                    highlight.run_id,
                    completed=highlight.completed,
                )
                if highlight.completed:
                    self._live_source_map_detail = (
                        f" · last completed local block {highlight.source_node_id} "
                        f"(run {highlight.run_id}, PC {highlight.instruction_index})"
                    )
                else:
                    self._live_source_map_detail = (
                        f" · active local source {highlight.source_node_id} "
                        f"(run {highlight.run_id}, PC {highlight.instruction_index})"
                    )
            else:
                self._live_source_map_detail = ""
                self.editor.set_live_active_node(None)
                if runtime.run_id:
                    self._live_source_map_detail = " · no fresh exact local source-image match; PLC step not highlighted"
        self._refresh_live_freshness()
        self._refresh_teach_capture_controls()
        self._advance_settings_coordinator(live_status)
        if self._codesys_sequence_mode is not None:
            try:
                self._codesys_sequence_mode.status_received(live_status)
                self._refresh_codesys_sequence_status()
            except (RuntimeError, TypeError, ValueError) as exc:
                with self._codesys_authorized_requests_lock:
                    self._codesys_sequence_gate_open = False
                    self._codesys_authorized_requests.clear()
                self._log_message(
                    f"CODESYS sequence status processing failed; writes disabled and no retry: {exc}"
                )
                self.execution_status_panel.set_status({
                    "mode": "CODESYS",
                    "state": "fault",
                    "current_block_id": self._live_source_block_id,
                    "message": f"Status processing failed; writes are disabled. {exc}",
                })
                self._set_sequence_document_locked(True)
        self._refresh_settings_apply_gate()

    def _live_monitor_error(self, message: str):
        with self._codesys_authorized_requests_lock:
            self._codesys_sequence_gate_open = False
            self._codesys_authorized_requests.clear()
        self._last_monitor_error = message
        self._latest_live_status = None
        if self._codesys_sequence_is_unreleased():
            self._codesys_sequence_outcome_unknown = (
                f"CODESYS status was lost during sequence execution ({message}). "
                "Outcome is unknown; writes are closed and requests will not be replayed."
            )
        self._controller_settings_snapshot = None
        self.controller_parameters_page.invalidate_snapshot()
        self._live_source_map_detail = ""
        self._live_source_block_id = None
        self.editor.set_live_active_node(None)
        self._refresh_teach_capture_controls()
        self.live_status_label.setText(f"PLC MONITOR · ERROR · {message}")
        self._live_details_base = "Live values stopped updating; the last snapshot must not be treated as current."
        self.live_status_details.setText(self._live_details_base)
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        self._refresh_endpoint_controls()
        self._refresh_teach_workspace_live_status()
        if self._settings_read_pending:
            self._settings_read_pending = False
            self.controller_parameters_page.set_read_pending(False)
            self.controller_parameters_page.set_read_status("settings.read_failed", detail=message)
        self._abort_settings_transaction("PLC status read failed during the settings transaction")
        if self._codesys_sequence_mode is not None:
            self._refresh_codesys_sequence_status()
        self._refresh_settings_apply_gate()
        self._log_message(f"PLC read-only monitor error: {message}")
        self.statusBar().showMessage(f"PLC monitor error: {message}", 8000)

    def _monitor_worker_finished(self):
        with self._codesys_authorized_requests_lock:
            self._codesys_sequence_gate_open = False
            self._codesys_authorized_requests.clear()
        if self._codesys_sequence_is_unreleased():
            self._codesys_sequence_outcome_unknown = (
                "CODESYS monitor worker stopped while the sequence session may still be owned. "
                "Outcome is unknown; writes are closed and requests will not be replayed."
            )
        self.connect_monitor_button.setEnabled(True)
        self.disconnect_monitor_button.setEnabled(False)
        worker = self.monitor_worker
        if worker is not None and not worker.isRunning():
            self.monitor_worker = None
            self.legacy_telemetry_worker = None
            self._monitor_requested = False
            self._legacy_telemetry_requested = False
            self._latest_legacy_telemetry = None
            self._latest_live_status = None
            self._controller_settings_snapshot = None
            self._live_source_block_id = None
            self.controller_parameters_page.invalidate_snapshot()
            self._abort_settings_transaction("shared PLC worker stopped during the settings transaction")
        if self._codesys_sequence_mode is not None:
            self._refresh_codesys_sequence_status()
        self._refresh_endpoint_controls()
        self._refresh_settings_apply_gate()
        self._refresh_program_controls()

    def _refresh_endpoint_controls(self):
        worker_running = any(
            worker is not None and worker.isRunning()
            for worker in (self.monitor_worker, self.legacy_telemetry_worker)
        )
        worker_running = worker_running or self._sequence_document_locked or bool(
            getattr(getattr(self, "direct_psoc_panel", None), "is_connected", False)
        )
        idle = (
            not self._monitor_requested
            and not self._legacy_telemetry_requested
            and not worker_running
        )
        ua_retiring = worker_running and not self._monitor_requested
        self.opcua_endpoint_edit.setEnabled(idle)
        self.connect_monitor_button.setEnabled(
            not self._monitor_requested and not ua_retiring
            and not getattr(getattr(self, "direct_psoc_panel", None), "is_connected", False)
        )
        self.disconnect_monitor_button.setEnabled(self._monitor_requested)
        self.export_profile_button.setToolTip(
            "The OPC UA monitor frame does not include installation-profile data."
        )
        self.export_profile_button.setEnabled(
            self._profile_capture_available() and not self._profile_export_pending
        )

    def _profile_capture_available(self) -> bool:
        if self._using_opcua_transport():
            return False
        status = self._latest_live_status
        if (
            not self._monitor_connected
            or self._last_monitor_error
            or status is None
            or self._status_is_prototype(status)
        ):
            return False
        now = time.monotonic()
        transport_age_ms = (now - status.received_monotonic_s) * 1000.0
        snapshot_age_ms = status.snapshot_age_ms(now)
        if not (0 <= transport_age_ms <= 1500 and 0 <= snapshot_age_ms <= 1500):
            return False
        control = status.control
        runtime = status.runtime
        control_generation = control.snapshot_generation
        return bool(
            is_valid_nonzero_even_generation(control_generation)
            and is_valid_nonzero_even_generation(runtime.generation)
            and control.boot_id != 0
            and control.boot_id == runtime.boot_id
            and control.calibration_fingerprint != 0
            and control.calibration_fingerprint == runtime.calibration_fingerprint
            and control.session_id == runtime.session_id
            and control.active_revision == runtime.program_revision
            and control.active_crc32 == runtime.image_crc32
        )

    def closeEvent(self, event):
        if self.direct_psoc_panel.sfc_active:
            self.statusBar().showMessage(
                "SFC still owns control. Stop it and resolve its terminal outcome before closing Studio.", 5000,
            )
            workbench = getattr(self, "_sfc_workbench", None)
            if workbench is not None:
                workbench.show()
                workbench.raise_()
                workbench.activateWindow()
            event.ignore()
            return
        workbench = getattr(self, "_sfc_workbench", None)
        if workbench is not None:
            can_replace = getattr(workbench, "can_replace_document", None)
            if callable(can_replace) and not can_replace():
                # Check the embedded workbench even while it is hidden. Do not
                # close it here: a later shutdown gate may still cancel close.
                event.ignore()
                return
        # The Sequence editor remains alive while SFC is active so its draft
        # can be restored on a context switch. Check that retained draft on
        # close too; otherwise leaving Sequence with "keep this draft" could
        # silently discard it by closing directly from the SFC page.
        if self._sequence_document_is_dirty():
            if not self._can_replace_sequence_document():
                event.ignore()
                return
        payload_workspace = getattr(
            getattr(self, "industrial_workspace", None), "payload_workspace", None
        )
        if payload_workspace is not None and not payload_workspace.shutdown(timeout_ms=3000):
            self.statusBar().showMessage(
                "Waiting for payload capture files and the bounded USB reader shutdown.", 3000
            )
            event.ignore()
            return
        if not self.direct_psoc_panel.shutdown():
            self.statusBar().showMessage("Waiting for Direct PSoC Test to disconnect.", 3000)
            event.ignore()
            return
        workers = tuple({id(worker): worker for worker in (
            self.monitor_worker, self.legacy_telemetry_worker
        ) if worker is not None}.values())
        running = [worker for worker in workers if worker is not None and worker.isRunning()]
        for worker in running:
            worker.stop_monitor()
        for worker in running:
            if not worker.wait(2500):
                self.statusBar().showMessage("Waiting for read-only monitor socket to close.", 3000)
                event.ignore()
                return
        super().closeEvent(event)
        if event.isAccepted():
            self._save_window_layout()
            if self._settings_can_persist:
                try:
                    save_preferences(AppPreferences(
                        language=self.language,
                        damaged_do_channels=tuple(sorted(self._damaged_do_channels)),
                        opcua_endpoint=self.opcua_endpoint_edit.text(),
                    ), self._settings_path)
                except (OSError, ValueError) as exc:
                    LOGGER.warning("Could not save SCARA Studio preferences: %s", exc)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        workspace = getattr(self, "industrial_workspace", None)
        if workspace is not None:
            workspace.on_window_resized()

    def _do_hardware_status_changed(self, channels):
        """Persist a local hardware annotation and refresh choices without I/O."""
        self._damaged_do_channels = frozenset(channels)
        self.editor.set_damaged_do_channels(self._damaged_do_channels)
        if self._settings_can_persist:
            try:
                opcua_endpoint = validate_opcua_endpoint(self.opcua_endpoint_edit.text())
            except ValueError:
                opcua_endpoint = self._preferences.opcua_endpoint
            try:
                preferences = replace(
                    self._preferences,
                    language=self.language,
                    damaged_do_channels=tuple(sorted(self._damaged_do_channels)),
                    opcua_endpoint=opcua_endpoint,
                )
                save_preferences(preferences, self._settings_path)
                self._preferences = preferences
            except (OSError, ValueError) as exc:
                LOGGER.warning("Could not save DO hardware status: %s", exc)
                self._log_message(f"DO hardware status changed locally; saving failed: {exc}")

    def _log_message(self, message: str):
        self.log.appendPlainText(message)
        LOGGER.info(message)

    def _refresh_teach_capture_controls(self):
        self._refresh_teach_drive_controls()
        self._refresh_teach_delete_button()
        active_sfc_direct = bool(
            self.program_kind == "sfc"
            and self.direct_psoc_panel.is_connected
            and self.direct_psoc_panel.backend_mode == "direct_psoc"
        )
        if uses_count_backend(self.document) or active_sfc_direct:
            snapshot = getattr(self.direct_psoc_panel, "_last_snapshot", None)
            reason = direct_teach_capture_block_reason(
                snapshot,
                now_monotonic_s=time.monotonic(),
                connected=(
                    self.direct_psoc_panel.is_connected
                    and (
                        active_sfc_direct
                        or self._control_panel_matches_document()
                    )
                ),
            )
            allowed = reason is None
            capture_status = (
                self._workspace_copy("teach.direct_ready")
                if allowed else f"{self._workspace_copy('teach.direct_blocked')} · {reason}"
            )
        elif self.program_kind == "sequence" and self.editor.execution_mode == "codesys":
            allowed = False
            capture_status = (
                "Encoder-count capture is available after creating a CODESYS count recipe. "
                "Existing Cartesian points are not converted."
                if self.language != "th" else
                "บันทึกตำแหน่งเป็น encoder count ได้หลังสร้างสูตร CODESYS แบบ count "
                "จุด Cartesian เดิมจะไม่ถูกแปลง"
            )
        else:
            if not self._monitor_connected or self._status_is_prototype(self._latest_live_status):
                allowed = False
            else:
                allowed = teach_capture_block_reason(
                    self._latest_live_status,
                    now_monotonic_s=time.monotonic(),
                ) is None
            capture_status = (
                translate("teach.capture_ready", self.language)
                if allowed else translate("teach.capture_blocked", self.language)
            )
        locked = self._sequence_document_locked
        if locked:
            capture_status = self._sequence_edit_locked_text()
        self.capture_teach_button.setEnabled(allowed and not locked)
        self.teach_capture_status.setText(capture_status)
        captured_point_ids = {str(point.get("id", "")) for point in self.document.get("points", [])}
        if self._last_captured_teach_point_id not in captured_point_ids:
            self._last_captured_teach_point_id = None
        self.insert_teach_move_button.setEnabled(
            self.program_kind != "sfc"
            and not locked
            and self._last_captured_teach_point_id is not None
            and self._last_captured_teach_point_id in captured_point_ids
        )

    def _refresh_teach_drive_controls(self):
        if not hasattr(self, "teach_drive_controls") or not hasattr(self, "direct_psoc_panel"):
            return
        controls = self.teach_drive_controls
        if self._selected_control_backend() is None:
            reason = (
                "Drive hold/release requires Direct PSoC or CODESYS control mode."
                if self.language != "th" else "การยึด/คลายไดรฟ์ต้องใช้โหมดควบคุม Direct PSoC หรือ CODESYS"
            )
            state = dict(can_release=False, can_hold=False, reason=reason,
                         axis_states=("Unknown", "Unknown", "Unknown"))
        elif not self._control_panel_matches_document():
            reason = (
                "Connect the control panel using the selected project backend."
                if self.language != "th" else "เชื่อมต่อแผงควบคุมตาม backend ของโปรเจกต์ที่เลือก"
            )
            state = dict(can_release=False, can_hold=False, reason=reason,
                         axis_states=("Unknown", "Unknown", "Unknown"))
        else:
            state = self.direct_psoc_panel.teach_drive_control_state(controls.selected_mask)
        if self._sequence_document_locked:
            state = dict(state, can_release=False, can_hold=False,
                         reason=self._sequence_edit_locked_text())
        controls.set_controller_state(**state)

    def _request_teach_drive_state(self, enabled: bool, mask: int):
        if (
            self._selected_control_backend() is None
            or not self._control_panel_matches_document()
            or self._sequence_document_locked
        ):
            self._refresh_teach_drive_controls()
            return
        accepted = self.direct_psoc_panel.request_teach_drive_state(enabled, mask)
        self._log_message(
            f"Teach {'HOLD' if enabled else 'RELEASE'} mask=0x{mask:02X} · "
            + ("queued; waiting for correlated DONE" if accepted else "blocked")
        )
        self._refresh_teach_drive_controls()

    def _sequence_edit_locked_text(self) -> str:
        return (
            "Unavailable while a sequence is active."
            if self.language != "th" else
            "ไม่สามารถใช้ได้ขณะลำดับงานกำลังทำงาน"
        )

    def _refresh_teach_workspace_live_status(self):
        self._refresh_teach_drive_controls()
        if not hasattr(self, "teach_live_status"):
            return
        active_sfc_direct = bool(
            self.program_kind == "sfc"
            and self.direct_psoc_panel.is_connected
            and self.direct_psoc_panel.backend_mode == "direct_psoc"
        )
        if active_sfc_direct or (
            self.program_kind == "sequence" and self._selected_control_backend() is not None
        ):
            connected = self.direct_psoc_panel.is_connected
            snapshot = getattr(self.direct_psoc_panel, "_last_snapshot", None)
            reason = direct_teach_capture_block_reason(
                snapshot,
                now_monotonic_s=time.monotonic(),
                connected=connected and (
                    active_sfc_direct or self._control_panel_matches_document()
                ),
            )
            if reason is None and snapshot is not None:
                counts = snapshot.actual_counts
                self.teach_live_status.setText(self._workspace_copy("teach.direct_ready"))
                self.teach_live_pose.setText(
                    f"J1 {counts[0]} counts · J2 {counts[1]} counts · J3 {counts[2]} counts"
                )
            else:
                self.teach_live_status.setText(
                    f"{self._workspace_copy('teach.direct_blocked')} · {reason}"
                )
                self.teach_live_pose.setText(translate("teach.pose_unavailable", self.language))
            from .ui.teach_workspace import refresh_teach_workspace_state
            refresh_teach_workspace_state(self)
            if self.editor.execution_mode == "codesys" and not uses_count_backend(self.document):
                # The legacy Cartesian editor may still show only raw counts
                # from this control session; they are never presented as mm.
                if reason is None and snapshot is not None:
                    counts = snapshot.actual_counts
                    self.teach_live_pose.setText(
                        f"J1 {counts[0]} counts · J2 {counts[1]} counts · J3 {counts[2]} counts"
                    )
                else:
                    self.teach_live_pose.setText(translate("teach.pose_unavailable", self.language))
            return
        status = self._latest_live_status
        if self._status_is_prototype(status):
            status = None
        reason = teach_capture_block_reason(status, now_monotonic_s=time.monotonic())
        if self._last_monitor_error:
            self.teach_live_status.setText(
                f"{translate('teach.live_error', self.language)} · {self._last_monitor_error}"
            )
            self.teach_live_pose.setText(translate("teach.pose_unavailable", self.language))
        elif not self._monitor_connected:
            self.teach_live_status.setText(translate("teach.live_disconnected", self.language))
            self.teach_live_pose.setText(translate("teach.pose_unavailable", self.language))
        elif reason is not None or status is None:
            self.teach_live_status.setText(translate("teach.live_blocked", self.language))
            self.teach_live_pose.setText(translate("teach.pose_unavailable", self.language))
        else:
            runtime = status.runtime
            x_um, y_um, z_um = runtime.pose_um
            age = runtime.feedback_age_ms
            self.teach_live_status.setText(
                f"{translate('teach.live_ready', self.language)} · {self.live_status_label.text()} · "
                f"{translate('teach.feedback_age', self.language).format(age=age)}"
            )
            self.teach_live_pose.setText(
                translate("teach.pose_mm", self.language).format(
                    x=x_um / 1000.0, y=y_um / 1000.0, z=z_um / 1000.0,
                )
            )
        from .ui.teach_workspace import refresh_teach_workspace_state
        refresh_teach_workspace_state(self)

    def _refresh_teach_delete_button(self):
        self.delete_teach_point_button.setEnabled(
            not self._program_edits_are_locked()
            and self.teach_points_table.selectionModel().hasSelection()
        )

    def _delete_selected_teach_point(self):
        if self._program_edits_are_locked():
            return
        rows = self.teach_points_table.selectionModel().selectedRows()
        if len(rows) != 1:
            return
        item = self.teach_points_table.item(rows[0].row(), 0)
        if item is None:
            return
        point_id = item.data(Qt.ItemDataRole.UserRole)
        if not point_id:
            return
        name = item.text()
        if self.program_kind == "sfc":
            if not self._update_sfc_teach_references(remove_point_id=point_id):
                return
        elif not self.editor.remove_taught_point(point_id):
            self.statusBar().showMessage(
                translate("teach.delete_point_in_use", self.language).format(name=name), 8000
            )
            return
        if self._last_captured_teach_point_id == point_id:
            self._last_captured_teach_point_id = None
        self._refresh_teach_capture_controls()
        self.statusBar().showMessage(
            translate("teach.point_deleted", self.language).format(name=name), 6000
        )

    def _clear_captured_teach_point(self):
        self._last_captured_teach_point_id = None
        self._refresh_teach_capture_controls()
        from .ui.teach_workspace import refresh_teach_workspace_state
        refresh_teach_workspace_state(self)

    def _capture_live_pose(self):
        if self._sequence_document_locked:
            self.statusBar().showMessage(self._sequence_edit_locked_text(), 6000)
            return
        active_sfc_direct = bool(
            self.program_kind == "sfc"
            and self.direct_psoc_panel.is_connected
            and self.direct_psoc_panel.backend_mode == "direct_psoc"
        )
        if (
            self.program_kind == "sequence"
            and self.editor.execution_mode == "codesys"
            and not uses_count_backend(self.document)
        ):
            self.statusBar().showMessage(
                "Create a CODESYS encoder-count recipe before capturing this count as a program point. Existing Cartesian points are not converted.",
                8000,
            )
            self._refresh_teach_capture_controls()
            return
        if uses_count_backend(self.document) or active_sfc_direct:
            snapshot = getattr(self.direct_psoc_panel, "_last_snapshot", None)
            try:
                point = capture_direct_teach_point(
                    snapshot,
                    self.teach_point_name.text(),
                    now_monotonic_s=time.monotonic(),
                    connected=(
                        self.direct_psoc_panel.is_connected
                        and (
                            active_sfc_direct
                            or self._control_panel_matches_document()
                        )
                    ),
                )
                if self.program_kind == "sfc":
                    points = copy.deepcopy(self.document.get("points", []))
                    points.append(copy.deepcopy(point))
                    if not self._update_sfc_teach_references(points=points):
                        return
                else:
                    self.editor.add_taught_point(point)
            except (TeachCaptureError, ValueError) as exc:
                self.statusBar().showMessage(str(exc), 6000)
                self._refresh_teach_capture_controls()
                return
            self._last_captured_teach_point_id = str(point["id"])
            self._refresh_teach_points()
            self._refresh_teach_capture_controls()
            counts = point["encoder_counts"]
            self._log_message(
                f"Captured local point {point['name']} at J1 {counts[0]}, J2 {counts[1]}, "
                f"J3 {counts[2]} counts · no Cartesian calibration required · no machine command sent."
            )
            self.statusBar().showMessage(
                "Direct encoder counts added to the local draft; no machine command was sent.", 6000
            )
            return
        if not self._monitor_connected or self._status_is_prototype(self._latest_live_status):
            self._refresh_teach_capture_controls()
            return
        try:
            point = capture_teach_point(
                self._latest_live_status,
                self.teach_point_name.text(),
                now_monotonic_s=time.monotonic(),
            )
            if self.program_kind == "sfc":
                points = copy.deepcopy(self.document.get("points", []))
                points.append(copy.deepcopy(point))
                if not self._update_sfc_teach_references(points=points):
                    return
            else:
                self.editor.add_taught_point(point)
        except (TeachCaptureError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            self._refresh_teach_capture_controls()
            return
        self._last_captured_teach_point_id = str(point["id"])
        self._refresh_teach_points()
        self._refresh_teach_capture_controls()
        self._log_message(
            f"Captured local point {point['name']} at "
            f"{point['pose_mm']['x']:.3f}, {point['pose_mm']['y']:.3f}, "
            f"{point['pose_mm']['z']:.3f} mm · calibration "
            f"{point['provenance']['calibration_fingerprint']} · no machine command sent."
        )
        self.statusBar().showMessage(
            "Live pose added to the local draft; machine binding was not changed.", 6000
        )

    def _insert_captured_teach_point_as_move(self):
        if self.program_kind == "sfc":
            self.statusBar().showMessage(
                "SFC Teach points are saved as chart references; add an action in the SFC graph explicitly.",
                6000,
            )
            return
        if self._sequence_document_locked:
            self.statusBar().showMessage(self._sequence_edit_locked_text(), 6000)
            return
        point_id = self._last_captured_teach_point_id
        if point_id is None or not any(
            str(point.get("id", "")) == point_id for point in self.document.get("points", [])
        ):
            self._last_captured_teach_point_id = None
            self._refresh_teach_capture_controls()
            self.statusBar().showMessage(translate("teach.insert_missing", self.language), 6000)
            return
        # Point drops are the editor's public insertion signal and are handled
        # by its existing undoable snapshot command. Inserting into the root
        # sequence stays local and does not cross the controller boundary.
        self.editor.tree.pointDropped.emit(point_id, None, len(self.document["blocks"]))
        self._last_captured_teach_point_id = None
        self._refresh_teach_capture_controls()
        self.workspace_tabs.setCurrentWidget(self.program_workspace)
        self.statusBar().showMessage(translate("teach.inserted_move", self.language), 6000)

    def _document_changed(self):
        if self.program_kind == "sfc":
            return
        self.document = self.editor.document
        self._sequence_document = self.document
        self._sync_direct_do_names()
        self._refresh_teach_points()
        self._live_compile_cache_key = None
        self._live_compile_cache = None
        self._live_draft_analysis_key = None
        self._live_draft_analysis = None
        self.editor.set_live_active_node(None)
        self._refresh_teach_capture_controls()
        self.statusBar().showMessage(f"Draft updated · revision {self.document['revision']}", 4000)
        self._update_draft_status()
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        self._refresh_program_controls(refresh_execution_status=True)
        self._refresh_settings_apply_gate()

    def _sync_direct_do_names(self):
        setter = getattr(self.direct_psoc_panel, "set_do_channel_names", None)
        if not callable(setter):
            return
        names = {}
        for channel, name in do_names_for_display(self.document).items():
            try:
                index = int(channel) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= index < 16 and isinstance(name, str) and name.strip():
                names[index] = name.strip()
        setter(names)

    def _compiled_draft_for_live(self):
        key = (str(self.document.get("document_id", "")), int(self.document.get("revision", 0)))
        if key != self._live_compile_cache_key:
            try:
                self._live_compile_cache = compile_project(self.document)
            except (ProgramValidationError, ValueError):
                self._live_compile_cache = None
            self._live_compile_cache_key = key
        return self._live_compile_cache

    def _update_draft_status(self, _clean: bool | None = None):
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            dirty = bool(getattr(workbench, "is_dirty", False))
            path = getattr(workbench, "path", None)
        else:
            dirty = self._sequence_document_is_dirty()
            path = self._sequence_file_path
        if dirty:
            self.draft_status.setText(translate("status.draft.unsaved", self.language))
            self.draft_status.setStyleSheet("border-left:5px solid #d97706")
        elif path is None:
            self.draft_status.setText(translate("status.draft.not_saved", self.language))
            self.draft_status.setStyleSheet("border-left:5px solid #667085")
        else:
            self.draft_status.setText(translate("status.draft.saved", self.language))
            self.draft_status.setStyleSheet("border-left:5px solid #0c9b79")

    def new_project(self, kind: str | None = None):
        # QPushButton.clicked and QAction.triggered both emit a checked bool.
        # Treat that UI signal payload as the absence of an explicit kind so
        # the project picker opens when New is activated from the toolbar/menu.
        if not isinstance(kind, str):
            kind = None
        if kind is None:
            dialog = NewProjectDialog(self, language=self.language)
            dialog.open_requested.connect(self.open_project)
            if dialog.exec() != NewProjectDialog.DialogCode.Accepted:
                return
            kind = dialog.chosen_kind
        return self._create_project_of_kind(kind)

    def _create_project_of_kind(self, kind: str | None):
        if kind not in {"sequence", "sfc"}:
            return
        if self._sequence_execution_is_active():
            QMessageBox.information(
                self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
            )
            return
        if kind == "sfc":
            if not self._confirm_sequence_context_switch():
                return
            workbench = self._ensure_sfc_workbench()
            if not workbench.new_chart():
                return
            self._last_captured_teach_point_id = None
            self._set_program_kind("sfc")
            self._live_compile_cache_key = None
            self._live_compile_cache = None
            self._refresh_teach_points()
            self._refresh_teach_capture_controls()
            self._log_message("Created a new SFC chart. Its initial step contains no actions.")
            return

        sfc_workbench_to_replace = None
        if self.program_kind == "sfc":
            sfc_workbench_to_replace = getattr(self, "_sfc_workbench", None)
            if (
                sfc_workbench_to_replace is not None
                and not sfc_workbench_to_replace.can_replace_document()
            ):
                return
        if not self._can_replace_sequence_document():
            return
        if (
            sfc_workbench_to_replace is not None
            and not self._reset_sfc_after_project_replacement(sfc_workbench_to_replace)
        ):
            return
        self._last_captured_teach_point_id = None
        self.document = _new_default_document()
        self._sequence_document = self.document
        self._saved_teach_points_by_id = {}
        self._sequence_saved_teach_points_by_id = {}
        self.file_path = None
        self._sequence_file_path = None
        self._live_compile_cache_key = None
        self._live_compile_cache = None
        self._live_draft_analysis_key = None
        self._live_draft_analysis = None
        self.editor.set_document(self.document)
        self.editor.set_live_active_node(None)
        self._set_program_kind("sequence")
        self._refresh_teach_points()
        self._refresh_teach_capture_controls()
        self._update_draft_status()
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        self._log_message("Created a Direct PSoC draft. No controller was connected or controls enabled.")

    def open_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open SCARA program",
            str(projects_directory()),
            "SCARA projects (*.scara.json *.sfc.json);;JSON files (*.json)",
        )
        if not path:
            return
        try:
            if Path(path).stat().st_size > 2_000_000:
                raise ValueError("SCARA project JSON exceeds the 2 MB limit")
            raw = Path(path).read_bytes()
            payload = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "Could not open program", str(exc))
            return
        if isinstance(payload, dict) and payload.get("program_kind") == "sfc":
            from .sfc.contract import loads_chart

            try:
                chart = loads_chart(raw)
            except (TypeError, ValueError) as exc:
                QMessageBox.critical(self, "Could not open SFC chart", str(exc))
                return
            if self._sequence_execution_is_active():
                QMessageBox.information(
                    self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
                )
                return
            if not self._confirm_sequence_context_switch():
                return
            workbench = self._ensure_sfc_workbench()
            if not workbench.load_chart(chart, path=path, confirm_discard=True):
                return
            self._last_captured_teach_point_id = None
            self._set_program_kind("sfc")
            self._live_compile_cache_key = None
            self._live_compile_cache = None
            self._refresh_teach_points()
            self._refresh_teach_capture_controls()
            self._log_message(f"Opened SFC chart {path} · revision {chart.revision}.")
            return

        try:
            loaded = load_project(path)
        except (ProgramValidationError, OSError, ValueError) as exc:
            QMessageBox.critical(self, "Could not open program", str(exc))
            return
        if self._sequence_execution_is_active():
            QMessageBox.information(
                self, "Sequence active", "Stop the active sequence and resolve its terminal result first."
            )
            return
        sfc_workbench_to_replace = None
        if self.program_kind == "sfc":
            sfc_workbench_to_replace = getattr(self, "_sfc_workbench", None)
            if (
                sfc_workbench_to_replace is not None
                and not sfc_workbench_to_replace.can_replace_document()
            ):
                return
        if not self._can_replace_sequence_document():
            return
        if (
            sfc_workbench_to_replace is not None
            and not self._reset_sfc_after_project_replacement(sfc_workbench_to_replace)
        ):
            return
        self._last_captured_teach_point_id = None
        self.document = loaded.copy_data()
        self._sequence_document = self.document
        self._saved_teach_points_by_id = {
            str(point["id"]): copy.deepcopy(point)
            for point in self.document.get("points", [])
            if point.get("id") is not None
        }
        self._sequence_saved_teach_points_by_id = copy.deepcopy(
            self._saved_teach_points_by_id
        )
        self.file_path = Path(path)
        self._sequence_file_path = self.file_path
        self._live_compile_cache_key = None
        self._live_compile_cache = None
        self._live_draft_analysis_key = None
        self._live_draft_analysis = None
        self.editor.set_document(self.document)
        self._set_program_kind("sequence")
        panel = self.direct_psoc_panel
        connected_backend = (
            getattr(panel, "backend_mode", None)
            if getattr(panel, "is_connected", False)
            else None
        )
        profile_target = _connected_count_profile_target(self.document, connected_backend)
        if profile_target is not None:
            mode_index = self.editor.mode_combo.findData(profile_target)
            if mode_index >= 0:
                self.editor.mode_combo.setCurrentIndex(mode_index)
                if self.editor.execution_mode == profile_target:
                    backend_label = (
                        "CODESYS OPC UA encoder-count"
                        if profile_target == "codesys"
                        else "Direct PSoC encoder-count"
                    )
                    self._log_message(
                        f"Selected the connected {backend_label} profile in the unsaved draft. "
                        "Points and blocks are unchanged; save the program to keep this mode."
                    )
        self.editor.set_live_active_node(None)
        self._refresh_teach_points()
        self._refresh_teach_capture_controls()
        self._update_draft_status()
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        self._log_message(f"Opened {self.file_path} · revision {self.document['revision']}.")

    def save_project(self):
        if self._sequence_execution_is_active():
            return
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            if workbench is None or not workbench.save_project():
                return False
            self.file_path = workbench.path
            self._update_draft_status()
            self._refresh_teach_points()
            self._log_message(f"Saved SFC chart {workbench.path}.")
            return True
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Choose a project type before saving.", 5000)
            return False
        path = self.file_path
        if path is None:
            selected, _ = QFileDialog.getSaveFileName(
                self,
                "Save SCARA program",
                str(projects_directory() / "program.scara.json"),
                "SCARA programs (*.scara.json)",
            )
            if not selected:
                return
            path = Path(selected)
            if not str(path).endswith(".scara.json"):
                path = path.with_name(path.name + ".scara.json")
        try:
            save_project(path, self.document)
        except ProgramValidationError as exc:
            QMessageBox.critical(self, "Could not save program", str(exc))
            return
        self.file_path = path
        self._sequence_file_path = path
        self._sequence_document = self.document
        self._saved_teach_points_by_id = {
            str(point["id"]): copy.deepcopy(point)
            for point in self.document.get("points", [])
            if point.get("id") is not None
        }
        self._sequence_saved_teach_points_by_id = copy.deepcopy(
            self._saved_teach_points_by_id
        )
        self._refresh_teach_points()
        self.editor.undo_stack.setClean()
        self._update_draft_status()
        self._log_message(f"Saved {path} · revision {self.document['revision']}.")
        self.statusBar().showMessage(f"Saved {path}", 5000)
        return True

    def validate(self):
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            if workbench is None:
                return
            try:
                from .sfc.contract import validate_chart

                validate_chart(workbench.editor.chart())
            except (AttributeError, TypeError, ValueError) as exc:
                QMessageBox.warning(self, "SFC validation failed", str(exc))
                self._log_message(f"SFC validation failed: {exc}")
                return
            self._log_message("SFC chart structure is valid. Controller readiness remains separately gated.")
            self.statusBar().showMessage("SFC chart structure is valid.", 5000)
            return
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Choose a project type before validating.", 5000)
            return
        try:
            document = validate_project(self.document)
            compiled = compile_project(document)
        except (ProgramValidationError, ValueError) as exc:
            if isinstance(exc, ProgramValidationError):
                self.editor.set_validation_error(exc)
            QMessageBox.warning(self, "Validation failed", str(exc))
            self._log_message(f"Validation failed: {exc}")
            return
        self._log_message(f"Valid · {compiled.instruction_count} compiled instructions including END · CRC32 {compiled.image_crc32:08X}.")
        self.statusBar().showMessage("Program structure and compiler checks passed for simulation.", 5000)

    def compile_preview(self):
        if self.program_kind == "sfc":
            self.statusBar().showMessage(
                "SFC charts use their SFC runtime and do not use the Sequence compiler preview.", 6000
            )
            return
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Choose a Sequence project before compiling a preview.", 5000)
            return
        try:
            result = compile_project(self.document)
        except (ProgramValidationError, ValueError) as exc:
            QMessageBox.warning(self, "Compile preview failed", str(exc))
            return
        chunks = make_upload_chunks(result.image)
        final_words = len(chunks[-1].words)
        required = required_capabilities(result.image)
        self._log_message(f"Preview image: {result.instruction_count} instructions · {result.total_words} WORDs · {len(chunks)} chunks · final {final_words} WORDs · CRC32 {result.image_crc32:08X} · required PLC capability mask 0x{required:04X}.")
        QMessageBox.information(self, "Compiled preview", f"Instructions including END: {result.instruction_count}\nImage size: {result.total_words} WORDs\n120-WORD upload chunks: {len(chunks)} (last chunk {final_words} WORDs)\nCRC32: {result.image_crc32:08X}\nRequired PLC capabilities: 0x{required:04X}\n\nThis image is not uploaded. Machine upload remains blocked until the PLC reports matching capabilities and a verified machine binding.")

    def _ensure_loaded(self):
        if self.simulation.status().state == ProgramState.EMPTY:
            self.simulation.upload(self.document)
            self._refresh_simulation_controls()

    def _simulation_matches_draft(self) -> bool:
        return (
            self.simulation.loaded_document_id == self.document.get("document_id") and
            self.simulation.loaded_revision == self.document.get("revision")
        )

    def _load_draft_for_simulation(self):
        self.simulation.upload(self.document)
        self._refresh_simulation_controls()

    def _set_virtual_di(self, channel: int, value: bool):
        self.simulation.set_di(channel, value)
        self._tick()

    def _manual_jog(self, axis: int, direction: int):
        try:
            self.manual_simulation.jog_endpoint(axis, direction * self.manual_jog_step.value())
        except (RuntimeError, TypeError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self._set_manual_preview_status("manual.updated")
        self._tick()

    def _set_virtual_preview_origin(self):
        try:
            self.manual_simulation.set_preview_origin()
        except (RuntimeError, TypeError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self._set_manual_preview_status("manual.origin_set")
        self._tick()

    def _set_virtual_do(self, channel: int, value: bool):
        try:
            self.manual_simulation.set_virtual_do(channel, value)
        except (RuntimeError, TypeError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            self._refresh_virtual_do(self.simulation.status().digital_outputs)
            return
        self._tick()

    def _refresh_simulation_controls(self):
        current_node = self.fault_node_combo.currentData()
        self.fault_node_combo.blockSignals(True)
        self.fault_node_combo.clear()
        for node_id in self.simulation.source_node_ids:
            self.fault_node_combo.addItem(node_id, node_id)
        if current_node is not None:
            index = self.fault_node_combo.findData(current_node)
            if index >= 0:
                self.fault_node_combo.setCurrentIndex(index)
        self.fault_node_combo.blockSignals(False)
        enabled = self.simulation.status().state != ProgramState.EMPTY
        self.fault_node_combo.setEnabled(enabled and self.fault_node_combo.count() > 0)
        self.fault_type_combo.setEnabled(enabled)
        self.inject_fault_button.setEnabled(enabled and self.fault_node_combo.count() > 0)
        for checkbox, value in zip(self.di_checkboxes, self.simulation.status().digital_inputs, strict=True):
            checkbox.blockSignals(True)
            checkbox.setChecked(value)
            checkbox.blockSignals(False)
        self._refresh_manual_controls(self.simulation.status().state)

    def _refresh_manual_controls(self, state: ProgramState):
        manual_available = state not in (ProgramState.RUNNING, ProgramState.PAUSED)
        for button in self.manual_jog_buttons:
            button.setEnabled(manual_available)
        self.manual_jog_step.setEnabled(manual_available)
        self.set_preview_origin_button.setEnabled(manual_available)
        for checkbox in self.virtual_do_checkboxes:
            checkbox.setEnabled(manual_available)
        if not manual_available:
            self._set_manual_preview_status("manual.locked")
        elif self._manual_preview_status_key == "manual.locked":
            self._set_manual_preview_status("manual.safety")

    def _queue_simulation_fault(self):
        node_id = self.fault_node_combo.currentData()
        fault = self.fault_type_combo.currentData()
        if not node_id or not fault:
            self.statusBar().showMessage("Select a source node and fault type first.", 5000)
            return
        if (self.simulation.status().state not in (ProgramState.RUNNING, ProgramState.PAUSED) and
                not self._simulation_matches_draft()):
            self._load_draft_for_simulation()
            node_id = self.fault_node_combo.currentData()
            if not node_id:
                self.statusBar().showMessage("The current draft has no compiled source nodes.", 5000)
                return
        try:
            self.simulation.inject_fault(node_id, fault)
        except (RuntimeError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self._log_message(f"Queued virtual {fault} injection for {node_id} (next matching execution only).")
        self._tick()

    def _clear_simulation_faults(self):
        self.simulation.clear_fault_injections()
        self._tick()

    def run_simulation(self):
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            if workbench is not None:
                workbench._run()
            return
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Choose a project type before starting simulation.", 5000)
            return
        state = self.simulation.status().state
        if state == ProgramState.READY:
            if not self._simulation_matches_draft():
                self._load_draft_for_simulation()
            self.simulation.run()
        elif state == ProgramState.PAUSED:
            self.simulation.resume()
        else:
            self.statusBar().showMessage("Reset the simulation before starting a new run.", 5000)
        self._tick()

    def step_simulation(self):
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Single-step is available for Sequence simulation only.", 5000)
            return
        try:
            state = self.simulation.status().state
            if state in (ProgramState.EMPTY, ProgramState.READY) and (
                state == ProgramState.EMPTY or not self._simulation_matches_draft()
            ):
                self._load_draft_for_simulation()
            self.simulation.step()
        except (RuntimeError, ProgramValidationError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
        self._tick()

    def toggle_pause(self):
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Pause is available for Sequence simulation only.", 5000)
            return
        state = self.simulation.status().state
        if state == ProgramState.RUNNING:
            self.simulation.pause()
        elif state == ProgramState.PAUSED:
            self.simulation.resume()
        self._tick()

    def stop_simulation(self):
        if self.program_kind == "sfc":
            workbench = getattr(self, "_sfc_workbench", None)
            if workbench is not None and getattr(workbench, "_simulation_running", False):
                workbench._stop()
            return
        if self.program_kind != "sequence":
            return
        self.simulation.stop()
        self._tick()

    def reset_simulation(self):
        if self.program_kind != "sequence":
            self.statusBar().showMessage("Reset is available for Sequence simulation only.", 5000)
            return
        state = self.simulation.status().state
        try:
            if state in (ProgramState.DONE, ProgramState.ABORTED, ProgramState.FAULT):
                self.simulation.reset()
            else:
                self.simulation.upload(self.document)
        except (RuntimeError, ProgramValidationError, ValueError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
        self._tick()

    def _tick(self):
        snapshot = self.simulation.tick()
        self._update_snapshot(snapshot)
        self._refresh_program_controls()
        self._refresh_live_freshness()
        self._tick_codesys_sequence()
        self.legacy_telemetry_view.refresh_freshness(time.monotonic())
        coordinator = self._settings_coordinator
        if coordinator is not None and self._settings_transaction_active:
            coordinator.tick()
            self._refresh_settings_coordinator_status()
        self._refresh_settings_apply_gate()

    def _tick_codesys_sequence(self):
        mode = self._codesys_sequence_mode
        if mode is None:
            return
        try:
            mode.tick()
        except (RuntimeError, TypeError, ValueError) as exc:
            with self._codesys_authorized_requests_lock:
                self._codesys_sequence_gate_open = False
                self._codesys_authorized_requests.clear()
            self._log_message(
                f"CODESYS sequence watchdog tick failed; writes disabled and no retry: {exc}"
            )
            self.execution_status_panel.set_status({
                "mode": "CODESYS",
                "state": "fault",
                "current_block_id": self._live_source_block_id,
                "message": f"Lifecycle tick failed; writes are disabled. {exc}",
            })
            self._set_sequence_document_locked(True)
            return
        self._refresh_codesys_sequence_status()

    def _codesys_sequence_is_unreleased(self) -> bool:
        mode = self._codesys_sequence_mode
        return bool(
            mode is not None
            and self._codesys_sequence_request_may_have_reached_plc
            and mode.lifecycle.state.name != "RELEASED"
        )

    def _refresh_live_freshness(self):
        if self._monitor_connected and self._last_live_received_monotonic is not None and not self._last_monitor_error:
            now = time.monotonic()
            transport_age_ms = max(0.0, (now - self._last_live_received_monotonic) * 1000.0)
            generation_age_ms = (
                max(0.0, self._latest_live_status.snapshot_age_ms(now))
                if self._latest_live_status is not None else transport_age_ms
            )
            stale = transport_age_ms > 1500 or generation_age_ms > 1500
            if stale:
                if self._status_is_prototype(self._latest_live_status):
                    self.live_status_label.setText(
                        translate("monitor.prototype_stale", self.language).format(
                            snapshot_age_ms=int(generation_age_ms),
                            transport_age_ms=int(transport_age_ms),
                        )
                    )
                else:
                    self.live_status_label.setText(
                        f"PLC MONITOR · STALE · generation {int(generation_age_ms)} ms · "
                        f"read {int(transport_age_ms)} ms ago"
                    )
                self.editor.set_live_active_node(None)
                self._live_source_map_detail = " · source map cleared because PLC data/read is stale"
            self.live_status_details.setText(
                f"{self._live_details_base}{self._live_source_map_detail} · "
                f"PLC generation age {int(generation_age_ms)} ms · "
                f"transport read age {int(transport_age_ms)} ms"
            )
        self._refresh_teach_capture_controls()
        self._refresh_teach_workspace_live_status()
        self._refresh_live_precheck()
        self._refresh_profile_preview()
        self._refresh_endpoint_controls()

    def _refresh_live_precheck(self):
        if not hasattr(self, "live_precheck_label"):
            return
        key = (str(self.document.get("document_id", "")), int(self.document.get("revision", 0)))
        if key != self._live_draft_analysis_key:
            self._live_draft_analysis = analyze_live_draft(self.document)
            self._live_draft_analysis_key = key
        if (
            self._monitor_connected
            and not self._last_monitor_error
            and self._status_is_prototype(self._latest_live_status)
        ):
            message = translate("live_precheck.prototype", self.language)
            self.live_precheck_label.setText(message)
            self.live_precheck_label.setStyleSheet(
                "color:#344054;background:#e9f2f8;border:1px solid #bfd3e2;"
                "border-radius:6px;padding:7px;font-weight:600"
            )
            self.live_precheck_label.setToolTip(message)
            return
        report = evaluate_live_eligibility(
            self._live_draft_analysis or LiveDraftAnalysis(None, "draft_invalid"),
            (
                self._latest_live_status
                if self._monitor_connected
                and not self._last_monitor_error
                and not self._status_is_prototype(self._latest_live_status)
                else None
            ),
            time.monotonic(),
        )
        if report.eligible:
            self.live_precheck_label.setText(translate("live_precheck.eligible", self.language))
            self.live_precheck_label.setStyleSheet(
                "color:#05603a;background:#ecfdf3;border:1px solid #75d6a3;"
                "border-radius:6px;padding:7px;font-weight:600"
            )
        else:
            reason_labels = [
                translate(f"live_precheck.reason.{code}", self.language)
                for code in report.blockers
            ]
            detail = ", ".join(reason_labels)
            if report.missing_capabilities:
                detail += f" · missing capability bits 0x{report.missing_capabilities:04X}"
            self.live_precheck_label.setText(
                translate("live_precheck.blocked", self.language).format(reasons=detail)
            )
            self.live_precheck_label.setStyleSheet(
                "color:#7a2e0e;background:#fff4e5;border:1px solid #f5c27a;"
                "border-radius:6px;padding:7px;font-weight:600"
            )
        self.live_precheck_label.setToolTip(
            f"Required capabilities: 0x{report.required_capabilities:04X}; "
            f"available: 0x{report.available_capabilities:04X}. "
            "Precheck only: this does not upload, acquire control, enable drives, or run a program."
        )

    def _update_snapshot(self, snapshot):
        self.snapshot = snapshot
        simulation_only = self.document.get("simulation_only") is True
        if not simulation_only and uses_count_backend(self.document):
            mode_label = (
                "DIRECT PSoC" if execution_mode(self.document) == "direct_psoc"
                else "CODESYS OPC UA COUNT"
            )
            self.program_status.setText(
                f"PROGRAM · {mode_label} · {self._direct_sequence_state.upper()}"
            )
            if execution_mode(self.document) == "codesys":
                connection = "CONNECTED" if (
                    self.direct_psoc_panel.is_connected
                    and self._control_panel_matches_document()
                ) else "DISCONNECTED"
                self.robot_status.setText(f"ROBOT · CODESYS OPC UA CONTROL · {connection}")
            return
        if not simulation_only and execution_mode(self.document) == "codesys":
            connection = (
                "CONNECTED" if self.direct_psoc_panel.is_connected
                and self._control_panel_matches_document() else "DISCONNECTED"
            )
            self.program_status.setText("PROGRAM · CODESYS OPC UA CONTROL · COUNT PROFILE REQUIRED")
            self.robot_status.setText(f"ROBOT · CODESYS OPC UA CONTROL · {connection}")
            return
        if execution_mode(self.document) == "direct_psoc":
            self.program_status.setText(f"PROGRAM · DIRECT PSoC · {self._direct_sequence_state.upper()}")
        else:
            self.editor.set_active_node(snapshot.active_node_id, snapshot.active_occurrence)
            run_text = f" · run {snapshot.run_id}" if snapshot.run_id else ""
            program_state = status_label("program", snapshot.state.value, self.language)
            robot_state = status_label("robot", snapshot.robot_state.value, self.language)
            self.program_status.setText(f"PROGRAM · {program_state}{run_text}")
            self.robot_status.setText(f"ROBOT · {robot_state} · SIMULATED")
        self.action_status.setText(
            f"ACTION · id={snapshot.action_id} · {snapshot.action_phase.name} · {snapshot.action_result.name}"
        )
        self.binding_status.setText(translate("status.binding_unbound", self.language))
        self.pose_view.set_pose(snapshot.pose_mm)
        x_mm, y_mm, z_mm = snapshot.pose_mm
        self.position_summary.setText(f"X {x_mm:.3f} · Y {y_mm:.3f} · Z {z_mm:.3f} mm")
        self._refresh_virtual_di(snapshot.digital_inputs)
        self._refresh_virtual_do(snapshot.digital_outputs)
        self._refresh_manual_controls(snapshot.state)
        pause_key = "button.resume" if snapshot.state == ProgramState.PAUSED else "button.pause"
        self.buttons["pause"].setText(translate(pause_key, self.language))
        self.buttons["pause"].setEnabled(snapshot.state in (ProgramState.RUNNING, ProgramState.PAUSED))
        if hasattr(self, "_menu_actions") and "pause" in self._menu_actions:
            menu_pause_key = "button.resume" if snapshot.state == ProgramState.PAUSED else "button.pause"
            self._menu_actions["pause"].setText(translate(menu_pause_key, self.language))
        self.buttons["stop"].setEnabled(snapshot.state in (ProgramState.RUNNING, ProgramState.PAUSED))
        self.buttons["reset"].setEnabled(snapshot.state != ProgramState.EMPTY)
        for event in self.simulation.events(self._shown_event_sequence):
            self._log_message(f"[{event.level.upper()}] {event.message}" + (f" · {event.node_id}" if event.node_id else ""))
            self._shown_event_sequence = event.sequence
        if snapshot.fault:
            self.statusBar().showMessage(snapshot.fault, 8000)

    def _refresh_virtual_di(self, values: tuple[bool, ...]):
        for checkbox, value in zip(self.di_checkboxes, values, strict=True):
            if checkbox.isChecked() != value:
                checkbox.blockSignals(True)
                checkbox.setChecked(value)
                checkbox.blockSignals(False)

    def _refresh_virtual_do(self, values: tuple[bool, ...]):
        for checkbox, value in zip(self.virtual_do_checkboxes, values, strict=True):
            if checkbox.isChecked() != value:
                checkbox.blockSignals(True)
                checkbox.setChecked(value)
                checkbox.blockSignals(False)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("SCARA Studio")
    app.setOrganizationName("SCARA Studio")
    app.setWindowIcon(_application_icon())
    try:
        log_path = configure_logging()
        LOGGER.info("SCARA Studio starting; log file: %s", log_path)
    except OSError as exc:
        logging.basicConfig(level=logging.INFO)
        LOGGER.warning("Could not create the per-user log file: %s", exc)
    LOGGER.info("SCARA Studio version: %s", __version__)
    window = MainWindow()
    from .payload_opcua import PayloadPublisher
    from .settings import DEFAULT_OPCUA_ENDPOINT

    publisher = PayloadPublisher(DEFAULT_OPCUA_ENDPOINT)
    window.direct_psoc_panel.payload_decision_changed.connect(publisher.update)
    window.direct_psoc_panel.emergency_changed.connect(publisher.update_emergency)
    app.aboutToQuit.connect(publisher.close)
    publisher.start()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
