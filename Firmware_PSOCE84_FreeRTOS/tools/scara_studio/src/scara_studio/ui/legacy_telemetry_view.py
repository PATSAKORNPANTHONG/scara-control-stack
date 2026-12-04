"""Read-only legacy HMI status, I/O, and trend views."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..legacy_telemetry import ChannelQuality, LegacyTelemetrySnapshot
from .industrial_theme import COLORS as THEME_COLORS, apply_role, configure_table
from ..ui_text import translate

TREND_HISTORY_SECONDS = 120
TREND_MAX_SAMPLE_RATE_HZ = 25
TREND_SAMPLE_CAPACITY = TREND_HISTORY_SECONDS * TREND_MAX_SAMPLE_RATE_HZ
TREND_REPAINT_INTERVAL_MS = 50


def _quality_text(quality: ChannelQuality, language: str = "en") -> str:
    if not quality.available:
        return translate("telemetry.quality.unavailable", language)
    flags = [translate("telemetry.quality.valid" if quality.valid else "telemetry.quality.invalid", language)]
    if quality.over_range:
        flags.append(translate("telemetry.quality.over_range", language))
    flags.append(translate(
        "telemetry.quality.calibrated" if quality.calibrated else "telemetry.quality.uncalibrated",
        language,
    ))
    if quality.stale:
        flags.append(translate("telemetry.quality.stale", language))
    return " / ".join(flags)


def _table(headers: tuple[str, ...], rows: int) -> QTableWidget:
    table = QTableWidget(rows, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.horizontalHeader().setStretchLastSection(True)
    configure_table(table)
    return table


def _set_row(table: QTableWidget, row: int, values: tuple[object, ...]) -> None:
    for column, value in enumerate(values):
        table.setItem(row, column, QTableWidgetItem(str(value)))


@dataclass(frozen=True)
class _TrendSample:
    timestamp: float
    positions: tuple[int, int, int]
    speeds: tuple[int, int, int]
    currents_ma: tuple[float | None, float | None, float | None]


class TelemetryTrendPlot(QWidget):
    """Compact trend plot; each signal is normalized independently per axis."""

    COLORS = (THEME_COLORS["good"], THEME_COLORS["warning"], THEME_COLORS["accent"])

    def __init__(self, parent=None, *, language: str = "en"):
        super().__init__(parent)
        self.language = language
        self._samples: deque[_TrendSample] = deque(maxlen=TREND_SAMPLE_CAPACITY)
        self._telemetry_repaint_pending = False
        self._telemetry_repaint_timer = QTimer(self)
        self._telemetry_repaint_timer.setSingleShot(True)
        self._telemetry_repaint_timer.setInterval(TREND_REPAINT_INTERVAL_MS)
        self._telemetry_repaint_timer.timeout.connect(self._flush_telemetry_repaint)
        self.setMinimumHeight(230)

    def set_language(self, language: str) -> None:
        self.language = language
        self.update()

    @property
    def sample_count(self) -> int:
        return len(self._samples)

    def clear(self) -> None:
        self._samples.clear()
        self._telemetry_repaint_pending = False
        self._telemetry_repaint_timer.stop()
        self.update()

    def add_snapshot(self, snapshot: LegacyTelemetrySnapshot) -> None:
        currents = tuple(
            item.current_ma
            if item.quality.available and item.quality.valid and item.quality.calibrated
            and not item.quality.over_range and not item.quality.stale
            and item.quality.sample_age_ms is not None and item.quality.sample_age_ms < 500
            and item.conversion_mask & 0x0008 and not item.conversion_mask & 0x0004
            else None
            for item in snapshot.ina
        )
        self._samples.append(_TrendSample(
            snapshot.received_monotonic_s,
            tuple(axis.actual_counts for axis in snapshot.axes),
            tuple(axis.speed_rpm for axis in snapshot.axes),
            currents,
        ))
        self._telemetry_repaint_pending = True
        if not self._telemetry_repaint_timer.isActive():
            self._telemetry_repaint_timer.start()

    def _flush_telemetry_repaint(self) -> None:
        if not self._telemetry_repaint_pending:
            return
        self._telemetry_repaint_pending = False
        self._telemetry_repaint_timer.stop()
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(THEME_COLORS["surface"]))
        if not self._samples:
            painter.setPen(QColor(THEME_COLORS["secondary_text"]))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter,
                translate("telemetry.trend.empty", self.language),
            )
            return

        row_height = max(1, self.height() // 3)
        visible = tuple(self._samples)
        for axis in range(3):
            top = axis * row_height
            bottom = min(self.height() - 8, top + row_height - 15)
            left, right = 72, max(73, self.width() - 18)
            if bottom <= top + 24:
                continue
            painter.setPen(QPen(QColor(THEME_COLORS["border"]), 1))
            painter.drawLine(left, top + 24, left, bottom)
            painter.drawLine(left, bottom, right, bottom)
            latest = visible[-1]
            painter.setPen(QColor(THEME_COLORS["text"]))
            current = latest.currents_ma[axis]
            current_label = f"{current:.2f} mA" if current is not None else "current —"
            painter.drawText(8, top + 16, f"J{axis + 1} · {latest.positions[axis]} counts · {latest.speeds[axis]} RPM · {current_label}")

            position_values = [sample.positions[axis] for sample in visible]
            speed_values = [sample.speeds[axis] for sample in visible]
            current_values = [sample.currents_ma[axis] for sample in visible]
            self._draw_series(painter, position_values, left, right, top + 28, bottom, self.COLORS[0])
            self._draw_series(painter, speed_values, left, right, top + 28, bottom, self.COLORS[1])
            self._draw_series(painter, current_values, left, right, top + 28, bottom, self.COLORS[2])

        painter.setPen(QColor(THEME_COLORS["text"]))
        legend_y = self.height() - 3
        labels = (
            (78, translate("telemetry.trend.position", self.language), self.COLORS[0]),
            (180, translate("telemetry.trend.speed", self.language), self.COLORS[1]),
            (270, translate("telemetry.trend.current", self.language), self.COLORS[2]),
        )
        for x, label, color in labels:
            painter.setPen(QPen(QColor(color), 3))
            painter.drawLine(x, legend_y - 6, x + 18, legend_y - 6)
            painter.setPen(QColor(THEME_COLORS["text"]))
            painter.drawText(x + 23, legend_y - 2, label)

    @staticmethod
    def _draw_series(painter, values, left, right, top, bottom, color):
        finite = [float(value) for value in values if value is not None]
        if not finite:
            return
        low, high = min(finite), max(finite)
        if high == low:
            low -= 1.0
            high += 1.0
        coords: list[tuple[float, float] | None] = []
        for index, value in enumerate(values):
            if value is None:
                coords.append(None)
                continue
            x = left + index / max(1, len(values) - 1) * (right - left)
            y = bottom - (float(value) - low) / (high - low) * (bottom - top)
            coords.append((x, y))
        painter.setPen(QPen(QColor(color), 2))
        previous = None
        for point in coords:
            if point is None:
                previous = None
            elif previous is not None:
                painter.drawLine(int(previous[0]), int(previous[1]), int(point[0]), int(point[1]))
                previous = point
            else:
                previous = point


class LegacyTelemetryView(QWidget):
    """Legacy-position/I/O/current panels, with all controls read-only."""

    connect_requested = Signal()
    disconnect_requested = Signal()

    def __init__(self, parent=None, *, language: str = "en", external_connection: bool = False):
        super().__init__(parent)
        self.language = language
        self._external_connection = external_connection
        self._status_mode = "disconnected"
        self._status_detail: str | int | None = None
        self._last_snapshot: LegacyTelemetrySnapshot | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.connect_button = None if external_connection else QPushButton(self)
        self.disconnect_button = None if external_connection else QPushButton(self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        if self.connect_button is not None:
            apply_role(self.connect_button, "primary")
            apply_role(self.disconnect_button, "secondary")
            self.disconnect_button.setEnabled(False)
        apply_role(self.status_label, "secondary-text")
        if self.connect_button is not None:
            controls.addWidget(self.connect_button)
            controls.addWidget(self.disconnect_button)
        controls.addWidget(self.status_label, 1)
        layout.addLayout(controls)

        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("legacyTelemetryTabs")
        self.summary = QPlainTextEdit(self)
        self.summary.setObjectName("legacyTelemetrySummary")
        self.summary.setReadOnly(True)
        self.summary.setPlainText("No legacy status has been read.")
        self.tabs.addTab(self.summary, "Axes / PLC")

        self.digital_table = _table(tuple(translate(key, language) for key in (
            "telemetry.table.channel", "telemetry.table.di", "telemetry.table.do",
        )), 16)
        self.digital_table.setObjectName("legacyDigitalIoTable")
        self.tabs.addTab(self.digital_table, "Digital I/O")

        self.analog_table = _table(tuple(translate(key, language) for key in (
            "telemetry.table.ch", "telemetry.table.ai_raw", "telemetry.table.ai_engineering",
            "telemetry.table.ai_quality", "telemetry.table.ai_age", "telemetry.table.ao_command",
            "telemetry.table.ao_applied", "telemetry.table.ao_quality",
        )), 4)
        self.analog_table.setObjectName("legacyAnalogIoTable")
        self.tabs.addTab(self.analog_table, "Analog I/O")

        self.ina_table = _table(tuple(translate(key, language) for key in (
            "telemetry.table.channel", "telemetry.table.current_ma", "telemetry.table.bus_v",
            "telemetry.table.power_mw", "telemetry.table.quality", "telemetry.table.conversion_mask",
            "telemetry.table.age_ms",
        )), 3)
        self.ina_table.setObjectName("legacyIna226Table")
        self.tabs.addTab(self.ina_table, "INA226")

        trend_page = QWidget(self)
        trend_layout = QVBoxLayout(trend_page)
        trend_layout.setContentsMargins(4, 4, 4, 4)
        trend_layout.setSpacing(4)
        self.trend_note = QLabel(trend_page)
        self.trend_note.setWordWrap(True)
        apply_role(self.trend_note, "secondary-text")
        self.trend_plot = TelemetryTrendPlot(trend_page, language=language)
        trend_layout.addWidget(self.trend_note)
        trend_layout.addWidget(self.trend_plot, 1)
        self.tabs.addTab(trend_page, "Trends")
        layout.addWidget(self.tabs, 1)

        if self.connect_button is not None:
            self.connect_button.clicked.connect(self.connect_requested.emit)
            self.disconnect_button.clicked.connect(self.disconnect_requested.emit)
        self._render_static_text()
        self._render_status()

    def set_language(self, language: str) -> None:
        self.language = language
        self.trend_plot.set_language(language)
        self._render_static_text()
        if self._last_snapshot is not None:
            self._render_snapshot(self._last_snapshot)
            self._render_io(self._last_snapshot)
        self._render_status()

    def _render_static_text(self) -> None:
        if self._external_connection and self._last_snapshot is None:
            self.summary.setPlainText(translate("opcua.telemetry.empty", self.language))
        if self.connect_button is not None:
            self.connect_button.setText(translate("telemetry.connect", self.language))
            self.disconnect_button.setText(translate("telemetry.disconnect", self.language))
        for index, key in enumerate((
            "telemetry.tab.axes", "telemetry.tab.digital", "telemetry.tab.analog",
            "telemetry.tab.ina", "telemetry.tab.trends",
        )):
            self.tabs.setTabText(index, translate(key, self.language))
        self.trend_note.setText(translate("telemetry.trend.note", self.language))
        for table, keys in (
            (self.digital_table, ("telemetry.table.channel", "telemetry.table.di", "telemetry.table.do")),
            (self.analog_table, (
                "telemetry.table.ch", "telemetry.table.ai_raw", "telemetry.table.ai_engineering",
                "telemetry.table.ai_quality", "telemetry.table.ai_age", "telemetry.table.ao_command",
                "telemetry.table.ao_applied", "telemetry.table.ao_quality",
            )),
            (self.ina_table, (
                "telemetry.table.channel", "telemetry.table.current_ma", "telemetry.table.bus_v",
                "telemetry.table.power_mw", "telemetry.table.quality", "telemetry.table.conversion_mask",
                "telemetry.table.age_ms",
            )),
        ):
            table.setHorizontalHeaderLabels([translate(key, self.language) for key in keys])

    def _render_status(self) -> None:
        prefix = "opcua.telemetry.status." if self._external_connection else "telemetry.status."
        if self._status_mode == "disconnected":
            key = prefix + ("disconnected_retained" if self._last_snapshot is not None else "disconnected_empty")
            text = translate(key, self.language)
        elif self._status_mode == "connecting":
            text = translate(prefix + "connecting", self.language)
        elif self._status_mode == "disconnecting":
            text = translate(prefix + "disconnecting", self.language)
        elif self._status_mode == "connected" and self._last_snapshot is not None:
            text = translate(prefix + "connected", self.language).format(version=self._last_snapshot.gateway_map_version)
        elif self._status_mode == "stale_invalid":
            text = translate(prefix + "stale_invalid", self.language)
        elif self._status_mode == "stale_age":
            text = translate(prefix + "stale_age", self.language).format(age_ms=self._status_detail)
        elif self._status_mode == "error":
            text = translate(prefix + "error", self.language).format(message=self._status_detail)
        else:
            text = str(self._status_detail or self._status_mode).upper()
        self.status_label.setText(text)

    def _render_snapshot(self, snapshot: LegacyTelemetrySnapshot) -> None:
        def t(key: str) -> str:
            return translate(f"telemetry.summary.{key}", self.language)

        axes = "\n".join(
            f"J{index + 1}: {t('actual')} {axis.actual_counts:,} · {t('target')} {axis.target_counts:,} · "
            f"{axis.speed_rpm} RPM · {t('drive_status')} {axis.drive_status}"
            for index, axis in enumerate(snapshot.axes)
        )
        self.summary.setPlainText(
            f"{t('robot_state')}: {snapshot.state} · {t('fault')}: {snapshot.fault_word} · {t('online_mask')}: 0x{snapshot.online_mask:02X}\n"
            f"{t('sequence')}: {snapshot.sequence} · {t('accepted')}: {snapshot.accepted_sequence} · {t('controller_reject')}: {snapshot.controller_reject_reason}\n"
            f"{t('homed')}: 0x{snapshot.homed_mask:02X} · {t('released')}: 0x{snapshot.released_mask:02X} · {t('home_phase')}: {snapshot.home_phase}\n"
            f"{t('plc_command_age')}: {snapshot.plc_command_age_ms} ms · {t('gateway_status')}: 0x{snapshot.gateway_status:04X} · {t('io_ready')}: 0x{snapshot.io_ready_mask:04X}\n\n"
            f"{axes}\n\n{t('non_atomic_note')}"
        )

    def _render_io(self, snapshot: LegacyTelemetrySnapshot) -> None:
        for channel in range(16):
            _set_row(self.digital_table, channel, (
                f"DI/DO {channel + 1:02d}",
                translate("telemetry.value.on" if snapshot.digital_inputs & (1 << channel) else "telemetry.value.off", self.language),
                translate("telemetry.value.on" if snapshot.digital_outputs & (1 << channel) else "telemetry.value.off", self.language),
            ))
        for channel in range(4):
            engineering = snapshot.ai_engineering[channel]
            if channel < 2:
                ai_value = f"{engineering / 1000:.3f} V"
            else:
                ai_value = f"{engineering / 1000:.3f} mA"
            ao_unit = "mV" if channel < 2 else "µA"
            _set_row(self.analog_table, channel, (
                channel + 1,
                snapshot.ai_raw[channel],
                ai_value,
                _quality_text(snapshot.ai_quality[channel], self.language),
                snapshot.ai_quality[channel].sample_age_ms if snapshot.ai_quality[channel].sample_age_ms is not None else "—",
                f"{snapshot.ao_command[channel]} {ao_unit}",
                f"{snapshot.ao_applied[channel]} {ao_unit}",
                _quality_text(snapshot.ao_quality[channel], self.language),
            ))
        for channel, reading in enumerate(snapshot.ina):
            _set_row(self.ina_table, channel, (
                channel + 1,
                f"{reading.current_ma:.3f}",
                f"{reading.bus_voltage_v:.3f}",
                f"{reading.power_mw:.3f}",
                _quality_text(reading.quality, self.language),
                f"0x{reading.conversion_mask:04X}",
                reading.quality.sample_age_ms if reading.quality.sample_age_ms is not None else "—",
            ))

    def _set_connection_buttons(self, *, connecting: bool) -> None:
        if self.connect_button is not None:
            self.connect_button.setEnabled(not connecting)
            self.disconnect_button.setEnabled(connecting)

    def begin_session(self) -> None:
        self.trend_plot.clear()
        self._status_mode = "connecting"
        self._render_status()
        self._set_connection_buttons(connecting=True)

    def set_connection_state(self, state: str) -> None:
        if state == "disconnected":
            self._status_mode = "disconnected"
            self._set_connection_buttons(connecting=False)
        else:
            self._status_mode = "connected" if state.startswith("connected") else "other"
            self._status_detail = state
            self._set_connection_buttons(connecting=True)
        self._render_status()

    def set_error(self, message: str) -> None:
        self._status_mode = "error"
        self._status_detail = message
        self._render_status()
        self._set_connection_buttons(connecting=False)

    def set_snapshot(self, snapshot: LegacyTelemetrySnapshot) -> None:
        self._last_snapshot = snapshot
        self._status_mode = "connected"
        self._render_status()
        self._render_snapshot(snapshot)
        self._render_io(snapshot)
        self.trend_plot.add_snapshot(snapshot)

    def refresh_freshness(self, now_monotonic_s: float, *, stale_after_s: float = 1.5) -> None:
        if self._last_snapshot is None or self._status_mode != "connected":
            return
        received = self._last_snapshot.received_monotonic_s
        if (not math.isfinite(now_monotonic_s) or not math.isfinite(received) or
                not math.isfinite(stale_after_s) or stale_after_s < 0 or now_monotonic_s < received):
            self._status_mode = "stale_invalid"
            self._render_status()
            return
        age_ms = int((now_monotonic_s - received) * 1000)
        if age_ms > stale_after_s * 1000:
            self._status_mode = "stale_age"
            self._status_detail = age_ms
            self._render_status()
