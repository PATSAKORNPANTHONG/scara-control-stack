from __future__ import annotations

import time

import pytest
from scara_studio.opcua_monitor import (
    MONITOR_FRAME_WORDS,
    decode_monitor_frame,
)
from scara_studio.opcua_worker import OpcUaReadOnlyMonitorWorker
from scara_studio.protocol import RUNTIME_MAGIC, RUNTIME_VERSION, ControlResult


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _frame_words(generation: int = 2) -> list[int]:
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=55,
        session_id=0,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=0,
        tool_fingerprint=0,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
    ).to_snapshot_words(2)
    runtime = [0] * 64
    runtime[0:4] = [RUNTIME_MAGIC, RUNTIME_VERSION, 0, 2]
    _put_u32(runtime, 4, 55)
    runtime[16] = 0xFFFF
    runtime[24] = 0xFFFF
    runtime[62:64] = [0, 2]
    legacy = [0] * 112
    legacy[0:2] = [0x5343, 2]
    legacy[102:106] = [10, 20, 30, 40]
    legacy[106:109] = [50, 60, 70]
    legacy[109] = 5
    words = [0] * MONITOR_FRAME_WORDS
    words[0:4] = [0x534F, 1, (generation >> 16) & 0xFFFF, generation & 0xFFFF]
    words[4:40] = control
    words[40:104] = runtime
    words[104:216] = legacy
    words[216:218] = words[2:4]
    return words


class _FakeSession:
    def __init__(self, frame):
        self.frame = frame
        self.closed = False
        self.read_count = 0

    async def connect(self):
        return self.frame

    async def read_frame(self):
        self.read_count += 1
        return self.frame

    async def close(self):
        self.closed = True


def test_worker_construction_is_disconnected_and_exposes_only_read_only_transport(qtbot):
    created = []

    def factory(endpoint):
        created.append(endpoint)
        return _FakeSession(decode_monitor_frame(_frame_words(), received_monotonic_s=time.monotonic()))

    worker = OpcUaReadOnlyMonitorWorker(session_factory=factory)

    assert not worker.isRunning()
    assert created == []
    assert worker._write_gate is None
    assert worker._settings_write_gate is None
    with pytest.raises(RuntimeError, match="connect_opcua"):
        worker.connect_extension("127.0.0.1")
    with pytest.raises(RuntimeError, match="legacy Modbus"):
        worker.connect_legacy("127.0.0.1")
    assert worker.queue_extension_request(object()) is False
    assert worker.queue_settings_request(object()) is False
    assert worker.read_settings_snapshot() is False
    assert worker.capture_installation_profile("machine", "profile.json") is False


def test_worker_emits_status_and_best_effort_telemetry_from_one_session(qtbot):
    sessions = []

    def factory(endpoint):
        session = _FakeSession(
            decode_monitor_frame(_frame_words(), received_monotonic_s=time.monotonic())
        )
        sessions.append(session)
        return session

    worker = OpcUaReadOnlyMonitorWorker(poll_interval_ms=100, session_factory=factory)
    statuses = []
    telemetry = []
    states = []
    legacy_states = []
    worker.status_received.connect(statuses.append)
    worker.telemetry_received.connect(telemetry.append)
    worker.connection_state.connect(states.append)
    worker.legacy_connection_state.connect(legacy_states.append)
    worker.connect_opcua("opc.tcp://127.0.0.1:4840")

    assert sessions == []
    worker.start()
    qtbot.waitUntil(lambda: len(statuses) >= 2 and len(telemetry) >= 2, timeout=3000)

    first, repeated = statuses[0], statuses[-1]
    assert first.control.boot_id == repeated.runtime.boot_id == 55
    assert first.generation_changed_monotonic_s == repeated.generation_changed_monotonic_s
    assert first.control_generation_changed_monotonic_s == repeated.control_generation_changed_monotonic_s
    assert repeated.snapshot_age_ms(time.monotonic()) >= 80
    assert telemetry[0].snapshot_atomic is False
    assert telemetry[-1].snapshot_atomic is False
    assert telemetry[-1].ina[0].quality.sample_age_ms >= telemetry[0].ina[0].quality.sample_age_ms + 80
    assert "connected · read-only" in states
    assert "connected · legacy read-only · best-effort snapshot" in legacy_states
    assert sessions[0].read_count >= 1

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.disconnect_extension()
    qtbot.waitUntil(lambda: not worker.isRunning(), timeout=3000)
    qtbot.waitUntil(
        lambda: states[-1:] == ["disconnected"]
        and legacy_states[-1:] == ["disconnected"],
        timeout=3000,
    )
    assert sessions[0].closed
    assert states[-1] == "disconnected"
    assert legacy_states[-1] == "disconnected"
    assert not worker.isRunning()


def test_worker_error_finishes_session_and_allows_explicit_reconnect(qtbot):
    attempt = [0]
    sessions = []

    class _FailingSession(_FakeSession):
        async def connect(self):
            raise RuntimeError("simulated server detail that must not be surfaced")

    def factory(endpoint):
        attempt[0] += 1
        if attempt[0] == 1:
            session = _FailingSession(None)
        else:
            session = _FakeSession(
                decode_monitor_frame(_frame_words(), received_monotonic_s=time.monotonic())
            )
        sessions.append(session)
        return session

    worker = OpcUaReadOnlyMonitorWorker(poll_interval_ms=100, session_factory=factory)
    errors = []
    statuses = []
    worker.error_message.connect(errors.append)
    worker.status_received.connect(statuses.append)

    worker.connect_opcua("opc.tcp://localhost:4840")
    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.start()
    qtbot.waitUntil(lambda: not worker.isRunning(), timeout=3000)

    assert not worker.isRunning()
    assert sessions[0].closed
    assert len(errors) == 1
    assert "simulated server detail" not in errors[0]
    assert errors[0] == "OPC UA monitor failed (RuntimeError)."

    worker.connect_opcua("opc.tcp://127.0.0.1:4840/SCARA")
    worker.start()
    qtbot.waitUntil(lambda: len(statuses) >= 1, timeout=3000)
    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.stop_monitor()
    qtbot.waitUntil(lambda: not worker.isRunning(), timeout=3000)

    assert attempt[0] == 2
    assert sessions[1].closed
    assert not worker.isRunning()


def test_worker_rejects_credentials_and_non_loopback_endpoints_before_start(qtbot):
    worker = OpcUaReadOnlyMonitorWorker(session_factory=lambda endpoint: None)

    with pytest.raises(ValueError, match="localhost"):
        worker.connect_opcua("opc.tcp://192.168.1.44:4840")
    with pytest.raises(ValueError, match="credentials"):
        worker.connect_opcua("opc.tcp://user:password@127.0.0.1:4840")

    assert not worker.isRunning()

