"""Read-only axis telemetry, with layout-owned headers and isolated plot canvases."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from ..psoc_direct import (
    CMD_HOME_OFFSET, CMD_MOVE_J, DirectPsocSnapshot, FEEDBACK_MAX_AGE_MS,
    MOTION_DISPATCHING, MOTION_EXECUTING,
)
from ..ui_text import translate
from .industrial_theme import COLORS, apply_role

TREND_CAPACITY = 1200
TREND_MAX_AGE_MS = 500
TREND_FRAME_MAX_AGE_MS = FEEDBACK_MAX_AGE_MS
REPAINT_INTERVAL_MS = 50
_AXIS_COLORS = (COLORS["accent"], COLORS["warning"], COLORS["good"])
_AXIS_STYLES = (Qt.PenStyle.SolidLine, Qt.PenStyle.DashLine, Qt.PenStyle.DotLine)
_AXIS_MARKERS = ("___", "- -", "...")
_METRICS = ("current", "rpm", "command_rpm", "counts", "error")


@dataclass(frozen=True)
class _AxisSample:
    timestamp: float
    current: tuple[float | None, float | None, float | None]
    rpm: tuple[int | None, int | None, int | None]
    counts: tuple[int | None, int | None, int | None]
    error: tuple[int | None, int | None, int | None]
    command_rpm: tuple[int | None, int | None, int | None]


class _TrendCanvas(QWidget):
    """Paint only inside this widget; controls and captions belong to Qt layouts."""

    def __init__(self, owner: AxisTrendPlot, metric: str, parent: QWidget):
        super().__init__(parent)
        self.owner = owner
        self.metric_key = metric
        self.setObjectName(f"axisTrendCanvas_{metric}")
        self.setMinimumHeight(122)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(COLORS["surface"]))
        samples = self.owner.visible_samples()
        selected = self.owner.visible_axes()
        data = [getattr(sample, self.metric_key) for sample in samples]
        values = [float(series[axis]) for series in data for axis in selected
                  if series[axis] is not None]
        if not values:
            painter.setPen(QColor(COLORS["secondary_text"]))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                             translate("axis_plot.no_fresh", self.owner.language))
            return

        low, high = min(values), max(values)
        pad = max(0.001 if self.metric_key == "current" else 1.0, (high - low) * 0.08)
        low, high = low - pad, high + pad
        fm = painter.fontMetrics()
        format_tick = lambda value: f"{value:,.3f}" if self.metric_key == "current" else f"{value:,.0f}"
        ticks = [format_tick(low + ratio * (high - low)) for ratio in (0, 0.5, 1)]
        left = max(fm.horizontalAdvance(label) for label in ticks) + 12
        plot = QRectF(left, fm.height() / 2 + 2,
                      max(1, self.width() - left - 12),
                      max(1, self.height() - fm.height() * 2 - 10))
        painter.setPen(QPen(QColor(COLORS["divider"]), 1))
        for tick in range(3):
            y = plot.bottom() - tick / 2 * plot.height()
            painter.setPen(QPen(QColor(COLORS["divider"]), 1))
            painter.drawLine(int(plot.left()), int(y), int(plot.right()), int(y))
            painter.setPen(QColor(COLORS["secondary_text"]))
            painter.drawText(QRectF(0, y - fm.height() / 2, left - 8, fm.height()),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, ticks[tick])
        for tick in range(5):
            x = plot.left() + tick / 4 * plot.width()
            painter.setPen(QPen(QColor(COLORS["divider"]), 1))
            painter.drawLine(int(x), int(plot.top()), int(x), int(plot.bottom()))

        seconds = self.owner.window_seconds
        newest = self.owner.display_end_timestamp
        painter.save()
        painter.setClipRect(plot.adjusted(-1, -1, 1, 1))
        for axis in selected:
            painter.setPen(QPen(QColor(_AXIS_COLORS[axis]), 1.8, _AXIS_STYLES[axis]))
            previous = None
            previous_time = None
            for sample, series in zip(samples, data):
                value = series[axis]
                if value is None or not math.isfinite(value):
                    previous = previous_time = None
                    continue
                x = plot.right() - (newest - sample.timestamp) / seconds * plot.width()
                y = plot.bottom() - (value - low) / (high - low) * plot.height()
                if previous is not None and sample.timestamp - previous_time <= TREND_MAX_AGE_MS / 1000:
                    painter.drawLine(*previous, int(x), int(y))
                else:
                    painter.drawPoint(int(x), int(y))
                previous, previous_time = (int(x), int(y)), sample.timestamp
        painter.restore()
        painter.setPen(QColor(COLORS["secondary_text"]))
        for fraction, caption, align in (
            (0, f"−{seconds} s", Qt.AlignmentFlag.AlignLeft),
            (0.5, f"−{seconds // 2} s", Qt.AlignmentFlag.AlignHCenter),
            (1, "0 s", Qt.AlignmentFlag.AlignRight),
        ):
            width = fm.horizontalAdvance(caption) + 8
            x = plot.left() + fraction * plot.width() - fraction * width
            painter.drawText(QRectF(x, plot.bottom() + 4, width, fm.height()), align, caption)


class _TrendCard(QFrame):
    def __init__(self, owner: AxisTrendPlot, metric: str, parent: QWidget):
        super().__init__(parent)
        self.metric_key = metric
        self.setObjectName(f"axisTrendCard_{metric}")
        apply_role(self, "panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        self.title = QLabel(self)
        self.title.setWordWrap(True)
        apply_role(self.title, "section-title")
        layout.addWidget(self.title)
        readouts = QHBoxLayout()
        readouts.setSpacing(12)
        self.readouts = []
        for axis in range(3):
            label = QLabel(self)
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setTextFormat(Qt.TextFormat.RichText)
            readouts.addWidget(label, 1)
            self.readouts.append(label)
        layout.addLayout(readouts)
        self.canvas = _TrendCanvas(owner, metric, self)
        layout.addWidget(self.canvas, 1)


class AxisTrendPlot(QWidget):
    """Five rolling plots; chart geometry cannot overlap Qt controls or captions."""

    def __init__(self, parent=None, *, language: str = "en"):
        super().__init__(parent)
        self.language = language
        self._samples: deque[_AxisSample] = deque(maxlen=TREND_CAPACITY)
        self._paused_samples: tuple[_AxisSample, ...] | None = None
        self._targets = [None, None, None]
        self._requested_rpm = [None, None, None]
        self._active_mask = 0
        self._reference_sequence = None
        self._reference_command_code = None
        self._connected = False
        self._columns = 0
        self._repaint_timer = QTimer(self)
        self._repaint_timer.setSingleShot(True)
        self._repaint_timer.setInterval(REPAINT_INTERVAL_MS)
        self._repaint_timer.timeout.connect(self._refresh_plots)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._arrange_cards)
        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(250)
        self._freshness_timer.timeout.connect(self._refresh_plots)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.window_label = QLabel(self)
        toolbar.addWidget(self.window_label)
        self.window_combo = QComboBox(self)
        self.window_combo.setObjectName("axisTrendWindow")
        for seconds in (30, 60, 120):
            self.window_combo.addItem(f"{seconds} s", seconds)
        self.window_combo.setCurrentIndex(1)
        self.window_combo.currentIndexChanged.connect(self._refresh_plots)
        toolbar.addWidget(self.window_combo)
        self.pause_button = QPushButton(self)
        self.pause_button.setCheckable(True)
        self.pause_button.toggled.connect(self._set_paused)
        toolbar.addWidget(self.pause_button)
        self.clear_button = QPushButton(self)
        self.clear_button.setObjectName("clearAxisTrends")
        self.clear_button.clicked.connect(self.clear_history)
        toolbar.addWidget(self.clear_button)
        toolbar.addStretch(1)
        self.details_button = QToolButton(self)
        self.details_button.setCheckable(True)
        toolbar.addWidget(self.details_button)
        layout.addLayout(toolbar)

        status_row = QHBoxLayout()
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        apply_role(self.status_label, "secondary-text")
        status_row.addWidget(self.status_label, 1)
        self.axis_checks = []
        for axis in range(3):
            check = QCheckBox(f"J{axis + 1}", self)
            check.setChecked(True)
            check.setAccessibleName(f"J{axis + 1}")
            check.toggled.connect(self._refresh_plots)
            status_row.addWidget(check)
            self.axis_checks.append(check)
        layout.addLayout(status_row)
        self.note = QLabel(self)
        self.note.setWordWrap(True)
        apply_role(self.note, "secondary-text")
        self.note.hide()
        self.details_button.toggled.connect(self.note.setVisible)
        layout.addWidget(self.note)

        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chart_content = QWidget(self.scroll)
        self.chart_grid = QGridLayout(self.chart_content)
        self.chart_grid.setContentsMargins(0, 0, 0, 0)
        self.chart_grid.setSpacing(8)
        self.cards = {metric: _TrendCard(self, metric, self.chart_content) for metric in _METRICS}
        self.scroll.setWidget(self.chart_content)
        layout.addWidget(self.scroll, 1)
        self.scroll.viewport().installEventFilter(self)
        self._arrange_cards()
        self.set_language(language)

    @property
    def sample_count(self) -> int:
        return len(self._samples)

    @property
    def window_seconds(self) -> int:
        return int(self.window_combo.currentData() or 60)

    def visible_axes(self) -> tuple[int, ...]:
        return tuple(axis for axis, check in enumerate(self.axis_checks) if check.isChecked())

    def visible_samples(self) -> tuple[_AxisSample, ...]:
        samples = self._paused_samples if self._paused_samples is not None else tuple(self._samples)
        if not samples:
            return ()
        return tuple(sample for sample in samples if self.display_end_timestamp - sample.timestamp <= self.window_seconds)

    @property
    def display_end_timestamp(self) -> float:
        if self._paused_samples is not None:
            return self._paused_samples[-1].timestamp if self._paused_samples else time.monotonic()
        if self._connected:
            return time.monotonic()
        return self._samples[-1].timestamp if self._samples else time.monotonic()

    def _latest_expired(self) -> bool:
        if not self._samples:
            return True
        age = time.monotonic() - self._samples[-1].timestamp
        return not math.isfinite(age) or age < 0 or age * 1000 >= TREND_FRAME_MAX_AGE_MS

    def eventFilter(self, watched, event) -> bool:
        if watched is self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            # Change the grid after Qt finishes its current resize/setWidget
            # transaction, never re-enter scroll-area layout from its filter.
            self._layout_timer.start(0)
        return super().eventFilter(watched, event)

    def _arrange_cards(self) -> None:
        columns = 2 if self.scroll.viewport().width() >= 920 else 1
        if self._columns == columns:
            return
        self._columns = columns
        for card in self.cards.values():
            self.chart_grid.removeWidget(card)
        self.chart_grid.addWidget(self.cards["current"], 0, 0, 1, columns)
        for index, metric in enumerate(_METRICS[1:]):
            self.chart_grid.addWidget(self.cards[metric], 1 + index // columns, index % columns)
        self.chart_grid.setColumnStretch(0, 1)
        self.chart_grid.setColumnStretch(1, 1 if columns == 2 else 0)

    def set_language(self, language: str) -> None:
        self.language = "th" if str(language).lower().startswith("th") else "en"
        for metric, card in self.cards.items():
            card.title.setText(translate(f"axis_plot.{metric}", self.language))
            card.canvas.setAccessibleName(card.title.text())
        for widget, key in ((self.clear_button, "clear"), (self.details_button, "details"),
                            (self.window_label, "history")):
            widget.setText(translate(f"axis_plot.{key}", self.language))
        self.window_label.setBuddy(self.window_combo)
        self.note.setText(translate("axis_plot.note", self.language))
        self._refresh_plots()

    def _set_paused(self, paused: bool) -> None:
        self._paused_samples = tuple(self._samples) if paused else None
        self._refresh_plots()

    def begin_session(self) -> None:
        self.clear()
        self.set_connected(True)

    def set_connected(self, connected: bool) -> None:
        self._connected = bool(connected)
        if connected:
            self._freshness_timer.start()
        else:
            self._freshness_timer.stop()
        self._refresh_plots()

    def accept_motion_command(self, axis_mask: int,
                              speed_rpm: int | tuple[int | None, int | None, int | None],
                              targets: tuple[int | None, int | None, int | None] | None,
                              *, sequence: int | None = None, command_code: int | None = None) -> None:
        self._active_mask = axis_mask & 0x07
        self._reference_sequence = sequence
        self._reference_command_code = command_code
        self._requested_rpm = [None, None, None]
        self._targets = [None, None, None]
        for axis in range(3):
            if self._active_mask & (1 << axis):
                self._requested_rpm[axis] = speed_rpm[axis] if isinstance(speed_rpm, tuple) else speed_rpm
                if targets is not None:
                    self._targets[axis] = targets[axis]

    def clear_motion_command(self, axis_mask: int = 0x07) -> None:
        self._active_mask &= ~(axis_mask & 0x07)
        if not self._active_mask:
            self._reference_sequence = self._reference_command_code = None
        for axis in range(3):
            if axis_mask & (1 << axis):
                self._requested_rpm[axis] = self._targets[axis] = None

    def add_snapshot(self, snapshot: DirectPsocSnapshot) -> None:
        now = time.monotonic()
        frame_fresh = snapshot.received_fresh(now, max_age_ms=TREND_FRAME_MAX_AGE_MS)
        measured_rpm, counts, errors, command_rpm, currents = [], [], [], [], []
        motion_active = bool(snapshot.input_word_fresh(97, now)
                             and snapshot.motion_state in (MOTION_DISPATCHING, MOTION_EXECUTING))
        reference_matches = bool(
            frame_fresh and snapshot.map_supported and snapshot.input_word_fresh(80, now)
            and type(self._reference_sequence) is int and 1 <= self._reference_sequence <= 0xFFFF
            and type(self._reference_command_code) is int
            and self._reference_command_code in (CMD_MOVE_J, CMD_HOME_OFFSET)
            and snapshot.input_word_fresh(96, now) and snapshot.input_word_fresh(113, now)
            and snapshot.accepted_sequence == self._reference_sequence
            and snapshot.active_command == self._reference_command_code
        )
        for axis in range(3):
            feedback_fresh = bool(frame_fresh and snapshot.motion_fresh(axis, now))
            actual = snapshot.actual_counts[axis] if feedback_fresh else None
            measured_rpm.append(snapshot.axis_speed_rpm[axis] if feedback_fresh
                                and snapshot.input_word_fresh(109 + axis, now) else None)
            counts.append(actual)
            target = self._targets[axis] if reference_matches else None
            errors.append(target - actual if target is not None and actual is not None else None)
            command_rpm.append(self._requested_rpm[axis] if reference_matches and motion_active
                               and self._active_mask & (1 << axis) and frame_fresh else None)
            quality = snapshot.ina_quality[axis]
            age = snapshot.effective_source_age_ms(87 + axis, now)
            ina_fresh = bool(frame_fresh and quality.fresh and quality.calibrated
                             and not quality.over_range and age is not None
                             and age < TREND_MAX_AGE_MS and all(
                                 snapshot.input_word_fresh(offset, now) for offset in
                                 (32 + 2 * axis, 33 + 2 * axis, 68 + axis, 87 + axis)))
            # IR32..37 are signed microamps (mA x 1000), so divide by 1e6 for A.
            currents.append(snapshot.ina_current_ma_x1000[axis] / 1_000_000 if ina_fresh else None)
        self._samples.append(_AxisSample(snapshot.received_monotonic_s, tuple(currents),
                                         tuple(measured_rpm), tuple(counts), tuple(errors), tuple(command_rpm)))
        if not self._repaint_timer.isActive():
            self._repaint_timer.start()

    def clear(self) -> None:
        self.clear_motion_command()
        self.clear_history()

    def clear_history(self) -> None:
        self._samples.clear()
        self._paused_samples = None
        self.pause_button.setChecked(False)
        self._repaint_timer.stop()
        self._refresh_plots()

    def _render_status(self) -> None:
        if not self._connected:
            key = "disconnected"
        elif self._paused_samples is not None:
            key = "paused"
        elif not self._samples:
            key = "waiting"
        elif self._latest_expired() or not any(value is not None for metric in ("current", "rpm", "counts")
                     for value in getattr(self._samples[-1], metric)):
            key = "stale"
        else:
            key = "live"
        self.status_label.setText(translate(f"axis_plot.{key}", self.language).format(count=len(self._samples)))

    def _refresh_plots(self, *_args) -> None:
        self._render_status()
        self.pause_button.setText(translate("axis_plot.resume" if self.pause_button.isChecked()
                                            else "axis_plot.pause", self.language))
        samples = self.visible_samples()
        selected = self.visible_axes()
        for metric, card in self.cards.items():
            live_expired = self._connected and self._paused_samples is None and self._latest_expired()
            latest = getattr(samples[-1], metric) if samples and not live_expired else (None, None, None)
            for axis, label in enumerate(card.readouts):
                value = latest[axis]
                text = (f"{value:,.3f} A" if metric == "current" else f"{value:,.0f}") if value is not None else "—"
                name = f"J{axis + 1} / INA{axis + 1}" if metric == "current" else f"J{axis + 1}"
                label.setText(f'<span style="color:{_AXIS_COLORS[axis]}">{_AXIS_MARKERS[axis]} {name}</span><br><b>{text}</b>')
                label.setVisible(axis in selected)
            card.canvas.update()
