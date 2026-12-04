"""Compact, passive status display for sequence execution."""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from numbers import Integral
from numbers import Real

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QToolButton, QVBoxLayout, QWidget

from scara_studio.ui.industrial_theme import COLORS, apply_role


_TEXT = {
    "en": {
        "mode": "Mode",
        "state": "State",
        "block": "Block / occurrence",
        "progress": "Progress",
        "message": "Message",
        "details": "Details",
        "hide_details": "Hide details",
        "unavailable": "Unavailable",
        "stop": "STOP ALL",
        "no_status": "No execution status received.",
        "idle": "Idle",
        "simulation": "Simulation",
        "pending": "Pending",
        "accepted": "Command accepted",
        "running": "Running",
        "completed": "Completed",
        "unresolved": "Outcome unresolved",
        "fault": "Fault",
        "unknown": "Unknown",
        "occurrence": "Occurrence",
    },
    "th": {
        "mode": "โหมด",
        "state": "สถานะ",
        "block": "บล็อก / ครั้งที่",
        "progress": "ความคืบหน้า",
        "message": "ข้อความ",
        "details": "รายละเอียด",
        "hide_details": "ซ่อนรายละเอียด",
        "unavailable": "ไม่มีข้อมูล",
        "stop": "หยุดทั้งหมด",
        "no_status": "ยังไม่ได้รับสถานะการทำงาน",
        "idle": "ว่าง",
        "simulation": "จำลอง",
        "pending": "รอดำเนินการ",
        "accepted": "ยอมรับคำสั่งแล้ว",
        "running": "กำลังทำงาน",
        "completed": "เสร็จสิ้น",
        "unresolved": "ยังไม่ทราบผล",
        "fault": "ขัดข้อง",
        "unknown": "ไม่ทราบสถานะ",
        "occurrence": "ครั้งที่",
    },
}

_IDLE_STATES = {"idle", "ready"}
_TERMINAL_STATES = {
    "complete", "completed", "done", "success", "succeeded", "stopped",
    "cancelled", "canceled", "aborted",
}
_FAULT_STATES = {"fault", "error", "failed", "failure"}
_RUNNING_STATES = {"running", "executing", "in_progress"}
_ACCEPTED_STATES = {
    "accepted", "command_accepted", "ack", "acked", "acknowledged",
    "ack_received", "publication_accepted", "publish_acknowledged",
}
_PENDING_STATES = {
    "pending", "queued", "published", "publication_pending", "command_published",
    "ack_pending", "waiting_for_ack", "waiting_for_publish", "awaiting_ack",
}
_SIMULATION_STATES = {"simulation", "simulation_only", "simulated", "sim"}


def _field(status, key):
    if isinstance(status, Mapping):
        return status.get(key)
    return getattr(status, key, None)


def _display_value(value) -> str | None:
    if value is None:
        return None
    if hasattr(value, "value"):
        value = value.value
    text = str(value).strip()
    return text or None


def _state_key(value: str) -> str:
    return value.casefold().replace("-", "_").replace(" ", "_")


class ExecutionStatusPanel(QWidget):
    """Show sequence status and emit a parent-owned STOP ALL request."""

    stop_requested = Signal()

    def __init__(self, language: str = "en", parent=None):
        super().__init__(parent)
        self.language = language if language in _TEXT else "en"
        self._text = _TEXT[self.language]

        self.mode_label = QLabel()
        self.state_label = QLabel()
        self.state_label.setObjectName("executionStatusState")
        self.state_label.setMinimumHeight(28)
        self.block_label = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setAccessibleName(self._text["progress"])
        self.message_label = QLabel()
        self.message_label.setWordWrap(True)

        status_row = QHBoxLayout()
        status_row.addWidget(self.mode_label, 1)
        status_row.addWidget(self.state_label, 1)
        self.details_button = QToolButton()
        self.details_button.setText(self._text["details"])
        self.details_button.setAccessibleName(self._text["details"])
        self.details_button.setCheckable(True)
        self.details_button.toggled.connect(self._set_details_expanded)
        status_row.addWidget(self.details_button)

        self.stop_button = QPushButton(self._text["stop"])
        self.stop_button.setObjectName("executionStopButton")
        self.stop_button.setAccessibleName(self._text["stop"])
        self.stop_button.setAccessibleDescription(self._text["stop"])
        self.stop_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        apply_role(self.stop_button, "stop")
        self.stop_button.clicked.connect(self.stop_requested.emit)
        status_row.addWidget(self.stop_button)

        progress_row = QHBoxLayout()
        progress_row.addWidget(self.block_label, 1)
        progress_row.addWidget(self.progress_bar, 2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(status_row)
        layout.addLayout(progress_row)
        layout.addWidget(self.message_label)
        self.message_label.hide()
        self.set_status(None)

    def _set_details_expanded(self, expanded: bool):
        self.message_label.setVisible(expanded)
        label = self._text["hide_details"] if expanded else self._text["details"]
        self.details_button.setText(label)
        self.details_button.setAccessibleDescription(label)

    def set_status(self, status):
        """Render a status mapping/object without deriving controller state."""
        t = self._text
        if status is None:
            self.mode_label.setText(f"{t['mode']}: {t['unavailable']}")
            self.state_label.setText(f"{t['state']}: {t['idle']}")
            self.block_label.setText(f"{t['block']}: {t['unavailable']}")
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat(f"{t['progress']}: {t['unavailable']}")
            self.message_label.setText(t["no_status"])
            self._set_tone("idle")
            self.stop_button.setEnabled(False)
            return

        mode = _display_value(_field(status, "mode"))
        raw_state = _display_value(_field(status, "state"))
        mode_key = _state_key(mode) if mode else ""
        state_key = _state_key(raw_state) if raw_state else ""
        if mode_key in _SIMULATION_STATES:
            mode_text = t["simulation"]
        else:
            mode_text = mode or t["unavailable"]
        self.mode_label.setText(f"{t['mode']}: {mode_text}")

        state_text, tone = self._state_presentation(state_key, raw_state)
        self.state_label.setText(f"{t['state']}: {state_text}")
        self._set_tone(tone)
        stop_enabled = _field(status, "stop_enabled")
        if isinstance(stop_enabled, bool):
            self.stop_button.setEnabled(stop_enabled)
        else:
            self.stop_button.setEnabled(state_key not in _IDLE_STATES | _TERMINAL_STATES)

        block = _display_value(_field(status, "current_block_id"))
        occurrence = _display_value(_field(status, "current_occurrence"))
        block_text = block or t["unavailable"]
        if occurrence:
            block_text += f" · {t['occurrence']}: {occurrence}"
        elif block:
            block_text += f" · {t['occurrence']}: {t['unavailable']}"
        self.block_label.setText(f"{t['block']}: {block_text}")

        completed = _field(status, "completed_blocks")
        total = _field(status, "total_blocks")
        progress_value = _field(status, "progress_value")
        progress_label = _display_value(_field(status, "progress_label")) or t["progress"]
        if progress_value is not None:
            valid_fraction = (
                isinstance(progress_value, Real)
                and not isinstance(progress_value, bool)
                and 0 <= progress_value <= 1
                and isfinite(float(progress_value))
            )
            if valid_fraction:
                percent = round(float(progress_value) * 100)
                self.progress_bar.setValue(percent)
                self.progress_bar.setFormat(f"{progress_label}: {percent}%")
            else:
                self.progress_bar.setValue(0)
                self.progress_bar.setFormat(f"{progress_label}: {t['unavailable']}")
        elif (
            isinstance(completed, Integral) and not isinstance(completed, bool)
            and isinstance(total, Integral) and not isinstance(total, bool)
            and completed >= 0 and total > 0
        ):
            completed = int(completed)
            total = int(total)
            self.progress_bar.setValue(round(min(completed, total) * 100 / total))
            self.progress_bar.setFormat(f"{t['progress']}: {completed}/{total}")
        else:
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat(f"{progress_label}: {t['unavailable']}")

        message = _display_value(_field(status, "message"))
        self.message_label.setText(message or t["unavailable"])

    def _state_presentation(self, state_key: str, raw_state: str | None) -> tuple[str, str]:
        t = self._text
        if not state_key:
            return t["unknown"], "unknown"
        if state_key in _SIMULATION_STATES:
            return t["simulation"], "simulation"
        if state_key in _IDLE_STATES:
            return t["idle"], "idle"
        if state_key in _FAULT_STATES or "fault" in state_key or "error" in state_key:
            return t["fault"], "fault"
        if state_key in _RUNNING_STATES:
            return t["running"], "running"
        if state_key == "unresolved":
            return t["unresolved"], "fault"
        if state_key in _ACCEPTED_STATES or (
            "ack" in state_key and any(word in state_key for word in ("accepted", "received", "acknowledged"))
        ):
            return t["accepted"], "accepted"
        if state_key in _PENDING_STATES or any(
            word in state_key for word in ("pending", "publish", "awaiting", "waiting")
        ):
            return t["pending"], "pending"
        if state_key in _TERMINAL_STATES:
            return t["completed"], "completed"
        return f"{t['unknown']} · {raw_state}", "unknown"

    def _set_tone(self, tone: str):
        self.setProperty("statusTone", tone)
        colors = {
            "idle": (COLORS["text"], "#E7EAED", COLORS["border"]),
            "simulation": ("#1849A9", "#EFF8FF", "#84CAFF"),
            "pending": ("#93370D", "#FFFAEB", "#FEC84B"),
            "accepted": ("#7A2E0E", "#FEF0C7", "#F79009"),
            "running": (COLORS["text"], COLORS["running"], COLORS["accent"]),
            "completed": ("#175CD3", "#EFF8FF", "#84CAFF"),
            "fault": (COLORS["fault"], "#FEF3F2", COLORS["fault"]),
            "unknown": ("#7A2E0E", "#FFFAEB", "#FEC84B"),
        }
        foreground, background, accent = colors[tone]
        self.state_label.setProperty("statusTone", tone)
        self.state_label.setStyleSheet(
            f"QLabel {{ color: {foreground}; background-color: {background}; "
            f"font-weight: 600; border: 1px solid {COLORS['border']}; "
            f"border-left: 4px solid {accent}; border-radius: 2px; padding: 2px 8px; }}"
        )
