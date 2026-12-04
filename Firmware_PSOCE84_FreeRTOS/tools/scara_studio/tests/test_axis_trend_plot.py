"""Offline behavior and geometry checks for Direct PSoC axis trends."""

from __future__ import annotations

from pathlib import Path
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase, QTextDocument
from PySide6.QtWidgets import QLabel

from scara_studio.psoc_direct import (
    CMD_HOME_OFFSET,
    CMD_MOVE_J,
    CMD_STOP,
    DirectPsocMotionIdentity,
    DirectPsocSnapshot,
    MOTION_EXECUTING,
)
from scara_studio.ui import axis_trend_plot as trend_module
from scara_studio.ui.axis_trend_plot import AxisTrendPlot
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


_REGISTERED_FONT_IDS: list[int] = []
_REGISTERED_FONT_PATHS: set[str] = set()


def _register_installed_geometry_fonts() -> None:
    """Use real installed glyphs for geometry checks when available."""
    for font_path in (
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\tahoma.ttf"),
    ):
        font_key = str(font_path).casefold()
        if font_path.is_file() and font_key not in _REGISTERED_FONT_PATHS:
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            if font_id >= 0:
                _REGISTERED_FONT_IDS.append(font_id)
                _REGISTERED_FONT_PATHS.add(font_key)


def _put_i32(words: list[int], offset: int, value: int) -> None:
    value &= 0xFFFF_FFFF
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _snapshot(
    currents_ua: tuple[int, int, int] = (125_000, -250_000, 1_500_000),
    *,
    counts: tuple[int, int, int] = (100, -200, 300),
    received_s: float | None = None,
    map_version: int = 7,
    quality: tuple[int, int, int] = (0x0005, 0x0005, 0x0005),
    source_ages_ms: tuple[int, int, int] = (25, 25, 25),
    missing_words: tuple[int, ...] = (),
    moving: bool = False,
    accepted_sequence: int = 0,
    active_command: int = 0,
) -> DirectPsocSnapshot:
    """Build one schema-v7 image with explicit per-word receive times."""
    received_s = time.monotonic() if received_s is None else received_s
    words = [0] * 125
    words[80] = map_version
    words[96] = accepted_sequence
    words[97] = MOTION_EXECUTING if moving else 0
    words[99] = 0x0007 if moving else 0
    words[91:94] = [15, 15, 15]
    words[106:109] = [1, 1, 1]
    words[109:112] = [300, 450, 600]
    words[120] = 20
    words[113] = active_command
    for axis, value in enumerate(currents_ua):
        _put_i32(words, 32 + axis * 2, value)
        words[68 + axis] = quality[axis]
        words[87 + axis] = source_ages_ms[axis]
        _put_i32(words, 100 + axis * 2, counts[axis])

    received_times: list[float | None] = [received_s] * len(words)
    for offset in missing_words:
        received_times[offset] = None
    return DirectPsocSnapshot(
        tuple(words),
        (0, 0, 0, 0),
        received_s,
        input_word_received_monotonic_s=tuple(received_times),
    )


def _latest(plot: AxisTrendPlot):
    assert plot.visible_samples()
    return plot.visible_samples()[-1]


def test_signed_ina_microamps_convert_to_amperes_including_zero_and_negative(qtbot):
    plot = AxisTrendPlot(language="en")
    qtbot.addWidget(plot)

    plot.add_snapshot(_snapshot((0, -1_234_567, 2_000_000)))
    qtbot.waitUntil(
        lambda: "0.000 A" in plot.cards["current"].readouts[0].text(), timeout=500
    )

    assert _latest(plot).current == pytest.approx((0.0, -1.234567, 2.0))
    assert "INA1" in plot.cards["current"].readouts[0].text()
    assert "0.000 A" in plot.cards["current"].readouts[0].text()
    assert "-1.235 A" in plot.cards["current"].readouts[1].text()


@pytest.mark.parametrize(
    "quality,source_age,reason",
    [
        (0x0000, 20, "invalid"),
        (0x0001, 20, "uncalibrated"),
        (0x000D, 20, "stale flag"),
        (0x0007, 20, "overrange"),
        (0x0005, 500, "source age at limit"),
        (0x0005, 0xFFFF, "unknown source age"),
    ],
)
def test_ina_current_is_unavailable_when_quality_or_source_age_is_unsafe(
    qtbot, quality, source_age, reason
):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)

    plot.add_snapshot(
        _snapshot(quality=(quality, 0x0005, 0x0005), source_ages_ms=(source_age, 25, 25))
    )
    qtbot.wait(60)

    assert _latest(plot).current[0] is None, reason
    assert plot.cards["current"].readouts[0].text().endswith("—</b>")


@pytest.mark.parametrize("missing_offset", (32, 33, 68, 87))
def test_ina_current_needs_fresh_receipt_of_each_data_quality_and_age_word(
    qtbot, missing_offset
):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)

    plot.add_snapshot(_snapshot(missing_words=(missing_offset,)))

    assert _latest(plot).current[0] is None


def test_current_remains_available_when_drive_motion_feedback_is_unavailable(qtbot):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)

    plot.add_snapshot(_snapshot((750_000, -1_250_000, 0), moving=False))

    latest = _latest(plot)
    assert latest.current == pytest.approx((0.75, -1.25, 0.0))
    assert latest.rpm == (None, None, None)
    assert latest.counts == (None, None, None)


def test_pausing_freezes_visible_samples_while_collection_continues(qtbot):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.begin_session()
    plot.add_snapshot(_snapshot((100_000, 200_000, 300_000)))
    visible_before_pause = plot.visible_samples()

    qtbot.mouseClick(plot.pause_button, Qt.MouseButton.LeftButton)
    plot.add_snapshot(_snapshot((400_000, 500_000, 600_000)))

    assert plot.sample_count == 2
    assert plot.visible_samples() == visible_before_pause
    assert plot.status_label.text().startswith("Display paused")

    qtbot.mouseClick(plot.pause_button, Qt.MouseButton.LeftButton)
    assert len(plot.visible_samples()) == 2


def test_clear_history_preserves_accepted_command_context(qtbot):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.accept_motion_command(
        0x07, (400, 500, 600), (1_000, 2_000, 3_000),
        sequence=42, command_code=CMD_MOVE_J,
    )
    plot.add_snapshot(_snapshot(moving=True, accepted_sequence=42, active_command=CMD_MOVE_J))
    plot.clear_history()

    assert plot.sample_count == 0
    assert not plot.pause_button.isChecked()
    plot.add_snapshot(_snapshot(
        counts=(100, 200, 300), moving=True,
        accepted_sequence=42, active_command=CMD_MOVE_J,
    ))
    latest = _latest(plot)

    assert latest.command_rpm == (400, 500, 600)
    assert latest.error == (900, 1_800, 2_700)


@pytest.mark.parametrize(
    "accepted_sequence,active_command",
    ((43, CMD_MOVE_J), (42, CMD_MOVE_J + 1)),
)
def test_command_curves_require_matching_fresh_sequence_and_command(
    qtbot, accepted_sequence, active_command
):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.accept_motion_command(
        0x07, 400, (1_000, 2_000, 3_000),
        sequence=42, command_code=CMD_MOVE_J,
    )
    plot.add_snapshot(_snapshot(
        moving=True, accepted_sequence=accepted_sequence, active_command=active_command,
    ))

    latest = _latest(plot)

    assert latest.command_rpm == (None, None, None)
    assert latest.error == (None, None, None)


@pytest.mark.parametrize(
    "map_version,missing_words",
    ((0, ()), (7, (80,))),
)
def test_command_references_require_a_fresh_supported_map(
    qtbot, map_version, missing_words
):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.accept_motion_command(
        0x07, 400, (1_000, 2_000, 3_000),
        sequence=42, command_code=CMD_MOVE_J,
    )
    plot.add_snapshot(_snapshot(
        moving=True,
        accepted_sequence=42,
        active_command=CMD_MOVE_J,
        map_version=map_version,
        missing_words=missing_words,
    ))

    latest = _latest(plot)

    assert latest.current == (None, None, None)
    assert latest.command_rpm == (None, None, None)
    assert latest.error == (None, None, None)


def test_command_curve_needs_a_fresh_motion_state_word_but_error_can_remain(qtbot):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.accept_motion_command(
        0x07, 400, (1_000, 2_000, 3_000),
        sequence=42, command_code=CMD_MOVE_J,
    )
    plot.add_snapshot(_snapshot(
        counts=(100, 200, 300),
        moving=True,
        accepted_sequence=42,
        active_command=CMD_MOVE_J,
        missing_words=(97,),
    ))

    latest = _latest(plot)

    assert latest.command_rpm == (None, None, None)
    assert latest.error == (900, 1_800, 2_700)


@pytest.mark.parametrize(
    "identity_sequence,identity_command,snapshot_sequence,snapshot_command,identity_matches",
    (
        (42, CMD_HOME_OFFSET, 42, CMD_HOME_OFFSET, True),
        (42, CMD_HOME_OFFSET, 43, CMD_HOME_OFFSET, False),
        (42, CMD_HOME_OFFSET, 42, CMD_HOME_OFFSET + 1, False),
        (0, CMD_HOME_OFFSET, 0, CMD_HOME_OFFSET, False),
        (42, CMD_STOP, 42, CMD_STOP, False),
    ),
)
def test_direct_panel_completion_forwards_command_identity_to_trends(
    qtbot, monkeypatch, identity_sequence, identity_command,
    snapshot_sequence, snapshot_command, identity_matches
):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    identity = DirectPsocMotionIdentity(identity_sequence, identity_command, 0x07, 3)
    monkeypatch.setattr(panel, "_direct_sequence_motion_identity", lambda: identity)

    panel._remember_axis_trend_action(
        "offline-test", "home_offset_all", ((1_000, 2_000, 3_000), 400)
    )
    panel._complete_axis_trend_action("offline-test", True)
    panel.axis_trends_page.add_snapshot(_snapshot(
        counts=(100, 200, 300),
        moving=True,
        accepted_sequence=snapshot_sequence,
        active_command=snapshot_command,
    ))

    latest = _latest(panel.axis_trends_page)
    if identity_matches:
        assert latest.command_rpm == (400, 400, 400)
        assert latest.error == (900, 1_800, 2_700)
    else:
        assert latest.command_rpm == (None, None, None)
        assert latest.error == (None, None, None)


def test_direct_panel_single_axis_home_offset_forwards_target_and_identity(qtbot, monkeypatch):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    identity = DirectPsocMotionIdentity(42, CMD_HOME_OFFSET, 0x02, 3)
    monkeypatch.setattr(panel, "_direct_sequence_motion_identity", lambda: identity)

    panel._remember_axis_trend_action(
        "offline-home", "submit", ("home_offset", 1, 2_000, 375)
    )
    panel._complete_axis_trend_action("offline-home", True)
    panel.axis_trends_page.add_snapshot(_snapshot(
        counts=(100, 1_500, 300),
        moving=True,
        accepted_sequence=42,
        active_command=CMD_HOME_OFFSET,
    ))

    latest = _latest(panel.axis_trends_page)
    assert latest.command_rpm == (None, 375, None)
    assert latest.error == (None, 500, None)


def test_begin_session_clears_history_and_old_command_context(qtbot):
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.accept_motion_command(0x07, 400, (1_000, 2_000, 3_000))
    plot.add_snapshot(_snapshot(moving=True))

    plot.begin_session()
    plot.add_snapshot(_snapshot(moving=True))

    assert plot.sample_count == 1
    assert _latest(plot).command_rpm == (None, None, None)
    assert plot.status_label.text().startswith("CONNECTED")


def test_live_readouts_expire_without_frames_but_history_is_retained(
    qtbot, monkeypatch
):
    real_monotonic = time.monotonic
    wall_started_s = real_monotonic()
    sample_clock_s = 10_000.0
    monkeypatch.setattr(
        trend_module,
        "time",
        SimpleNamespace(
            monotonic=lambda: sample_clock_s + real_monotonic() - wall_started_s
        ),
    )
    plot = AxisTrendPlot()
    qtbot.addWidget(plot)
    plot.begin_session()
    # Acquire the sample after widget/font construction; construction time is
    # not sensor age and may exceed the freshness limit on a busy test host.
    plot.add_snapshot(_snapshot(
        (900_000, 800_000, 700_000), received_s=trend_module.time.monotonic()
    ))
    qtbot.waitUntil(
        lambda: "0.900 A" in plot.cards["current"].readouts[0].text(), timeout=200
    )

    qtbot.waitUntil(
        lambda: plot.cards["current"].readouts[0].text().endswith("<b>—</b>"),
        timeout=1_000,
    )

    assert plot.sample_count == 1
    assert plot.visible_samples()
    assert plot.cards["current"].readouts[0].text().endswith("<b>—</b>")
    assert plot.status_label.text().startswith("Waiting for fresh feedback")


@pytest.mark.parametrize("language", ("en", "th"))
@pytest.mark.parametrize("width", (700, 1_100))
@pytest.mark.parametrize("font_size", (10, 14))
def test_trend_cards_and_controls_remain_separate_at_responsive_sizes(
    qtbot, language, width, font_size
):
    _register_installed_geometry_fonts()
    plot = AxisTrendPlot(language=language)
    qtbot.addWidget(plot)
    font_family = "Segoe UI" if language == "en" else "Tahoma"
    plot.setFont(QFont(font_family, font_size))
    plot.setStyleSheet(
        f"* {{ font-family: '{font_family}'; font-size: {font_size}pt; }}"
    )
    plot.resize(width, 850)
    plot.show()
    qtbot.wait(20)
    assert plot.width() == width
    assert plot.font().pointSizeF() == pytest.approx(font_size)
    plot.add_snapshot(_snapshot(moving=True))
    plot.details_button.setChecked(True)
    qtbot.wait(20)

    viewport_width = plot.scroll.viewport().width()
    expected_columns = 2 if viewport_width >= 920 else 1
    assert plot._columns == expected_columns
    assert plot.scroll.horizontalScrollBar().maximum() == 0
    assert plot.chart_content.width() <= viewport_width
    assert plot.note.isVisible()

    toolbar = (
        plot.window_label,
        plot.window_combo,
        plot.pause_button,
        plot.clear_button,
        plot.details_button,
    )
    status = (plot.status_label, *plot.axis_checks)
    _assert_disjoint_in_root(plot, toolbar)
    _assert_disjoint_in_root(plot, status)
    for control in (*toolbar, *status, plot.note, plot.scroll):
        rect = _root_rect(plot, control)
        assert rect.left() >= 0
        assert rect.right() < plot.width()

    note_rect = _root_rect(plot, plot.note)
    scroll_rect = _root_rect(plot, plot.scroll)
    assert not note_rect.intersects(scroll_rect)

    for metric, card in plot.cards.items():
        card_rect = card.geometry()
        assert card_rect.left() >= 0
        assert card_rect.right() < plot.chart_content.width()
        assert card.rect().contains(card.title.geometry())
        assert card.rect().contains(card.canvas.geometry())
        assert not card.title.geometry().intersects(card.canvas.geometry()), metric
        assert not card.title.geometry().intersects(card.readouts[0].geometry()), metric
        assert not card.readouts[0].geometry().intersects(card.canvas.geometry()), metric
        for left, right in zip(card.readouts, card.readouts[1:]):
            if left.isVisible() and right.isVisible():
                assert not left.geometry().intersects(right.geometry()), metric
        for label in card.readouts:
            if label.isVisible():
                assert label.font().pointSizeF() == pytest.approx(font_size)
                _assert_rich_text_fits(label)

    current_width = plot.cards["current"].width()
    other_width = plot.cards["rpm"].width()
    assert current_width >= other_width


def _root_rect(root, widget):
    return widget.geometry().translated(widget.mapTo(root, QPoint(0, 0)) - widget.pos())


def _assert_disjoint_in_root(root, widgets):
    visible = [widget for widget in widgets if widget.isVisible()]
    rects = [_root_rect(root, widget) for widget in visible]
    for index, rect in enumerate(rects):
        for other in rects[index + 1 :]:
            assert not rect.intersects(other), (visible[index].objectName(), rect, other)


def _assert_rich_text_fits(label: QLabel) -> None:
    document = QTextDocument()
    document.setDefaultFont(label.font())
    document.setDocumentMargin(0)
    document.setHtml(label.text())
    document.setTextWidth(label.contentsRect().width())
    assert document.idealWidth() <= label.contentsRect().width() + 1, label.text()
    assert document.size().height() <= label.contentsRect().height() + 2, label.text()
