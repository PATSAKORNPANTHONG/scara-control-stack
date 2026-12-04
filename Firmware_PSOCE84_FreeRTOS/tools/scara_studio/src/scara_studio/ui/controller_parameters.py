"""Monitor-only controller parameter editor with a closed-by-default apply gate."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..live_monitor import LiveStatus
from ..parameters import SettingsCandidate, SettingsSnapshot
from ..protocol import (
    ActionPhase,
    CAP_RETAINED_SETTINGS,
    ProgramState,
    crc32_words,
)
from .industrial_theme import apply_role
from ..ui_text import translate

SETTINGS_MAX_STATUS_AGE_MS = 1500
LEGACY_MAX_STATUS_AGE_MS = 500
_QUIESCENT_STATES = {
    ProgramState.EMPTY,
    ProgramState.READY,
    ProgramState.DONE,
    ProgramState.ABORTED,
}
_QUIESCENT_ACTION_PHASES = {
    ActionPhase.IDLE,
    ActionPhase.SUCCESS,
    ActionPhase.FAILURE,
}


def is_valid_nonzero_even_generation(value: object) -> bool:
    """Return whether a local snapshot generation is a stable nonzero U32."""
    return type(value) is int and 2 <= value <= 0xFFFF_FFFE and not value & 1


class NonZeroDIntSpinBox(QSpinBox):
    """Signed DINT editor that preserves the range while skipping zero."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(-2_147_483_648, 2_147_483_647)
        self.setGroupSeparatorShown(True)
        super().setValue(1)

    def validate(self, text: str, position: int):
        state, normalized, new_position = super().validate(text, position)
        value, valid = self.locale().toInt(text)
        if valid and value == 0:
            return QValidator.State.Invalid, text, position
        return state, normalized, new_position

    def setValue(self, value: int) -> None:
        if int(value) == 0:
            value = -1 if self.value() < 0 else 1
        super().setValue(value)

    def stepBy(self, steps: int) -> None:
        value = self.value() + steps
        if value == 0:
            value = 1 if steps > 0 else -1
        super().setValue(value)


def settings_apply_blocker(
    status: LiveStatus | None,
    settings_snapshot: SettingsSnapshot | None,
    legacy_snapshot,
    now_monotonic_s: float,
    *,
    settings_transaction_active: bool = False,
) -> str | None:
    """Return a localized-message key for the first closed settings gate."""
    if settings_transaction_active:
        return "settings.gate.transaction_active"
    if bool(getattr(settings_snapshot, "prototype_read_only", False)):
        return "settings.gate.prototype_read_only"
    if status is None:
        return "settings.gate.control_missing"
    if not status.control.capabilities & CAP_RETAINED_SETTINGS:
        return "settings.gate.capability_missing"
    if settings_snapshot is None:
        return "settings.gate.settings_missing"
    if legacy_snapshot is None:
        return "settings.gate.legacy_missing"

    control = status.control
    runtime = status.runtime

    try:
        control_generation = control.snapshot_generation
        settings_generation = settings_snapshot.generation
        settings_received = settings_snapshot.received_monotonic_s
        status_transport_age = (now_monotonic_s - status.received_monotonic_s) * 1000.0
        status_generation_age = status.snapshot_age_ms(now_monotonic_s)
        settings_age = (
            (now_monotonic_s - settings_received) * 1000.0
            if settings_received is not None else math.inf
        )
        legacy_age = (now_monotonic_s - legacy_snapshot.received_monotonic_s) * 1000.0
        ages = (status_transport_age, status_generation_age, settings_age, legacy_age)
        if any(not math.isfinite(age) or age < 0 for age in ages):
            return "settings.gate.telemetry_stale"
        if status_transport_age > SETTINGS_MAX_STATUS_AGE_MS or status_generation_age > SETTINGS_MAX_STATUS_AGE_MS:
            return "settings.gate.telemetry_stale"
        if settings_age > SETTINGS_MAX_STATUS_AGE_MS:
            return "settings.gate.settings_stale"
        if legacy_age > LEGACY_MAX_STATUS_AGE_MS:
            return "settings.gate.legacy_stale"
    except (AttributeError, TypeError, ValueError, OverflowError):
        return "settings.gate.telemetry_stale"

    if (
        not settings_snapshot.is_control_runtime_coherent
        or not settings_snapshot.matches_live_identity(control, runtime)
        or not is_valid_nonzero_even_generation(control_generation)
        or not is_valid_nonzero_even_generation(runtime.generation)
        or not is_valid_nonzero_even_generation(settings_generation)
        or control.boot_id == 0
        or control.boot_id != runtime.boot_id
        or settings_snapshot.boot_id != control.boot_id
        or control.session_id != runtime.session_id
        or control.active_revision != runtime.program_revision
        or control.active_crc32 != runtime.image_crc32
        or control.calibration_fingerprint != runtime.calibration_fingerprint
        or control.tool_fingerprint != runtime.tool_fingerprint
        or control.calibration_fingerprint != crc32_words(settings_snapshot.parameters.calibration_words)
    ):
        return "settings.gate.snapshot_incoherent"

    if runtime.program_state not in {int(value) for value in _QUIESCENT_STATES}:
        return "settings.gate.program_busy"
    if runtime.action_phase not in {int(value) for value in _QUIESCENT_ACTION_PHASES}:
        return "settings.gate.action_busy"
    if control.command_owner != 0 or runtime.command_owner != 0:
        return "settings.gate.owner_active"
    if runtime.error != 0 or runtime.controller_fault_word != 0 or legacy_snapshot.fault_word != 0:
        return "settings.gate.fault_active"
    if control.result == 3:
        return "settings.gate.request_pending"
    if (
        control.session_id != 0
        or runtime.session_id != 0
        or control.lease_remaining_ms != 0
        or control.upload_state != 0
        or control.staging_upload_id != 0
        or control.next_chunk_index != 0
        or control.received_words != 0
    ):
        return "settings.gate.session_active"
    if legacy_snapshot.state not in (0, 3):
        return "settings.gate.legacy_busy"
    if legacy_snapshot.home_phase != 0:
        return "settings.gate.home_active"
    if legacy_snapshot.sequence != legacy_snapshot.accepted_sequence:
        return "settings.gate.legacy_command_pending"
    return None


_NUMERIC_FIELDS = (
    # key, group, kind, min, max, decimals
    ("link1_cm", "j1", "double", 0.001, 100.0, 4),
    ("motor_counts_per_rev", "j1", "double", 1.0, 10_000_000.0, 3),
    ("gear_j1", "j1", "double", 0.001, 1000.0, 6),
    ("zero_j1_count", "j1", "int", -2_147_483_648, 2_147_483_647, 0),
    ("j1_min_deg", "j1", "double", -360.0, 360.0, 3),
    ("j1_max_deg", "j1", "double", -360.0, 360.0, 3),
    ("j1_comp_reference_count", "j1", "int", -2_147_483_648, 2_147_483_647, 0),
    ("link2_cm", "j2", "double", 0.001, 100.0, 4),
    ("gear_j2", "j2", "double", 0.001, 1000.0, 6),
    ("zero_j2_count", "j2", "int", -2_147_483_648, 2_147_483_647, 0),
    ("j2_min_deg", "j2", "double", -360.0, 360.0, 3),
    ("j2_max_deg", "j2", "double", -360.0, 360.0, 3),
    ("j2_compensation_count", "j2", "int", -2_147_483_648, 2_147_483_647, 0),
    ("z_pitch_mm", "z", "double", 0.001, 1000.0, 3),
    ("z_gear", "z", "double", 0.001, 1000.0, 6),
    ("z_zero_count", "z", "int", -2_147_483_648, 2_147_483_647, 0),
    ("z_min_count", "z", "int", -2_147_483_648, 2_147_483_647, 0),
    ("z_max_count", "z", "int", -2_147_483_648, 2_147_483_647, 0),
    ("home_offset_0", "home", "int", -2_147_483_648, 2_147_483_647, 0),
    ("home_offset_1", "home", "int", -2_147_483_648, 2_147_483_647, 0),
    ("home_offset_2", "home", "int", -2_147_483_648, 2_147_483_647, 0),
    ("speed_rpm", "motion", "int", 1, 3000, 0),
    ("acceleration", "motion", "int", 1, 255, 0),
)

_FIELD_UNIT_KEYS = {
    "speed_rpm": "settings.unit.rpm",
    "link1_cm": "settings.unit.cm",
    "link2_cm": "settings.unit.cm",
    "motor_counts_per_rev": "settings.unit.counts_per_rev",
    "gear_j1": "settings.unit.ratio",
    "gear_j2": "settings.unit.ratio",
    "zero_j1_count": "settings.unit.counts",
    "zero_j2_count": "settings.unit.counts",
    "j1_min_deg": "settings.unit.deg",
    "j1_max_deg": "settings.unit.deg",
    "j1_comp_reference_count": "settings.unit.counts",
    "j2_min_deg": "settings.unit.deg",
    "j2_max_deg": "settings.unit.deg",
    "j2_compensation_count": "settings.unit.counts",
    "z_pitch_mm": "settings.unit.mm_per_rev",
    "z_gear": "settings.unit.ratio",
    "z_zero_count": "settings.unit.counts",
    "z_min_count": "settings.unit.counts",
    "z_max_count": "settings.unit.counts",
    "home_offset_0": "settings.unit.counts",
    "home_offset_1": "settings.unit.counts",
    "home_offset_2": "settings.unit.counts",
}


class ControllerParametersPage(QWidget):
    """Task-grouped forms over a PLC-bound local settings candidate."""

    read_requested = Signal()
    apply_requested = Signal(object)

    def __init__(self, parent=None, *, language: str = "en"):
        super().__init__(parent)
        self.language = language
        self.snapshot: SettingsSnapshot | None = None
        self.candidate: SettingsCandidate | None = None
        self._candidate_valid = False
        self._candidate_dirty = False
        self._candidate_stale = False
        self._prototype_read_only = False
        self._snapshot_current = False
        self._gate_open = False
        self._apply_gate_provider: Callable[[], str | None] | None = None
        self._field_controls: dict[str, QWidget] = {}
        self._field_labels: dict[str, QLabel] = {}
        self._field_unit_labels: dict[str, QLabel] = {}
        self._groups: dict[str, QGroupBox] = {}
        self._tab_pages: dict[str, QWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(4)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.read_button = QPushButton(self._t("settings.read"), self)
        self.read_button.setObjectName("readControllerSettings")
        self.read_button.setAccessibleName(self.read_button.text())
        self.read_button.clicked.connect(self.read_requested.emit)
        apply_role(self.read_button, "secondary")
        self.read_status_label = QLabel(self._t("settings.read_idle"), self)
        self.read_status_label.setObjectName("settingsReadStatus")
        self.read_status_label.setWordWrap(True)
        apply_role(self.read_status_label, "secondary-text")
        self.reset_button = QPushButton(self._t("settings.reset"), self)
        self.reset_button.setObjectName("resetControllerSettings")
        self.reset_button.setAccessibleName(self.reset_button.text())
        self.reset_button.setEnabled(False)
        self.reset_button.clicked.connect(self.reset_candidate)
        apply_role(self.reset_button, "secondary")
        actions.addWidget(self.read_button)
        actions.addWidget(self.reset_button)
        actions.addWidget(self.read_status_label, 1)
        actions.addStretch(1)
        root.addLayout(actions)

        self.snapshot_notice_label = QLabel(
            self._t("settings.prototype_read_only"), self
        )
        self.snapshot_notice_label.setObjectName("settingsSnapshotNotice")
        self.snapshot_notice_label.setWordWrap(True)
        apply_role(self.snapshot_notice_label, "secondary-text")
        self.snapshot_notice_label.setVisible(False)
        root.addWidget(self.snapshot_notice_label)

        self.snapshot_group = QGroupBox(self._t("settings.group_snapshot"), self)
        identity = QFormLayout(self.snapshot_group)
        self.snapshot_generation_label = QLabel(self._t("settings.snapshot_missing"), self.snapshot_group)
        self.snapshot_boot_label = QLabel("—", self.snapshot_group)
        self.snapshot_crc_label = QLabel("—", self.snapshot_group)
        self.snapshot_age_label = QLabel("—", self.snapshot_group)
        for name, label in (
            ("generation", self.snapshot_generation_label),
            ("boot", self.snapshot_boot_label),
            ("crc", self.snapshot_crc_label),
            ("age", self.snapshot_age_label),
        ):
            label.setObjectName(f"settingsSnapshot{name.title()}")
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identity.addRow(self._t("settings.snapshot_generation"), self.snapshot_generation_label)
        identity.addRow(self._t("settings.snapshot_boot"), self.snapshot_boot_label)
        identity.addRow(self._t("settings.snapshot_crc"), self.snapshot_crc_label)
        identity.addRow(self._t("settings.snapshot_age"), self.snapshot_age_label)
        root.addWidget(self.snapshot_group)

        self.candidate_state_label = QLabel(self._t("settings.candidate_waiting"), self)
        self.candidate_state_label.setObjectName("settingsCandidateState")
        self.candidate_state_label.setWordWrap(True)
        apply_role(self.candidate_state_label, "section-title")
        root.addWidget(self.candidate_state_label)

        self.settings_tabs = QTabWidget(self)
        self.settings_tabs.setObjectName("controllerParameterTabs")
        motion_page = QWidget(self.settings_tabs)
        motion_layout = QHBoxLayout(motion_page)
        motion_layout.setContentsMargins(4, 4, 4, 4)
        motion_layout.setSpacing(6)
        self._build_group(
            motion_layout,
            "motion",
            ("speed_rpm", "acceleration"),
            parent=motion_page,
        )
        self._tab_pages["motion"] = motion_page
        self.settings_tabs.addTab(motion_page, self._t("settings.group.motion"))

        calibration_page = QWidget(self.settings_tabs)
        calibration_layout = QHBoxLayout(calibration_page)
        calibration_layout.setContentsMargins(4, 4, 4, 4)
        calibration_layout.setSpacing(6)
        for key in ("j1", "j2", "z"):
            fields = tuple(row[0] for row in _NUMERIC_FIELDS if row[1] == key)
            if key == "j1":
                fields += ("j1_count_sign",)
            elif key == "j2":
                fields += ("j2_count_sign", "j2_comp_enabled")
            else:
                fields += ("z_count_sign",)
            self._build_group(
                calibration_layout,
                key,
                fields,
                parent=calibration_page,
            )
        self._tab_pages["j1"] = calibration_page
        self.settings_tabs.addTab(calibration_page, self._t("settings.group.j1"))

        home_page = QWidget(self.settings_tabs)
        home_layout = QHBoxLayout(home_page)
        home_layout.setContentsMargins(4, 4, 4, 4)
        home_layout.setSpacing(6)
        home_fields = tuple(row[0] for row in _NUMERIC_FIELDS if row[1] == "home")
        self._build_group(
            home_layout,
            "home",
            home_fields + ("synchronized_arrival",),
            parent=home_page,
        )
        self._tab_pages["home"] = home_page
        self.settings_tabs.addTab(home_page, self._t("settings.group.home"))
        root.addWidget(self.settings_tabs, 1)

        self.validation_label = QLabel("", self)
        self.validation_label.setObjectName("settingsValidation")
        self.validation_label.setWordWrap(True)
        apply_role(self.validation_label, "secondary-text")
        root.addWidget(self.validation_label)

        self.gate_reason_label = QLabel(self._t("settings.gate.control_missing"), self)
        self.gate_reason_label.setObjectName("settingsApplyGateReason")
        self.gate_reason_label.setWordWrap(True)
        apply_role(self.gate_reason_label, "secondary-text")
        root.addWidget(self.gate_reason_label)

        self.transaction_status_label = QLabel(self._t("settings.transaction.idle"), self)
        self.transaction_status_label.setObjectName("settingsTransactionStatus")
        self.transaction_status_label.setWordWrap(True)
        apply_role(self.transaction_status_label, "secondary-text")
        root.addWidget(self.transaction_status_label)

        self.apply_button = QPushButton(self._t("settings.apply"), self)
        self.apply_button.setObjectName("applyControllerSettings")
        self.apply_button.setAccessibleName(self.apply_button.text())
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._confirm_apply)
        apply_role(self.apply_button, "primary")
        root.addWidget(self.apply_button, 0, Qt.AlignmentFlag.AlignRight)

        self.set_language(language)
        self._set_form_enabled(False)

    def _t(self, key: str, **values) -> str:
        return translate(key, self.language).format(**values) if values else translate(key, self.language)

    def _build_group(
        self, parent_layout, key: str, fields: tuple[str, ...], *, parent: QWidget
    ) -> None:
        group = QGroupBox(self._t(f"settings.group.{key}"), parent)
        group.setObjectName(f"settingsGroup{key.title()}")
        form = QFormLayout(group)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(3)
        group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._groups[key] = group
        for field in fields:
            control = self._make_control(field, group)
            control.setObjectName(f"settings_{field}")
            control.setMinimumWidth(112)
            control.setMinimumHeight(28)
            label = QLabel(self._t(f"settings.field.{field}"), group)
            label.setBuddy(control)
            label.setObjectName(f"settingsLabel_{field}")
            self._field_labels[field] = label
            self._field_controls[field] = control
            unit_key = _FIELD_UNIT_KEYS.get(field)
            if unit_key is not None:
                value = QWidget(group)
                value_layout = QHBoxLayout(value)
                value_layout.setContentsMargins(0, 0, 0, 0)
                value_layout.setSpacing(6)
                value_layout.addWidget(control, 1)
                unit_label = QLabel(self._t(unit_key), value)
                unit_label.setObjectName(f"settingsUnit_{field}")
                unit_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                apply_role(unit_label, "secondary-text")
                self._field_unit_labels[field] = unit_label
                value_layout.addWidget(unit_label)
                form.addRow(label, value)
            else:
                form.addRow(label, control)
            if isinstance(control, QSpinBox):
                control.valueChanged.connect(self._candidate_edited)
            elif isinstance(control, QDoubleSpinBox):
                control.valueChanged.connect(self._candidate_edited)
            elif isinstance(control, QComboBox):
                control.currentIndexChanged.connect(self._candidate_edited)
            elif isinstance(control, QCheckBox):
                control.toggled.connect(self._candidate_edited)
        parent_layout.addWidget(group, 1)

    def _make_control(self, field: str, parent) -> QWidget:
        if field in ("j1_count_sign", "j2_count_sign", "z_count_sign"):
            combo = QComboBox(parent)
            combo.addItem(self._t("settings.sign_positive"), 1)
            combo.addItem(self._t("settings.sign_negative"), -1)
            return combo
        if field in ("j2_comp_enabled", "synchronized_arrival"):
            result = QCheckBox(self._t("settings.enabled"), parent)
            if field == "synchronized_arrival":
                result.setEnabled(False)
                result.setToolTip(self._t("settings.synchronized_arrival_preserved"))
            return result
        if field == "speed_rpm":
            result = QSpinBox(parent)
            result.setRange(1, 3000)
            return result
        if field == "acceleration":
            result = QSpinBox(parent)
            result.setRange(1, 255)
            return result
        if field == "j1_comp_reference_count":
            return NonZeroDIntSpinBox(parent)
        if field.startswith("home_offset_"):
            result = QSpinBox(parent)
            result.setRange(-2_147_483_648, 2_147_483_647)
            result.setGroupSeparatorShown(True)
            return result
        spec = next((row for row in _NUMERIC_FIELDS if row[0] == field), None)
        if spec is None:
            raise KeyError(field)
        _, _, kind, minimum, maximum, decimals = spec
        if kind == "int":
            result = QSpinBox(parent)
            result.setRange(int(minimum), int(maximum))
            result.setGroupSeparatorShown(True)
            return result
        result = QDoubleSpinBox(parent)
        result.setRange(minimum, maximum)
        result.setDecimals(decimals)
        result.setSingleStep(0.1 if decimals <= 3 else 0.001)
        result.setGroupSeparatorShown(True)
        return result

    def _set_form_enabled(self, enabled: bool) -> None:
        for field, control in self._field_controls.items():
            control.setEnabled(
                enabled
                and self._snapshot_current
                and not self._prototype_read_only
                and field != "synchronized_arrival"
            )

    def set_language(self, language: str) -> None:
        if language not in ("en", "th"):
            return
        self.language = language
        if not hasattr(self, "read_button"):
            return
        self.read_button.setText(self._t("settings.read"))
        self.read_button.setAccessibleName(self.read_button.text())
        if hasattr(self, "read_status_label"):
            self.read_status_label.setText(self._t(getattr(self, "_read_status_key", "settings.read_idle")))
        self.reset_button.setText(self._t("settings.reset"))
        self.reset_button.setAccessibleName(self.reset_button.text())
        self.snapshot_group.setTitle(self._t("settings.group_snapshot"))
        self.snapshot_notice_label.setText(self._t("settings.prototype_read_only"))
        for key, page in self._tab_pages.items():
            self.settings_tabs.setTabText(
                self.settings_tabs.indexOf(page),
                self._t(f"settings.group.{key}"),
            )
        for row, key in enumerate(("generation", "boot", "crc", "age")):
            label = self.snapshot_group.layout().labelForField(
                (self.snapshot_generation_label, self.snapshot_boot_label, self.snapshot_crc_label, self.snapshot_age_label)[row]
            )
            if label is not None:
                label.setText(self._t(f"settings.snapshot_{key}"))
        for key, group in self._groups.items():
            group.setTitle(self._t(f"settings.group.{key}"))
        for field, label in self._field_labels.items():
            label.setText(self._t(f"settings.field.{field}"))
        for field, label in self._field_unit_labels.items():
            label.setText(self._t(_FIELD_UNIT_KEYS[field]))
        for field, control in self._field_controls.items():
            if isinstance(control, QCheckBox):
                control.setText(self._t("settings.enabled"))
                if field == "synchronized_arrival":
                    control.setToolTip(self._t("settings.synchronized_arrival_preserved"))
            elif isinstance(control, QComboBox):
                control.setItemText(0, self._t("settings.sign_positive"))
                control.setItemText(1, self._t("settings.sign_negative"))
        self.apply_button.setText(self._t("settings.apply"))
        self.apply_button.setAccessibleName(self.apply_button.text())
        if hasattr(self, "transaction_status_label"):
            key, detail = getattr(self, "_transaction_status", ("settings.transaction.idle", None))
            self.set_transaction_status(key, detail)
        if self.snapshot is None:
            self.snapshot_generation_label.setText(self._t("settings.snapshot_missing"))
        self._refresh_snapshot_presentation()
        self._refresh_candidate_state()
        if self._gate_reason_key is None:
            self.set_apply_gate(None)
        else:
            self.gate_reason_label.setText(self._t(self._gate_reason_key))

    @property
    def _gate_reason_key(self) -> str:
        return getattr(self, "_reason_key", "settings.gate.control_missing")

    def set_snapshot(self, snapshot: SettingsSnapshot, *, force_rebase: bool = False) -> None:
        if not isinstance(snapshot, SettingsSnapshot):
            raise TypeError("snapshot must be a validated SettingsSnapshot")
        prior = self.snapshot
        had_dirty_candidate = self._candidate_dirty
        self.snapshot = snapshot
        self._snapshot_current = True
        self._prototype_read_only = bool(snapshot.prototype_read_only)
        self.snapshot_notice_label.setVisible(self._prototype_read_only)
        unavailable_identity = self._t("settings.prototype_identity_unavailable")
        self.snapshot_generation_label.setText(str(snapshot.generation))
        self.snapshot_boot_label.setText(
            unavailable_identity if self._prototype_read_only else f"0x{snapshot.boot_id:08X}"
        )
        self.snapshot_crc_label.setText(f"0x{snapshot.settings_crc32:08X}")
        age = "—"
        if snapshot.received_monotonic_s is not None:
            age = self._t("settings.age_ms", age=max(0, int((time.monotonic() - snapshot.received_monotonic_s) * 1000)))
        self.snapshot_age_label.setText(age)
        if self._prototype_read_only or force_rebase or not had_dirty_candidate or prior is None:
            self._load_controls(snapshot.parameters)
            self.candidate = snapshot.parameters
            self._candidate_dirty = False
            self._candidate_stale = False
            self._candidate_valid = True
        elif prior.settings_crc32 != snapshot.settings_crc32 or prior.boot_id != snapshot.boot_id:
            self._candidate_stale = True
        self._set_form_enabled(not self._prototype_read_only)
        if self._candidate_stale:
            self._set_form_enabled(False)
        self._refresh_snapshot_presentation()
        self._refresh_candidate_state()

    def invalidate_snapshot(self) -> None:
        """Keep displayed values as clearly marked last-known data after a failed read."""
        if self.snapshot is None:
            return
        self._snapshot_current = False
        self._set_form_enabled(False)
        self._refresh_snapshot_presentation()
        self.set_apply_gate("settings.gate.snapshot_invalidated")

    def _refresh_snapshot_presentation(self) -> None:
        if self.snapshot is None:
            self.snapshot_notice_label.setVisible(False)
            self.snapshot_group.setTitle(self._t("settings.group_snapshot"))
            return
        age_label = self.snapshot_group.layout().labelForField(self.snapshot_age_label)
        if not self._snapshot_current:
            unavailable = self._t("settings.snapshot_identity_stale")
            self.snapshot_notice_label.setText(self._t("settings.snapshot_last_known_stale"))
            self.snapshot_notice_label.setVisible(True)
            self.snapshot_group.setTitle(self._t("settings.group_snapshot_stale"))
            self.snapshot_generation_label.setText(unavailable)
            self.snapshot_boot_label.setText(unavailable)
            self.snapshot_crc_label.setText(unavailable)
            if age_label is not None:
                age_label.setText(self._t("settings.snapshot_age_last_received"))
            return

        self.snapshot_group.setTitle(self._t("settings.group_snapshot"))
        if age_label is not None:
            age_label.setText(self._t("settings.snapshot_age"))
        if self._prototype_read_only:
            self.snapshot_notice_label.setText(self._t("settings.prototype_read_only"))
            self.snapshot_notice_label.setVisible(True)
            self.snapshot_boot_label.setText(
                self._t("settings.prototype_identity_unavailable")
            )
        else:
            self.snapshot_notice_label.setVisible(False)

    def refresh_snapshot_age(self, now_monotonic_s: float | None = None) -> None:
        if self.snapshot is None or self.snapshot.received_monotonic_s is None:
            self.snapshot_age_label.setText("—")
            return
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        age = (now - self.snapshot.received_monotonic_s) * 1000.0
        if not math.isfinite(age) or age < 0:
            self.snapshot_age_label.setText(self._t("settings.snapshot_age_unavailable"))
        else:
            self.snapshot_age_label.setText(self._t("settings.age_ms", age=int(age)))

    def reset_candidate(self) -> None:
        if self.snapshot is None or not self._snapshot_current or self._prototype_read_only:
            return
        self._load_controls(self.snapshot.parameters)
        self.candidate = self.snapshot.parameters
        self._candidate_valid = True
        self._candidate_dirty = False
        self._candidate_stale = False
        self._set_form_enabled(True)
        self.validation_label.clear()
        self._refresh_candidate_state()

    def set_apply_gate(self, reason_key: str | None) -> None:
        if self.snapshot is not None and not self._snapshot_current:
            reason_key = "settings.gate.snapshot_invalidated"
        elif self._prototype_read_only:
            reason_key = "settings.gate.prototype_read_only"
        self._reason_key = reason_key
        self._gate_open = reason_key is None
        if reason_key is None:
            self.gate_reason_label.setText(self._t("settings.gate.open"))
        else:
            self.gate_reason_label.setText(self._t(reason_key))
        self._refresh_candidate_state()

    def set_apply_gate_provider(self, provider: Callable[[], str | None]) -> None:
        if not callable(provider):
            raise TypeError("Apply gate provider must be callable")
        self._apply_gate_provider = provider

    def set_read_status(self, key: str, detail: str | None = None) -> None:
        self._read_status_key = key
        self.read_status_label.setText(self._t(key, detail=detail) if detail is not None else self._t(key))

    def set_read_pending(self, pending: bool) -> None:
        self.read_button.setEnabled(not pending)

    def set_transaction_status(self, key: str, detail: str | None = None) -> None:
        self._transaction_status = (key, detail)
        text = self._t(key, detail=detail) if detail is not None else self._t(key)
        self.transaction_status_label.setText(text)

    def _load_controls(self, candidate: SettingsCandidate) -> None:
        values: dict[str, object] = dict(candidate.calibration)
        offsets = tuple(values.pop("home_offset_counts"))
        values.update({f"home_offset_{index}": value for index, value in enumerate(offsets)})
        values["speed_rpm"] = candidate.speed_rpm
        values["acceleration"] = candidate.acceleration
        for key, value in values.items():
            control = self._field_controls.get(key)
            if control is None:
                continue
            control.blockSignals(True)
            if isinstance(control, QComboBox):
                index = control.findData(value)
                control.setCurrentIndex(index if index >= 0 else 0)
            elif isinstance(control, QCheckBox):
                control.setChecked(bool(value))
            elif isinstance(control, (QSpinBox, QDoubleSpinBox)):
                control.setValue(float(value) if isinstance(control, QDoubleSpinBox) else int(value))
            control.blockSignals(False)

    def _candidate_edited(self, *_args) -> None:
        if self.snapshot is None or not self._snapshot_current or self._prototype_read_only:
            return
        calibration: dict[str, object] = dict(self.snapshot.parameters.calibration)
        calibration["home_offset_counts"] = [
            self._field_controls[f"home_offset_{index}"].value() for index in range(3)
        ]
        for key in ("j1_count_sign", "j2_count_sign", "z_count_sign"):
            calibration[key] = self._field_controls[key].currentData()
        for key in ("j2_comp_enabled", "synchronized_arrival"):
            calibration[key] = self._field_controls[key].isChecked()
        for row in _NUMERIC_FIELDS:
            key, group, _kind, *_rest = row
            if group in ("motion", "home"):
                continue
            calibration[key] = self._field_controls[key].value()
        try:
            candidate = SettingsCandidate.from_snapshot(
                self.snapshot,
                calibration=calibration,
                speed_rpm=self._field_controls["speed_rpm"].value(),
                acceleration=self._field_controls["acceleration"].value(),
            )
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            self.candidate = None
            self._candidate_valid = False
            self._candidate_dirty = True
            self.validation_label.setText(self._t("settings.validation_error", detail=str(exc)))
        else:
            self.candidate = candidate
            self._candidate_valid = True
            self._candidate_dirty = candidate.to_words() != self.snapshot.parameters.to_words()
            self.validation_label.clear()
        self._refresh_candidate_state()

    def _refresh_candidate_state(self) -> None:
        if self.snapshot is None:
            self.candidate_state_label.setText(self._t("settings.candidate_waiting"))
        elif not self._snapshot_current:
            self.candidate_state_label.setText(self._t("settings.candidate_snapshot_stale"))
        elif self._prototype_read_only:
            self.candidate_state_label.setText(self._t("settings.prototype_values_read_only"))
        elif self._candidate_stale:
            self.candidate_state_label.setText(self._t("settings.candidate_stale"))
        elif self._candidate_dirty:
            self.candidate_state_label.setText(self._t("settings.candidate_dirty"))
        else:
            self.candidate_state_label.setText(self._t("settings.candidate_clean"))
        self.reset_button.setEnabled(
            self.snapshot is not None
            and self._snapshot_current
            and not self._prototype_read_only
            and (self._candidate_dirty or self._candidate_stale)
        )
        can_apply = bool(
            self._gate_open
            and self._snapshot_current
            and not self._prototype_read_only
            and self.snapshot is not None
            and self.candidate is not None
            and self._candidate_valid
            and self._candidate_dirty
            and not self._candidate_stale
            and self.candidate.calibration.get("j1_comp_reference_count") != 0
        )
        self.apply_button.setEnabled(can_apply)
        self.apply_button.setToolTip(self.gate_reason_label.text())

    def _changed_fields(self) -> list[str]:
        if self.snapshot is None or self.candidate is None:
            return []
        base = self.snapshot.parameters
        changed = []
        for key in dict(base.calibration):
            before, after = base.calibration[key], self.candidate.calibration[key]
            if key == "home_offset_counts":
                for index, (old_offset, new_offset) in enumerate(zip(before, after)):
                    if old_offset != new_offset:
                        changed.append(
                            f"{self._t(f'settings.field.home_offset_{index}')}: "
                            f"{old_offset} → {new_offset}"
                        )
                continue
            differs = tuple(before) != tuple(after) if isinstance(before, (tuple, list)) else before != after
            if differs:
                changed.append(f"{self._t(f'settings.field.{key}')}: {before} → {after}")
        if base.speed_rpm != self.candidate.speed_rpm:
            changed.append(f"{self._t('settings.field.speed_rpm')}: {base.speed_rpm} → {self.candidate.speed_rpm}")
        if base.acceleration != self.candidate.acceleration:
            changed.append(f"{self._t('settings.field.acceleration')}: {base.acceleration} → {self.candidate.acceleration}")
        return changed

    def _confirm_apply(self) -> None:
        # A closed gate never shows a confirmation dialog and cannot emit a candidate.
        if not self._snapshot_current or self._prototype_read_only:
            return
        if self._apply_gate_provider is not None:
            self.set_apply_gate(self._apply_gate_provider())
        if not self.apply_button.isEnabled() or self.candidate is None or self.snapshot is None:
            return
        changed = self._changed_fields()
        if not changed:
            return
        message = (
            f"{self._t('settings.confirm_scope')}\n\n"
            f"{self._t('settings.confirm_fingerprint', base=f'{self.candidate.base_settings_crc32:08X}', current=f'{self.snapshot.settings_crc32:08X}')}\n\n"
            + "\n".join(changed)
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(self._t("settings.confirm_title"))
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Apply)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        apply_button = box.button(QMessageBox.StandardButton.Apply)
        if apply_button is not None:
            apply_button.setText(self._t("settings.apply"))
        if box.exec() != QMessageBox.StandardButton.Apply:
            return
        # The coordinator and worker repeat the gate before publishing a write.
        if self._apply_gate_provider is not None:
            reason = self._apply_gate_provider()
            self.set_apply_gate(reason)
            if reason is not None:
                return
        self.apply_requested.emit(self.candidate)
