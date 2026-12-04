"""Offline integration for actual DI values, quality, cache and read-only refresh."""
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QApplication

from scara_studio.ui import psoc_direct_panel as panel_ui
from scara_studio.ui.industrial_theme import build_stylesheet
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from test_psoc_direct_panel import _direct_words, _snapshot


def _panel(qtbot, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(panel_ui.time, "monotonic", lambda: clock[0])
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.set_damaged_do_channels({1})
    panel._connected = True
    calls = []
    monkeypatch.setattr(panel, "_request_action", lambda *a, **kw: calls.append((a, kw)))
    return panel, clock, calls


def test_all_on_di_is_valid_even_for_rows_with_damaged_do(qtbot, monkeypatch):
    panel, _clock, calls = _panel(qtbot, monkeypatch)
    words = _direct_words()
    words[4] = 0xFFFF
    panel._render_snapshot(_snapshot(words))
    assert panel.hardware_status_combos[0].currentData() == 1
    assert panel.hardware_status_combos[1].currentData() == 0
    assert panel.di_status_table.rowCount() == 16
    assert panel.di_status_table.horizontalHeaderItem(0).text() == "DI channel"
    for row in range(16):
        assert panel.di_status_table.item(row, 0).text() == f"DI{row + 1}"
        assert panel.di_status_table.item(row, 1).text() == "ON"
        assert panel.di_status_table.item(row, 2).text() == "Fresh"
        assert panel.di_status_table.item(row, 3).text() == "100 ms"
    assert "Valid" in panel.di_status_table.item(0, 1).toolTip()
    assert not panel.do_on_buttons[0].isEnabled()
    assert calls == [] and panel._worker is None


def test_di_stale_disconnect_and_invalid_map_retain_values_with_age(qtbot, monkeypatch):
    panel, clock, calls = _panel(qtbot, monkeypatch)
    snapshot = _snapshot(_direct_words())
    panel._last_snapshot = snapshot
    panel._render_snapshot(snapshot)
    clock[0] += 0.6
    panel._render_snapshot(snapshot)
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    assert panel.di_status_table.item(0, 3).text() == "700 ms"
    clock[0] += 0.5
    panel._set_connected_ui(False)
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    assert panel.di_status_table.item(0, 3).text() == "1200 ms"
    panel._render_snapshot(None)
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    assert calls == [] and panel._worker is None


def test_unavailable_di_does_not_invent_off_and_localizes(qtbot, monkeypatch):
    panel, _clock, calls = _panel(qtbot, monkeypatch)
    panel._render_snapshot(None)
    assert panel.di_status_table.item(15, 0).text() == "DI16"
    assert panel.di_status_table.item(15, 1).text() == "—"
    assert panel.di_status_table.item(15, 2).text() == "Unavailable"
    assert panel.di_status_table.item(15, 3).text() == "—"
    panel.set_language("th")
    assert panel.di_status_table.item(15, 2).text() == "ไม่มีข้อมูล"
    assert panel.di_status_table.horizontalHeaderItem(0).text() == "ช่อง DI"
    assert calls == []


def test_invalid_di_quality_does_not_replace_last_confirmed_bits(qtbot, monkeypatch):
    panel, clock, calls = _panel(qtbot, monkeypatch)
    words = _direct_words()
    panel._render_snapshot(_snapshot(words))
    words[4], words[71] = 0, 0
    clock[0] += 0.1
    panel._render_snapshot(_snapshot(words))
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    words[71] = 1
    panel._render_snapshot(_snapshot(words))
    assert panel.di_status_table.item(0, 1).text() == "OFF"
    assert panel.di_status_table.item(0, 2).text() == "Fresh"
    assert calls == []


def test_di_refresh_has_sixteen_rows_and_keeps_only_four_do_controls_read_only(qtbot, monkeypatch):
    panel, _clock, calls = _panel(qtbot, monkeypatch)
    panel.resize(1280, 800)
    snapshot = _snapshot(_direct_words())
    panel._last_snapshot = snapshot
    panel._render_snapshot(snapshot)
    panel._refresh_frame_age()
    panel.show()
    qtbot.wait(10)

    assert panel.di_status_table.rowCount() == 16
    assert panel.di_status_table.verticalScrollBar().maximum() > 0
    assert panel.digital_table.rowCount() == 4
    assert len(panel.do_on_buttons) == len(panel.do_off_buttons) == 4
    assert all(panel.digital_table.isColumnHidden(column) for column in (1, 2, 3))
    assert all(
        not button.accessibleName().startswith("DO5 ")
        for button in panel.digital_table.findChildren(panel_ui.QPushButton)
    )
    assert panel.di_status_table.item(4, 0).text() == "DI5"
    assert panel.di_status_table.item(15, 0).text() == "DI16"
    assert calls == [] and panel._worker is None


def test_digital_io_sections_do_not_overlap_and_keep_all_channels_reachable(qtbot):
    app = QApplication.instance()
    previous_stylesheet = app.styleSheet()
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.resize(1280, 900)

    try:
        app.setStyleSheet(build_stylesheet("Segoe UI"))
        panel.show()
        qtbot.wait(20)

        def assert_do_image_header_fits():
            image_header = panel.digital_table.horizontalHeaderItem(4)
            header = panel.digital_table.horizontalHeader()
            expected_width = max(
                160,
                header.fontMetrics().horizontalAdvance(image_header.text()) + 24,
            )
            assert panel.digital_table.columnWidth(4) >= expected_width

        assert_do_image_header_fits()

        outer_title_height = panel.digital_group.fontMetrics().height()
        assert panel.di_status_group.geometry().top() >= outer_title_height + 8
        di_title_height = panel.di_status_group.fontMetrics().height()
        assert panel.di_status_table.geometry().top() >= di_title_height + 8

        di_last_item = panel.di_status_table.item(15, 0)
        assert panel.di_status_table.rowCount() == 16
        assert panel.di_status_table.verticalScrollBar().maximum() > 0
        panel.di_status_table.scrollToItem(di_last_item)
        qtbot.wait(1)
        assert panel.di_status_table.viewport().rect().contains(
            panel.di_status_table.visualItemRect(di_last_item)
        )

        do_table_origin = panel.digital_table.mapTo(panel, QPoint(0, 0))
        assert do_table_origin.y() + panel.digital_table.height() <= panel.height()
        do_last_item = panel.digital_table.item(3, 0)
        assert panel.digital_table.viewport().rect().contains(
            panel.digital_table.visualItemRect(do_last_item)
        )
        assert len(panel.do_on_buttons) == len(panel.do_off_buttons) == 4

        panel.set_language("th")
        assert_do_image_header_fits()
    finally:
        app.setStyleSheet(previous_stylesheet)


def test_pending_di_layout_refresh_is_cancelled_with_panel_lifetime():
    app = QApplication.instance()
    panel = DirectPsocPanel()
    destroyed = []
    panel.destroyed.connect(lambda: destroyed.append(True))

    panel.di_status_table.setStyleSheet("font-size: 11pt;")
    panel.deleteLater()
    QCoreApplication.sendPostedEvents(panel, QEvent.Type.DeferredDelete)
    app.processEvents()

    assert destroyed
