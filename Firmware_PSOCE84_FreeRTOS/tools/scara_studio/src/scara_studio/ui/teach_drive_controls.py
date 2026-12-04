"""Small, parent-gated drive hold and release controls for the Teach workspace."""

from __future__ import annotations

from typing import ClassVar

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .industrial_theme import apply_role


class TeachDriveControls(QWidget):
    """Present explicit drive hold/release requests without owning controller I/O."""

    release_requested = Signal(int)
    hold_requested = Signal(int)
    selection_changed = Signal(int)

    ALL_AXES_MASK = 0x07
    RELEASE_CONFIRMATION_MS = 5000

    _COPY: ClassVar[dict[str, dict[str, str | tuple[str, str, str]]]] = {
        "en": {
            "title": "Drive hold / release",
            "release": "Release selected",
            "release_confirm": "Support the arm, then press Release selected again within 5 seconds.",
            "hold_selected": "Hold selected",
            "hold_all": "Hold ALL",
            "unavailable": "Drive command blocked. Check controller readiness.",
            "axes": ("J1", "J2", "J3"),
            "unknown": "Unknown",
        },
        "th": {
            "title": "ยึด / คลายไดรฟ์",
            "release": "คลายแกนที่เลือก",
            "release_confirm": "ประคองแขน แล้วกดคลายแกนที่เลือกอีกครั้งภายใน 5 วินาที",
            "hold_selected": "ยึดแกนที่เลือก",
            "hold_all": "ยึดทุกแกน",
            "unavailable": "คำสั่งไดรฟ์ถูกระงับ โปรดตรวจสอบความพร้อมของตัวควบคุม",
            "axes": ("J1", "J2", "J3"),
            "unknown": "ไม่ทราบ",
        },
    }

    def __init__(self, parent: QWidget | None = None, language: str = "en") -> None:
        super().__init__(parent)
        self.setObjectName("teachDriveControls")
        self._language = "th" if language == "th" else "en"
        self._selected_mask = 0x03
        self._can_release = False
        self._can_hold = False
        self._reason = ""
        self._axis_states: tuple[str, str, str] | None = None
        self._release_armed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("teachDriveControlsTitle")
        apply_role(self.title_label, "section-title")
        layout.addWidget(self.title_label)

        axes_layout = QGridLayout()
        axes_layout.setContentsMargins(0, 0, 0, 0)
        axes_layout.setHorizontalSpacing(12)
        axes_layout.setVerticalSpacing(2)
        self.axis_checkboxes: list[QCheckBox] = []
        self.axis_state_labels: list[QLabel] = []
        for axis in range(3):
            checkbox = QCheckBox(self)
            checkbox.setObjectName(f"teachDriveAxis{axis + 1}")
            checkbox.setChecked(axis < 2)
            checkbox.toggled.connect(self._selection_toggled)
            self.axis_checkboxes.append(checkbox)
            axes_layout.addWidget(checkbox, 0, axis)

            state = QLabel(str(self._copy()["unknown"]), self)
            state.setObjectName(f"teachDriveAxis{axis + 1}State")
            apply_role(state, "secondary-text")
            state.setWordWrap(True)
            self.axis_state_labels.append(state)
            axes_layout.addWidget(state, 1, axis)
        layout.addLayout(axes_layout)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.release_button = QPushButton(self)
        self.release_button.setObjectName("teachReleaseSelected")
        self.release_button.clicked.connect(self._release_clicked)
        apply_role(self.release_button, "secondary")
        actions.addWidget(self.release_button)

        self.hold_selected_button = QPushButton(self)
        self.hold_selected_button.setObjectName("teachHoldSelected")
        self.hold_selected_button.clicked.connect(self._hold_selected_clicked)
        apply_role(self.hold_selected_button, "secondary")
        actions.addWidget(self.hold_selected_button)

        self.hold_all_button = QPushButton(self)
        self.hold_all_button.setObjectName("teachHoldAll")
        self.hold_all_button.clicked.connect(self._hold_all_clicked)
        apply_role(self.hold_all_button, "primary")
        actions.addWidget(self.hold_all_button)
        layout.addLayout(actions)

        self.reason_label = QLabel(self)
        self.reason_label.setObjectName("teachDriveControllerReason")
        apply_role(self.reason_label, "secondary-text")
        self.reason_label.setWordWrap(True)
        layout.addWidget(self.reason_label)

        self._release_timer = QTimer(self)
        self._release_timer.setSingleShot(True)
        self._release_timer.setInterval(self.RELEASE_CONFIRMATION_MS)
        self._release_timer.timeout.connect(self._release_confirmation_expired)

        self._update_copy()
        self._update_state()

    @property
    def selected_mask(self) -> int:
        return self._selected_mask

    def set_language(self, language: str) -> None:
        self._language = "th" if language == "th" else "en"
        self._update_copy()
        self._update_state()

    def set_controller_state(
        self,
        *,
        can_release: bool,
        can_hold: bool,
        reason: str,
        axis_states: tuple[str, str, str],
    ) -> None:
        """Refresh displayed readiness and axis text without issuing commands."""
        if len(axis_states) != 3:
            raise ValueError("axis_states must contain exactly three entries")

        reason = str(reason)
        reason_changed = reason != self._reason
        self._can_release = bool(can_release)
        self._can_hold = bool(can_hold)
        self._reason = reason
        if not self._can_release or (self._release_armed and reason_changed):
            self._cancel_release_confirmation()

        self._axis_states = tuple(str(state) for state in axis_states)
        for label, state in zip(self.axis_state_labels, self._axis_states):
            label.setText(state)
        self._update_state()

    def _copy(self) -> dict[str, str | tuple[str, str, str]]:
        return self._COPY[self._language]

    def _update_copy(self) -> None:
        copy = self._copy()
        self.title_label.setText(str(copy["title"]))
        self.release_button.setText(str(copy["release"]))
        self.hold_selected_button.setText(str(copy["hold_selected"]))
        self.hold_all_button.setText(str(copy["hold_all"]))
        for axis, checkbox in enumerate(self.axis_checkboxes):
            checkbox.setText(copy["axes"][axis])
            checkbox.setAccessibleName(copy["axes"][axis])
        if self._axis_states is None:
            for label in self.axis_state_labels:
                label.setText(str(copy["unknown"]))

    def _selection_toggled(self, _checked: bool) -> None:
        mask = sum(1 << axis for axis, checkbox in enumerate(self.axis_checkboxes) if checkbox.isChecked())
        if mask == self._selected_mask:
            return
        self._selected_mask = mask
        self._cancel_release_confirmation()
        self._update_state()
        self.selection_changed.emit(mask)

    def _release_clicked(self) -> None:
        if not self._can_release or self._selected_mask == 0:
            self._cancel_release_confirmation()
            self._update_state()
            return

        if self._release_armed and self._release_timer.isActive() and self._release_timer.remainingTime() > 0:
            mask = self._selected_mask
            self._cancel_release_confirmation()
            self.release_requested.emit(mask)
            return

        self._release_armed = True
        self._release_timer.start(self.RELEASE_CONFIRMATION_MS)
        self._update_state()

    def _hold_selected_clicked(self) -> None:
        if not self._can_hold or self._selected_mask == 0:
            return
        mask = self._selected_mask
        self._cancel_release_confirmation()
        self._update_state()
        self.hold_requested.emit(mask)

    def _hold_all_clicked(self) -> None:
        if not self._can_hold:
            return
        self._cancel_release_confirmation()
        self._update_state()
        self.hold_requested.emit(self.ALL_AXES_MASK)

    def _cancel_release_confirmation(self) -> None:
        self._release_armed = False
        self._release_timer.stop()

    def _release_confirmation_expired(self) -> None:
        self._release_armed = False
        self._update_state()

    def _update_state(self) -> None:
        copy = self._copy()
        mask_selected = self._selected_mask != 0
        self.release_button.setEnabled(self._can_release and mask_selected)
        self.hold_selected_button.setEnabled(self._can_hold and mask_selected)
        self.hold_all_button.setEnabled(self._can_hold)
        self.reason_label.setText(
            self._reason
            or (str(copy["unavailable"]) if not (self._can_release and self._can_hold) else "")
        )
        if self._release_armed:
            self.release_button.setToolTip(str(copy["release_confirm"]))
            self.reason_label.setText(str(copy["release_confirm"]))
        else:
            self.release_button.setToolTip("")
