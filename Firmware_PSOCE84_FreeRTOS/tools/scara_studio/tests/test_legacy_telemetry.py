from __future__ import annotations

from dataclasses import replace

import pytest
import scara_studio.legacy_monitor_worker as worker_module
from PySide6.QtGui import QImage

from scara_studio.legacy_monitor_worker import LegacyTelemetryWorker
from scara_studio.legacy_telemetry import (
    LEGACY_STATUS_MAGIC,
    LEGACY_STATUS_WORDS,
    LegacyTelemetryError,
    ReadOnlyLegacyTelemetry,
    decode_legacy_telemetry,
)
from scara_studio.ui.legacy_telemetry_view import (
    TREND_REPAINT_INTERVAL_MS,
    TREND_SAMPLE_CAPACITY,
    LegacyTelemetryView,
    TelemetryTrendPlot,
)


def _put_u32(words: list[int], offset: int, value: int) -> None:
    raw = value & 0xFFFF_FFFF
    words[offset] = raw >> 16
    words[offset + 1] = raw & 0xFFFF


def _put_i32(words: list[int], offset: int, value: int) -> None:
    _put_u32(words, offset, value)


def legacy_words(*, gateway_map_version: int = 5) -> list[int]:
    words = [0] * LEGACY_STATUS_WORDS
    words[0:10] = [LEGACY_STATUS_MAGIC, 2, 12, 0, 3, 0, 7, 0, 44, 0]
    for axis, actual in enumerate((-123456, 234567, -3)):
        _put_i32(words, 10 + 2 * axis, actual)
        _put_i32(words, 16 + 2 * axis, actual + 100)
    words[22:28] = [120, 0xFFFF, 30, 1, 1, 0]
    words[28:36] = [7, 0, 0, 7, 0, 0x8001, 0x0005, 0x003F]
    words[42] = 11
    words[48:56] = [100, 200, 300, 400, 0, 10000, 4000, 20000]

    # Three INA channels: signed mA×1000, bus mV, power mW×1000.
    _put_i32(words, 57, 12345)
    _put_i32(words, 59, -1234)
    _put_i32(words, 61, 500)
    words[63:66] = [24000, 25000, 26000]
    for offset, value in ((66, 1_234_567), (68, 2_345_678), (70, 3_456_789)):
        _put_u32(words, offset, value)

    # AI engineering: unsigned mV for channels 1–2, signed mA×1000 for 3–4.
    _put_u32(words, 72, 12_000)
    _put_u32(words, 74, 24_000)
    _put_i32(words, 76, -3_500)
    _put_i32(words, 78, 4_500)
    for channel in range(4):
        _put_u32(words, 80 + channel * 2, 10_000 + channel)
    words[88:92] = [5, 1, 3, 15]
    words[92:95] = [5, 3, 9]
    words[95:98] = [8, 12, 4]
    words[98:102] = [5, 5, 1, 9]
    words[102:106] = [10, 20, 30, 40]
    words[106:109] = [50, 60, 70]
    words[109:112] = [gateway_map_version, 0x0042, 25]
    return words


def test_decoder_maps_legacy_image_using_st_offsets_and_signed_values():
    status = decode_legacy_telemetry(legacy_words(), received_monotonic_s=12.5)

    assert status.received_monotonic_s == 12.5
    assert status.state == 3
    assert status.accepted_sequence == 12
    assert status.sequence == 44
    assert status.axes[0].actual_counts == -123456
    assert status.axes[1].target_counts == 234667
    assert status.axes[1].speed_rpm == -1
    assert status.digital_inputs == 0x8001
    assert status.digital_outputs == 0x0005
    assert status.ai_engineering == (12000, 24000, -3500, 4500)
    assert status.ao_command == (0, 10000, 4000, 20000)
    assert status.ao_applied == (10000, 10001, 10002, 10003)
    assert status.ina[0].current_ma == pytest.approx(12.345)
    assert status.ina[1].current_ma == pytest.approx(-1.234)
    assert status.ina[2].bus_voltage_v == pytest.approx(26.0)
    assert status.ina[1].power_mw == pytest.approx(2345.678)
    assert status.ina[0].quality.valid is True
    assert status.ina[0].quality.calibrated is True
    assert status.ina[2].quality.stale is True
    assert status.ina[0].quality.sample_age_ms == 50
    assert status.ai_quality[3].over_range is True
    assert status.quality_metadata_available
    assert status.snapshot_atomic is False


def test_quality_and_age_remain_unknown_when_gateway_version_does_not_support_them():
    status = decode_legacy_telemetry(legacy_words(gateway_map_version=4))

    assert not status.quality_metadata_available
    assert status.ina[0].quality.valid is None
    assert status.ina[0].quality.calibrated is None
    assert status.ina[0].quality.sample_age_ms is None
    assert status.ai_quality[0].valid is None


@pytest.mark.parametrize(
    "words,reason",
    [
        ([0] * (LEGACY_STATUS_WORDS - 1), "exactly 112"),
        ([0] * LEGACY_STATUS_WORDS, "map/version mismatch"),
    ],
)
def test_decoder_rejects_wrong_length_or_signature(words, reason):
    with pytest.raises(LegacyTelemetryError, match=reason):
        decode_legacy_telemetry(words)


def test_decoder_rejects_non_word_values():
    words = legacy_words()
    words[10] = True
    with pytest.raises(LegacyTelemetryError, match="invalid WORD"):
        decode_legacy_telemetry(words)


class FakeLegacyTransport:
    def __init__(self, words=None, connect_error=None):
        self.words = words or legacy_words()
        self.connect_error = connect_error
        self.connect_calls = 0
        self.close_calls = 0
        self.read_calls: list[tuple[int, int]] = []

    def connect(self):
        self.connect_calls += 1
        if self.connect_error:
            raise OSError(self.connect_error)

    def close(self):
        self.close_calls += 1

    def read_input_registers(self, offset, count):
        self.read_calls.append((offset, count))
        return tuple(self.words[offset : offset + count])


def test_service_is_explicit_read_only_and_uses_one_fc04_status_read():
    transport = FakeLegacyTransport()
    service = ReadOnlyLegacyTelemetry(transport, clock=lambda: 7.25)

    assert not service.connected
    assert not hasattr(service, "write_control_request")
    assert transport.connect_calls == 0
    assert transport.read_calls == []
    with pytest.raises(LegacyTelemetryError, match="connect explicitly"):
        service.poll()

    snapshot = service.connect()
    assert service.connected
    assert snapshot.received_monotonic_s == 7.25
    assert transport.read_calls == [(0, 112)]
    assert service.poll().sequence == 44
    assert transport.read_calls == [(0, 112), (0, 112)]
    service.close()
    assert not service.connected
    assert transport.close_calls == 1


def test_service_closes_if_first_status_read_is_incompatible():
    transport = FakeLegacyTransport(words=[0] * LEGACY_STATUS_WORDS)
    service = ReadOnlyLegacyTelemetry(transport)

    with pytest.raises(LegacyTelemetryError, match="map/version mismatch"):
        service.connect()
    assert not service.connected
    assert transport.connect_calls == 1
    assert transport.close_calls == 1


def test_worker_does_not_construct_transport_until_started_and_only_reads(qtbot, monkeypatch):
    transport = FakeLegacyTransport()
    created = []

    def factory(*args):
        created.append(args)
        return transport

    monkeypatch.setattr(worker_module, "LEGACY_MODBUS_TCP_PORT", 1502)
    # This checks startup/stop ownership; a second poll must not race Qt's
    # delivery of the first sample when the full UI suite is under load.
    worker = LegacyTelemetryWorker(client_factory=factory, poll_interval_ms=10000)
    received = []
    worker.telemetry_received.connect(received.append)
    worker.telemetry_received.connect(lambda _status: worker.stop_monitor())

    assert created == []
    worker.start()
    qtbot.waitUntil(worker.isFinished, timeout=2000)

    assert created == [("127.0.0.1", 1502, 1)]
    assert len(received) == 1
    assert transport.connect_calls == 1
    assert transport.read_calls == [(0, 112)]
    assert transport.close_calls == 1


def test_worker_rejects_poll_rates_faster_than_25_hz():
    with pytest.raises(ValueError, match="40..10000"):
        LegacyTelemetryWorker(poll_interval_ms=39)


def test_legacy_view_renders_read_only_io_quality_and_trend_sample(qtbot):
    snapshot = decode_legacy_telemetry(legacy_words(), received_monotonic_s=10.0)
    view = LegacyTelemetryView()
    qtbot.addWidget(view)

    view.set_snapshot(snapshot)

    assert "READ-ONLY" in view.status_label.text()
    assert "not a coherent atomic snapshot" in view.summary.toPlainText()
    assert view.digital_table.item(0, 1).text() == "ON"
    assert view.digital_table.item(1, 2).text() == "OFF"
    assert view.analog_table.item(2, 2).text() == "-3.500 mA"
    assert view.ina_table.item(0, 1).text() == "12.345"
    assert view.trend_plot.sample_count == 1
    assert view.trend_plot._samples[-1].currents_ma == (12.345, None, None)

    view.refresh_freshness(11.6)
    assert "STALE" in view.status_label.text()


def test_legacy_trend_retains_120_seconds_at_maximum_poll_rate(qtbot):
    snapshot = decode_legacy_telemetry(legacy_words(), received_monotonic_s=0.0)
    plot = TelemetryTrendPlot()
    qtbot.addWidget(plot)

    for index in range(TREND_SAMPLE_CAPACITY + 5):
        plot.add_snapshot(replace(snapshot, received_monotonic_s=index / 25.0))

    assert TREND_SAMPLE_CAPACITY == 3000
    assert plot.sample_count == TREND_SAMPLE_CAPACITY
    assert plot._samples[0].timestamp == pytest.approx(5 / 25.0)
    assert plot._samples[-1].timestamp == pytest.approx((TREND_SAMPLE_CAPACITY + 4) / 25.0)


def test_legacy_trend_renders_full_history(qtbot):
    snapshot = decode_legacy_telemetry(legacy_words(), received_monotonic_s=0.0)
    plot = TelemetryTrendPlot()
    plot.resize(1100, 700)
    qtbot.addWidget(plot)
    for index in range(TREND_SAMPLE_CAPACITY):
        plot.add_snapshot(replace(snapshot, received_monotonic_s=index / 25.0))
    image = QImage(1100, 700, QImage.Format.Format_ARGB32_Premultiplied)

    plot.render(image)

    assert not image.isNull()
    assert plot.sample_count == TREND_SAMPLE_CAPACITY


def test_legacy_trend_coalesces_sample_repaints_to_20_hz(qtbot, monkeypatch):
    snapshot = decode_legacy_telemetry(legacy_words(), received_monotonic_s=0.0)
    plot = TelemetryTrendPlot()
    qtbot.addWidget(plot)
    updates = []
    monkeypatch.setattr(plot, "update", lambda: updates.append("paint"))

    for index in range(5):
        plot.add_snapshot(replace(snapshot, received_monotonic_s=index / 25.0))

    assert plot.sample_count == 5
    assert plot._telemetry_repaint_pending
    assert plot._telemetry_repaint_timer.interval() == TREND_REPAINT_INTERVAL_MS == 50
    assert plot._telemetry_repaint_timer.isSingleShot()
    assert plot._telemetry_repaint_timer.isActive()
    assert updates == []

    plot._flush_telemetry_repaint()
    plot._flush_telemetry_repaint()

    assert updates == ["paint"]
    assert not plot._telemetry_repaint_pending
    assert not plot._telemetry_repaint_timer.isActive()


def test_legacy_view_switches_language_without_repolling_or_duplicating_samples(qtbot):
    snapshot = decode_legacy_telemetry(legacy_words(), received_monotonic_s=10.0)
    view = LegacyTelemetryView()
    qtbot.addWidget(view)
    view.set_snapshot(snapshot)

    view.set_language("th")

    assert view.connect_button.text() == "เชื่อมต่อสถานะ I/O เดิม · อ่านอย่างเดียว"
    assert view.ina_table.horizontalHeaderItem(1).text() == "กระแส (mA)"
    assert view.ina_table.item(0, 4).text() == "VALID / ปรับเทียบแล้ว"
    assert view.ina_table.item(0, 1).text() == "12.345"
    assert "สถานะหุ่นยนต์" in view.summary.toPlainText()
    assert "เชื่อมต่อแล้ว" in view.status_label.text()
    assert view.trend_plot.sample_count == 1

    view.set_language("en")
    assert view.ina_table.horizontalHeaderItem(1).text() == "Current mA"
    assert view.ina_table.item(0, 4).text() == "VALID / CALIBRATED"
    assert view.trend_plot.sample_count == 1


@pytest.mark.parametrize("sample_age_ms", (500, 65535))
def test_legacy_view_keeps_aged_ina_value_but_marks_stale_and_gaps_trend(qtbot, sample_age_ms):
    words = legacy_words()
    words[106] = sample_age_ms
    snapshot = decode_legacy_telemetry(words, received_monotonic_s=10.0)
    view = LegacyTelemetryView()
    qtbot.addWidget(view)

    view.set_snapshot(snapshot)

    assert view.ina_table.item(0, 1).text() == "12.345"
    assert view.ina_table.item(0, 4).text() == "VALID / CALIBRATED / STALE"
    assert view.ina_table.item(0, 6).text() == str(sample_age_ms)
    assert view.trend_plot._samples[-1].currents_ma[0] is None


@pytest.mark.parametrize("received,now", [(12.0, 11.0), (float("nan"), 11.0), (10.0, float("inf"))])
def test_legacy_view_fails_closed_for_invalid_freshness_timestamps(qtbot, received, now):
    snapshot = decode_legacy_telemetry(legacy_words(), received_monotonic_s=received)
    view = LegacyTelemetryView()
    qtbot.addWidget(view)
    view.set_snapshot(snapshot)

    view.refresh_freshness(now)

    assert "STALE" in view.status_label.text()
    assert "invalid legacy freshness timestamp" in view.status_label.text()


def test_legacy_view_connect_button_is_opt_in_and_disconnect_button_starts_disabled(qtbot):
    view = LegacyTelemetryView()
    qtbot.addWidget(view)
    requested = []
    view.connect_requested.connect(lambda: requested.append("connect"))

    assert view.connect_button.isEnabled()
    assert not view.disconnect_button.isEnabled()
    assert requested == []

    view.connect_button.click()
    assert requested == ["connect"]
