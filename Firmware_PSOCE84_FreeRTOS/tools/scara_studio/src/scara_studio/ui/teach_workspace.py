"""Teach workspace construction; controller handlers remain on the window."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from ..domain import execution_mode
from ..ui_text import translate
from .industrial_theme import apply_role, configure_table
from .teach_drive_controls import TeachDriveControls


def build_teach_workspace(self):
    self.teach_workspace = QWidget(self.workspace_tabs)
    self.teach_workspace.setObjectName("teachWorkspace")
    teach_workspace_layout = QVBoxLayout(self.teach_workspace)
    teach_workspace_layout.setContentsMargins(0, 0, 0, 0)

    self.teach_splitter = QSplitter(Qt.Orientation.Vertical, self.teach_workspace)
    self.teach_splitter.setObjectName("teachWorkspaceSplitter")
    self.teach_splitter.setChildrenCollapsible(False)
    teach_workspace_layout.addWidget(self.teach_splitter, 1)

    teach_controls = QWidget(self.teach_splitter)
    teach_controls.setObjectName("teachControls")
    teach_content_layout = QVBoxLayout(teach_controls)
    teach_content_layout.setContentsMargins(12, 12, 12, 8)
    teach_content_layout.setSpacing(8)
    self.teach_splitter.addWidget(teach_controls)

    live_row = QHBoxLayout()
    live_row.setSpacing(12)
    self.teach_live_status = QLabel(translate("teach.live_disconnected", self.language), teach_controls)
    self.teach_live_status.setObjectName("teachLiveStatus")
    self.teach_live_status.setWordWrap(True)
    apply_role(self.teach_live_status, "section-title")
    self.teach_live_pose = QLabel(teach_controls)
    self.teach_live_pose.setObjectName("teachLivePoseValue")
    self.teach_live_pose.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    self.teach_live_pose.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    self.teach_live_pose.setMinimumWidth(360)
    apply_role(self.teach_live_pose, "value")
    live_row.addWidget(self.teach_live_status, 1)
    live_row.addWidget(self.teach_live_pose, 0, Qt.AlignmentFlag.AlignRight)
    teach_content_layout.addLayout(live_row)

    self.teach_capture_status = QLabel(translate("teach.wait_fresh", self.language), teach_controls)
    self.teach_capture_status.setObjectName("teachCaptureStatus")
    self.teach_capture_status.setWordWrap(True)

    name_row = QHBoxLayout()
    name_row.setSpacing(8)
    teach_point_name_label = self._label("teach.point_name_label", teach_controls)
    teach_point_name_label.setObjectName("teachPointNameLabel")
    self.teach_point_name = QLineEdit(teach_controls)
    self.teach_point_name.setObjectName("teachPointName")
    self._localize(self.teach_point_name, "setPlaceholderText", "teach.point_name")
    teach_point_name_label.setBuddy(self.teach_point_name)
    name_row.addWidget(teach_point_name_label)
    name_row.addWidget(self.teach_point_name, 1)

    self.capture_teach_button = QPushButton(translate("button.teach_capture", self.language), teach_controls)
    self.capture_teach_button.setObjectName("captureTeachPoint")
    self._localize(self.capture_teach_button, "setText", "button.teach_capture")
    self.capture_teach_button.setEnabled(False)
    self.capture_teach_button.clicked.connect(self._capture_live_pose)
    apply_role(self.capture_teach_button, "primary")
    name_row.addWidget(self.capture_teach_button)
    teach_content_layout.addLayout(name_row)

    self.clear_teach_capture_button = QPushButton(
        translate("button.teach_clear_capture", self.language), teach_controls
    )
    self.clear_teach_capture_button.setObjectName("clearTeachCaptureSelection")
    self._localize(self.clear_teach_capture_button, "setText", "button.teach_clear_capture")
    self.clear_teach_capture_button.clicked.connect(self._clear_captured_teach_point)

    self.save_teach_points_button = QPushButton(
        translate("button.teach_save_points", self.language), teach_controls
    )
    self.save_teach_points_button.setObjectName("saveTeachPoints")
    self._localize(self.save_teach_points_button, "setText", "button.teach_save_points")
    self.save_teach_points_button.clicked.connect(self.save_project)
    apply_role(self.save_teach_points_button, "secondary")

    self.insert_teach_move_button = QPushButton(translate("teach.insert_move", self.language), teach_controls)
    self.insert_teach_move_button.setObjectName("insertCapturedTeachMove")
    self._localize(self.insert_teach_move_button, "setText", "teach.insert_move")
    self.insert_teach_move_button.setEnabled(False)
    self.insert_teach_move_button.clicked.connect(self._insert_captured_teach_point_as_move)
    apply_role(self.insert_teach_move_button, "secondary")

    self.teach_insert_hint = self._label("teach.insert_hint", teach_controls)
    self.teach_insert_hint.setObjectName("teachInsertHint")
    self.teach_insert_hint.setWordWrap(True)
    self.teach_insert_hint.setVisible(False)
    self._localize(self.insert_teach_move_button, "setToolTip", "teach.insert_hint")

    self.teach_local_draft_note = self._label("teach.local_draft_note", teach_controls)
    self.teach_local_draft_note.setObjectName("teachLocalDraftNote")
    self.teach_local_draft_note.setWordWrap(True)
    apply_role(self.teach_local_draft_note, "secondary-text")

    self.teach_save_note = self._label("teach.save_note", teach_controls)
    self.teach_save_note.setObjectName("teachSaveNote")
    self.teach_save_note.setWordWrap(True)
    self.teach_save_note.setVisible(False)
    self._localize(self.save_teach_points_button, "setToolTip", "teach.save_note")

    action_row = QHBoxLayout()
    action_row.setSpacing(8)
    action_row.addWidget(self.clear_teach_capture_button)
    action_row.addWidget(self.save_teach_points_button)
    action_row.addWidget(self.insert_teach_move_button)
    action_row.addStretch(1)
    teach_content_layout.addLayout(action_row)
    teach_content_layout.addWidget(self.teach_capture_status)
    teach_content_layout.addWidget(self.teach_local_draft_note)

    self.teach_drive_controls = TeachDriveControls(parent=teach_controls, language=self.language)
    teach_content_layout.addWidget(self.teach_drive_controls)

    QWidget.setTabOrder(self.teach_point_name, self.capture_teach_button)
    QWidget.setTabOrder(self.capture_teach_button, self.clear_teach_capture_button)
    QWidget.setTabOrder(self.clear_teach_capture_button, self.save_teach_points_button)
    QWidget.setTabOrder(self.save_teach_points_button, self.insert_teach_move_button)

    teach_points_panel = QWidget(self.teach_splitter)
    teach_points_panel.setObjectName("teachPointsPanel")
    teach_points_layout = QVBoxLayout(teach_points_panel)
    teach_points_layout.setContentsMargins(12, 8, 12, 12)
    teach_points_layout.setSpacing(6)
    self.teach_points_title_label = QLabel(
        self._workspace_copy("teach.points_title"), teach_points_panel
    )
    self.teach_points_title_label.setObjectName("teachPointsTitle")
    apply_role(self.teach_points_title_label, "section-title")
    self.teach_points_summary_label = QLabel(teach_points_panel)
    self.teach_points_summary_label.setObjectName("teachPointsSummary")
    self.teach_points_summary_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    apply_role(self.teach_points_summary_label, "secondary-text")
    points_header = QHBoxLayout()
    points_header.addWidget(self.teach_points_title_label)
    points_header.addStretch(1)
    points_header.addWidget(self.teach_points_summary_label)
    self.delete_teach_point_button = QPushButton(
        translate("button.teach_delete_point", self.language), teach_points_panel
    )
    self.delete_teach_point_button.setObjectName("deleteTeachPoint")
    self._localize(self.delete_teach_point_button, "setText", "button.teach_delete_point")
    self.delete_teach_point_button.setEnabled(False)
    self.delete_teach_point_button.clicked.connect(self._delete_selected_teach_point)
    points_header.addWidget(self.delete_teach_point_button)
    teach_points_layout.addLayout(points_header)
    self.teach_points_group = teach_points_panel

    self.teach_points_table = QTableWidget(0, 5, teach_points_panel)
    self.teach_points_table.setObjectName("teachPointsTable")
    self.teach_points_table.setHorizontalHeaderLabels(self._teach_point_headers())
    self.teach_points_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    self.teach_points_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    self.teach_points_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    self.teach_points_table.itemSelectionChanged.connect(self._refresh_teach_delete_button)
    self.teach_points_table.setAlternatingRowColors(True)
    self.teach_points_table.verticalHeader().setVisible(False)
    self.teach_points_table.setMinimumWidth(0)
    header = self.teach_points_table.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column in range(1, 5):
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
    configure_table(self.teach_points_table)
    teach_points_layout.addWidget(self.teach_points_table, 1)

    self.teach_splitter.addWidget(teach_points_panel)
    self.teach_splitter.setStretchFactor(0, 0)
    self.teach_splitter.setStretchFactor(1, 1)
    self.teach_splitter.setSizes([210, 500])
    self.workspace_tabs.addTab(self.teach_workspace, self._workspace_copy("workspace_teach"))
    refresh_teach_workspace_state(self)


def _current_joint_counts(window) -> tuple[int, int, int] | None:
    document = getattr(window, "document", None)
    if not isinstance(document, dict):
        return None

    if execution_mode(document) in {"direct_psoc", "codesys"}:
        panel = getattr(window, "direct_psoc_panel", None)
        snapshot = getattr(panel, "_last_snapshot", None)
        counts = getattr(snapshot, "actual_counts", None)
    else:
        snapshot = getattr(window, "_latest_legacy_telemetry", None)
        axes = getattr(snapshot, "axes", None)
        counts = tuple(getattr(axis, "actual_counts", None) for axis in axes) if axes else None

    if (
        isinstance(counts, (list, tuple))
        and len(counts) == 3
        and all(type(value) is int for value in counts)
    ):
        return tuple(counts)
    return None


def refresh_teach_workspace_state(window) -> None:
    """Refresh joint feedback and saved-point status from current snapshots."""
    pose_label = getattr(window, "teach_live_pose", None)
    if pose_label is not None:
        document = getattr(window, "document", None)
        if isinstance(document, dict):
            counts = _current_joint_counts(window)
            source_status = None
            if counts is not None:
                mode = execution_mode(document)
                if mode in {"direct_psoc", "codesys"}:
                    panel = getattr(window, "direct_psoc_panel", None)
                    status_label = getattr(panel, "command_status_label", None)
                else:
                    telemetry = getattr(window, "legacy_telemetry_view", None)
                    status_label = getattr(telemetry, "status_label", None)
                    if getattr(telemetry, "_status_mode", None) == "connected":
                        status_label = None
                source_status = getattr(status_label, "text", lambda: "")()
                values = [f"{value:,}" for value in counts]
                unit = translate("settings.unit.counts", getattr(window, "language", "en"))
                pose_label.setText(
                    " · ".join(f"J{axis} {value} {unit}" for axis, value in enumerate(values, 1))
                )
                pose_label.setToolTip(source_status or "")

    summary = getattr(window, "teach_points_summary_label", None)
    if summary is None:
        return

    document = getattr(window, "document", None)
    points = document.get("points", []) if isinstance(document, dict) else []
    saved_by_id = getattr(window, "_saved_teach_points_by_id", {})
    if not isinstance(points, list):
        points = []
    if not isinstance(saved_by_id, dict):
        saved_by_id = {}

    saved_count = sum(
        1
        for point in points
        if isinstance(point, dict)
        and bool(point.get("id"))
        and str(point["id"]) in saved_by_id
        and saved_by_id[str(point["id"])] == point
    )
    unsaved_count = len(points) - saved_count
    language = getattr(window, "language", "en")
    saved_text = translate("teach.point.saved", language)
    unsaved_text = translate("teach.point.unsaved", language)
    summary.setText(
        f"{len(points)} · {saved_text} {saved_count} · "
        f"{unsaved_text} {unsaved_count}"
    )
    summary.setToolTip(summary.text())

    save_button = getattr(window, "save_teach_points_button", None)
    if save_button is not None:
        point_ids = {point.get("id") for point in points if isinstance(point, dict)}
        save_button.setEnabled(
            (unsaved_count > 0 or bool(saved_by_id.keys() - point_ids))
            and not getattr(window, "_sequence_document_locked", False)
        )
