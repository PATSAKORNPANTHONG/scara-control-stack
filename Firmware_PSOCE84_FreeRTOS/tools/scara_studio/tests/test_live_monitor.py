from __future__ import annotations

import time
from dataclasses import replace

import pytest

import scara_studio.app as app_module
from scara_studio.app import MainWindow
from scara_studio.fingerprints import calibration_fingerprint, calibration_words
from scara_studio.live_monitor import (
    UNAVAILABLE_SNAPSHOT_AGE_MS,
    LiveStatus,
    LiveStatusError,
    ReadOnlyLiveMonitor,
)
from scara_studio.monitor_worker import ReadOnlyMonitorWorker
from scara_studio.psoc_direct import DirectPsocSnapshot
from scara_studio.protocol import (
    RUNTIME_FLAG_FEEDBACK_FRESH,
    RUNTIME_FLAG_POSE_VALID,
    CalibrationProfileSnapshot,
    ControlResult,
    RuntimeSnapshot,
)
from scara_studio.read_only_worker import SharedReadOnlyMonitorWorker


def status_pair(*, boot_id: int = 55, session_id: int = 0,
                revision: int = 0, crc: int = 0,
                calibration_fingerprint: int = 0,
                tool_fingerprint: int = 0):
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=boot_id,
        session_id=session_id,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=revision,
        active_crc32=crc,
        calibration_fingerprint=calibration_fingerprint,
        tool_fingerprint=tool_fingerprint,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=boot_id,
        session_id=session_id,
        run_id=0,
        program_revision=revision,
        image_crc32=crc,
        program_state=0,
        action_phase=0,
        active_pc=0xFFFF,
        instruction_count=0,
        source_ordinal=0,
        occurrence_ordinal=0,
        action_id=0,
        last_completed_pc=0xFFFF,
        last_action_result=0,
        completed_action_id=0,
        error=0,
        controller_reject_reason=0,
        controller_fault_word=0,
        command_owner=0,
        elapsed_run_ms=0,
        elapsed_action_ms=0,
        heartbeat_age_ms=0,
        pose_um=(0, 0, 0),
        calibration_fingerprint=calibration_fingerprint,
        tool_fingerprint=tool_fingerprint,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0xFFFF_FFFF,
        uptime_ms=100,
    )
    return control, runtime


def _count_control_snapshot(received: float) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[99] = 0b111
    words[106:109] = [1, 1, 1]
    words[120] = 0
    return DirectPsocSnapshot(
        tuple(words),
        (0, 0, 0, 0),
        received,
        input_word_received_monotonic_s=(received,) * len(words),
    )


def sample_profile_snapshot():
    config = {
        "link1_cm": 10.0, "link2_cm": 10.0, "motor_counts_per_rev": 1000,
        "gear_j1": 1.0, "gear_j2": 1.0, "zero_j1_count": 0, "zero_j2_count": 0,
        "j1_count_sign": 1, "j2_count_sign": 1,
        "j1_min_deg": -90.0, "j1_max_deg": 90.0,
        "j2_min_deg": -90.0, "j2_max_deg": 90.0,
        "j2_comp_enabled": False, "j1_comp_reference_count": 1,
        "j2_compensation_count": 0, "z_pitch_mm": 8.0, "z_gear": 1.0,
        "z_zero_count": 0, "z_count_sign": 1, "z_min_count": -1000,
        "z_max_count": 1000, "home_offset_counts": [0, 0, 0],
        "synchronized_arrival": False,
    }
    vector = calibration_words(config)
    return CalibrationProfileSnapshot(
        generation=2,
        boot_id=55,
        calibration_fingerprint=calibration_fingerprint(config),
        calibration_words=vector,
    )


def valid_worker_request(operation, request_id):
    from scara_studio.protocol import ControlRequest, Operation

    fields = {"operation": operation, "request_id": request_id}
    if operation == Operation.HELLO:
        fields["boot_id"] = 0
        fields["session_id"] = 5
    else:
        fields["boot_id"] = 55
        fields["session_id"] = 5
    if operation == Operation.UPLOAD_CHUNK:
        fields.update(
            upload_id=7,
            program_revision=3,
            total_image_words=40,
            image_crc32=0x12345678,
            chunk_words=(request_id & 0xFFFF,) * 40,
        )
    elif operation == Operation.RUN:
        fields.update(run_id=11, program_revision=3, image_crc32=0x12345678)
    elif operation in (Operation.STEP, Operation.PAUSE, Operation.RESUME,
                       Operation.STOP, Operation.RESET_RUN):
        fields.update(run_id=11)
    elif operation in (Operation.BEGIN_UPLOAD, Operation.COMMIT_UPLOAD):
        fields.update(upload_id=7, program_revision=3, total_image_words=40, image_crc32=0x12345678)
    elif operation == Operation.CANCEL_UPLOAD:
        fields.update(upload_id=7)
    return ControlRequest(**fields)


class FakeReadOnlyTransport:
    def __init__(self, pair=None, connect_error=None):
        self.pair = pair or status_pair()
        self.connect_error = connect_error
        self.connect_calls = 0
        self.close_calls = 0
        self.read_calls = 0

    def connect(self):
        self.connect_calls += 1
        if self.connect_error:
            raise OSError(self.connect_error)

    def close(self):
        self.close_calls += 1

    def read_extension_snapshot(self):
        self.read_calls += 1
        return self.pair


def test_monitor_construction_is_disconnected_and_read_only():
    transport = FakeReadOnlyTransport()
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 12.5)
    assert not monitor.connected
    assert transport.connect_calls == transport.read_calls == 0
    assert not hasattr(monitor, "write_control_request")
    with pytest.raises(LiveStatusError, match="call connect explicitly"):
        monitor.poll()


def test_explicit_connect_performs_one_coherent_status_read():
    transport = FakeReadOnlyTransport()
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 12.5)
    snapshot = monitor.connect()
    assert monitor.connected
    assert transport.connect_calls == 1
    assert transport.read_calls == 1
    assert snapshot.runtime.boot_id == 55
    assert snapshot.received_monotonic_s == 12.5
    assert snapshot.control_snapshot_best_effort


def test_snapshot_age_tracks_generation_changes_not_successful_transport_reads():
    now = [10.0]
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((replace(control, snapshot_generation=2), runtime))
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: now[0])
    first = monitor.connect()
    assert first.snapshot_age_ms(10.0) == 0

    now[0] = 11.0
    repeated = monitor.poll()
    assert repeated.received_monotonic_s == 11.0
    assert repeated.snapshot_age_ms(11.0) == 1000

    control, runtime = transport.pair
    transport.pair = control, replace(runtime, generation=4)
    now[0] = 11.2
    advanced = monitor.poll()
    # The runtime window advanced, but the lease/control window did not.
    # Combined freshness follows the older of the two publications.
    assert advanced.snapshot_age_ms(11.2) == pytest.approx(1200)
    assert advanced.snapshot_age_ms(11.7) == pytest.approx(1700)

    transport.pair = replace(control, snapshot_generation=4), replace(runtime, generation=6)
    now[0] = 11.8
    both_advanced = monitor.poll()
    assert both_advanced.snapshot_age_ms(11.8) == 0
    assert both_advanced.snapshot_age_ms(12.3) == pytest.approx(500)


def test_monitor_rejects_generation_rollback_and_boot_change_without_reconnect():
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((control, replace(runtime, generation=4)))
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    monitor.connect()

    transport.pair = control, replace(runtime, generation=2)
    with pytest.raises(LiveStatusError, match="generation moved backwards"):
        monitor.poll()

    transport.pair = status_pair(boot_id=56)
    with pytest.raises(LiveStatusError, match="boot identity changed"):
        monitor.poll()


def test_monitor_rejects_control_generation_rollback_without_reconnect():
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((replace(control, snapshot_generation=4), runtime))
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    monitor.connect()

    transport.pair = replace(control, snapshot_generation=2), runtime
    with pytest.raises(LiveStatusError, match="control generation moved backwards"):
        monitor.poll()


@pytest.mark.parametrize("generation", [0, 1, -2, 0x1_0000_0000, True])
def test_monitor_rejects_invalid_runtime_publication_generation(generation):
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((control, replace(runtime, generation=generation)))
    monitor = ReadOnlyLiveMonitor(transport)

    with pytest.raises(LiveStatusError, match="runtime generation"):
        monitor.connect()
    assert not monitor.connected


@pytest.mark.parametrize("generation", [0, 1, -2, 0x1_0000_0000, True])
def test_monitor_rejects_invalid_control_publication_generation(generation):
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((
        replace(control, snapshot_generation=generation), runtime,
    ))
    monitor = ReadOnlyLiveMonitor(transport)

    with pytest.raises(LiveStatusError, match="control generation"):
        monitor.connect()
    assert not monitor.connected


def test_monitor_rejects_capabilities_without_control_publication_guard():
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((replace(control, capabilities=1), runtime))
    monitor = ReadOnlyLiveMonitor(transport)

    with pytest.raises(LiveStatusError, match="require a guarded control snapshot"):
        monitor.connect()
    assert not monitor.connected


def test_rejected_mixed_generation_pair_does_not_poison_either_window_history():
    now = [1.0]
    control, runtime = status_pair()
    transport = FakeReadOnlyTransport((replace(control, snapshot_generation=4), runtime))
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: now[0])
    monitor.connect()

    # Runtime advanced, but control rolled back. Reject the pair without
    # committing the runtime's generation as the new baseline.
    transport.pair = replace(control, snapshot_generation=2), replace(runtime, generation=4)
    now[0] = 1.5
    with pytest.raises(LiveStatusError, match="control generation moved backwards"):
        monitor.poll()

    # Both next values are valid relative to the last accepted pair. Their age
    # must start at this successful observation, not at the rejected read.
    transport.pair = replace(control, snapshot_generation=6), replace(runtime, generation=4)
    now[0] = 2.0
    accepted = monitor.poll()
    assert accepted.snapshot_age_ms(2.0) == 0
    assert accepted.generation_changed_monotonic_s == 2.0
    assert accepted.control_generation_changed_monotonic_s == 2.0


def test_future_snapshot_time_is_reported_as_unavailable_age():
    control, runtime = status_pair()
    status = LiveStatus(
        control,
        runtime,
        received_monotonic_s=12.0,
        generation_changed_monotonic_s=12.0,
        control_generation_changed_monotonic_s=12.0,
    )

    assert status.snapshot_age_ms(11.0) == UNAVAILABLE_SNAPSHOT_AGE_MS


def test_explicit_reconnect_accepts_new_boot_and_resets_generation_history():
    transport = FakeReadOnlyTransport()
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    monitor.connect()

    transport.pair = status_pair(boot_id=56)
    with pytest.raises(LiveStatusError, match="boot identity changed"):
        monitor.poll()

    monitor.close()
    recovered = monitor.connect()

    assert recovered.runtime.boot_id == 56
    assert recovered.snapshot_age_ms(1.0) == 0
    assert transport.connect_calls == 2
    assert transport.read_calls == 3
    assert transport.close_calls == 1


@pytest.mark.parametrize(
    "control,runtime,reason",
    [
        (replace(status_pair()[0], boot_id=56), status_pair()[1], "boot identity"),
        (replace(status_pair()[0], session_id=9), status_pair()[1], "session identity"),
        (replace(status_pair()[0], active_revision=3), status_pair()[1], "program identity"),
        (status_pair()[0], replace(status_pair()[1], image_crc32=42), "program identity"),
        (replace(status_pair()[0], calibration_fingerprint=1), status_pair()[1], "calibration fingerprint"),
        (replace(status_pair()[0], tool_fingerprint=1), status_pair()[1], "tool fingerprint"),
    ],
)
def test_inconsistent_runtime_and_control_identity_is_rejected(control, runtime, reason):
    transport = FakeReadOnlyTransport((control, runtime))
    monitor = ReadOnlyLiveMonitor(transport)
    with pytest.raises(LiveStatusError, match=reason):
        monitor.connect()
    assert not monitor.connected
    assert transport.close_calls == 1


def test_transport_failure_closes_connection_and_never_retries_implicitly():
    transport = FakeReadOnlyTransport(connect_error="offline")
    monitor = ReadOnlyLiveMonitor(transport)
    with pytest.raises(OSError, match="offline"):
        monitor.connect()
    assert not monitor.connected
    assert transport.connect_calls == 1
    assert transport.close_calls == 1
    assert transport.read_calls == 0


def test_close_is_explicit_and_idempotently_marks_disconnected():
    transport = FakeReadOnlyTransport()
    monitor = ReadOnlyLiveMonitor(transport)
    monitor.connect()
    monitor.close()
    assert not monitor.connected
    assert transport.close_calls == 1


def test_qt_monitor_worker_creates_and_closes_transport_only_after_start(qtbot):
    transport = FakeReadOnlyTransport()
    created = []

    def factory(*args):
        created.append(args)
        return transport

    worker = ReadOnlyMonitorWorker(
        host="192.168.1.50",
        port=1603,
        unit_id=7,
        client_factory=factory,
        poll_interval_ms=100,
    )
    worker.status_received.connect(lambda _status: worker.stop_monitor())
    assert created == []
    worker.start()
    qtbot.waitUntil(worker.isFinished, timeout=2000)

    assert created == [("192.168.1.50", 1603, 7)]
    assert transport.connect_calls == 1
    assert transport.read_calls == 1
    assert transport.close_calls == 1


def test_qt_monitor_worker_stops_after_poll_error_and_closes_transport(qtbot):
    class FailsOnSecondRead(FakeReadOnlyTransport):
        def read_extension_snapshot(self):
            self.read_calls += 1
            if self.read_calls == 2:
                raise OSError("link lost")
            return self.pair

    transport = FailsOnSecondRead()
    statuses = []
    errors = []
    states = []
    worker = ReadOnlyMonitorWorker(
        client_factory=lambda *_: transport,
        poll_interval_ms=100,
    )
    worker.status_received.connect(statuses.append)
    worker.error_message.connect(errors.append)
    worker.connection_state.connect(states.append)

    worker.start()
    qtbot.waitUntil(worker.isFinished, timeout=2000)

    assert len(statuses) == 1
    # Thread completion can precede delivery of its queued Qt error signal.
    qtbot.waitUntil(lambda: bool(errors), timeout=2000)
    assert errors == ["Read-only status poll failed: link lost"]
    assert states == ["connected · read-only", "disconnected"]
    assert transport.read_calls == 2
    assert transport.close_calls == 1


def test_shared_worker_serializes_extension_and_legacy_reads(qtbot):
    import threading
    import time

    class TransactionGuard:
        def __init__(self):
            self.lock = threading.Lock()
            self.active = 0
            self.maximum_active = 0
            self.clients = []

        def enter(self, port):
            with self.lock:
                self.active += 1
                self.maximum_active = max(self.maximum_active, self.active)
                self.clients.append(port)
            time.sleep(0.005)
            with self.lock:
                self.active -= 1

    guard = TransactionGuard()

    class Client:
        def __init__(self, _host, port, _unit):
            self.port = port
            self.closed = False

        def connect(self):
            pass

        def close(self):
            self.closed = True

        def read_extension_snapshot(self):
            guard.enter(self.port)
            return status_pair()

        def read_input_registers(self, _offset, count):
            guard.enter(self.port)
            words = [0] * count
            words[0:2] = [0x5343, 2]
            words[109] = 5
            return tuple(words)

        def write_control_request(self, _request):
            raise AssertionError("Read-only worker must never issue Modbus writes")

    clients = []

    def factory(host, port, unit):
        client = Client(host, port, unit)
        clients.append(client)
        return client

    worker = SharedReadOnlyMonitorWorker(
        extension_poll_interval_ms=100,
        legacy_poll_interval_ms=40,
        client_factory=factory,
    )
    assert not hasattr(worker, "write_control_request")
    live_statuses = []
    telemetry = []
    extension_states = []
    legacy_states = []
    worker.status_received.connect(live_statuses.append)
    worker.telemetry_received.connect(telemetry.append)
    worker.connection_state.connect(extension_states.append)
    worker.legacy_connection_state.connect(legacy_states.append)

    worker.connect_extension("127.0.0.1", 1503, 1)
    worker.connect_legacy("127.0.0.1", 1502, 1)
    assert clients == []  # requesting/constructing the worker opens no sockets
    worker.start()

    qtbot.waitUntil(
        lambda: len(live_statuses) >= 2 and len(telemetry) >= 2,
        timeout=3000,
    )
    worker.disconnect_extension()
    qtbot.waitUntil(lambda: "disconnected" in extension_states, timeout=1000)
    assert worker.isRunning()  # disconnecting one service leaves the other alive
    assert "connected · legacy read-only · best-effort snapshot" in legacy_states
    telemetry_count_after_extension_disconnect = len(telemetry)
    qtbot.waitUntil(
        lambda: len(telemetry) > telemetry_count_after_extension_disconnect,
        timeout=1000,
    )
    worker.disconnect_legacy()
    qtbot.waitUntil(lambda: "disconnected" in legacy_states, timeout=1000)
    assert guard.maximum_active == 1
    assert set(guard.clients) == {1502, 1503}

    worker.stop_monitor()
    assert worker.wait(2000)
    assert len(clients) == 2
    assert all(client.closed for client in clients)


def test_shared_worker_isolates_endpoint_failure_and_reconnects_only_failed_service(qtbot):
    class Client:
        def __init__(self, _host, port, _unit):
            self.port = port
            self.extension_reads = 0
            self.legacy_reads = 0
            self.closed = False

        def connect(self):
            pass

        def close(self):
            self.closed = True

        def read_extension_snapshot(self):
            self.extension_reads += 1
            if self.extension_reads > 1:
                raise OSError("fake extension endpoint dropped")
            return status_pair()

        def read_input_registers(self, _offset, count):
            self.legacy_reads += 1
            words = [0] * count
            words[0:2] = [0x5343, 2]
            words[109] = 5
            return tuple(words)

    clients = []

    def factory(host, port, unit):
        client = Client(host, port, unit)
        clients.append(client)
        return client

    worker = SharedReadOnlyMonitorWorker(
        extension_poll_interval_ms=100,
        legacy_poll_interval_ms=40,
        client_factory=factory,
    )
    live_statuses = []
    telemetry = []
    extension_errors = []
    extension_states = []
    worker.status_received.connect(live_statuses.append)
    worker.telemetry_received.connect(telemetry.append)
    worker.error_message.connect(extension_errors.append)
    worker.connection_state.connect(extension_states.append)

    worker.connect_extension("127.0.0.1", 1503, 1)
    worker.connect_legacy("127.0.0.1", 1502, 1)
    worker.start()
    qtbot.waitUntil(
        lambda: bool(extension_errors) and len(telemetry) >= 3 and "disconnected" in extension_states,
        timeout=3000,
    )

    assert "disconnected" in extension_states
    assert worker.isRunning()
    legacy_reads_before_reconnect = clients[1].legacy_reads
    worker.connect_extension("127.0.0.1", 1503, 1)
    qtbot.waitUntil(lambda: len(live_statuses) >= 2, timeout=1000)
    qtbot.waitUntil(lambda: clients[1].legacy_reads > legacy_reads_before_reconnect, timeout=1000)
    assert len(clients) == 3
    assert clients[0].closed
    assert not clients[1].closed

    worker.stop_monitor()
    assert worker.wait(2000)
    assert all(client.closed for client in clients)


def test_shared_worker_captures_profile_only_after_explicit_read_only_request(qtbot, tmp_path):
    snapshot = sample_profile_snapshot()

    class Client:
        def __init__(self):
            self.profile_reads = 0
            self.closed = False

        def connect(self):
            pass

        def close(self):
            self.closed = True

        def read_extension_snapshot(self):
            return status_pair()

        def read_installation_profile_snapshot(self):
            self.profile_reads += 1
            return snapshot

        def write_control_request(self, _request):
            raise AssertionError("Installation profile capture must never issue FC16")

    client = Client()
    worker = SharedReadOnlyMonitorWorker(
        extension_poll_interval_ms=500,
        client_factory=lambda *_args: client,
    )
    states = []
    captured = []
    errors = []
    worker.connection_state.connect(states.append)
    worker.installation_profile_received.connect(lambda path, profile: captured.append((path, profile)))
    worker.installation_profile_error.connect(errors.append)

    assert not worker.capture_installation_profile("SCARA-LAB-01", str(tmp_path / "profile.json"))
    worker.connect_extension("127.0.0.1", 1503, 1)
    worker.start()
    qtbot.waitUntil(lambda: any(state.startswith("connected") for state in states), timeout=1000)
    assert client.profile_reads == 0  # A connection alone never exports calibration.

    destination = str(tmp_path / "profile.installation.json")
    assert worker.capture_installation_profile("SCARA-LAB-01", destination)
    qtbot.waitUntil(lambda: bool(captured) or bool(errors), timeout=1000)
    assert errors == []
    assert client.profile_reads == 1
    assert captured[0][0] == destination
    assert captured[0][1]["machine_id"] == "SCARA-LAB-01"
    assert captured[0][1]["tool_configuration"]["status"] == "not_commissioned"

    worker.stop_monitor()
    assert worker.wait(2000)
    assert client.closed


def test_opcua_frame_never_enables_installation_profile_export(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._monitor_connected = True
    profile_fingerprint = sample_profile_snapshot().calibration_fingerprint
    control, runtime = status_pair(calibration_fingerprint=profile_fingerprint)
    control = replace(control, snapshot_generation=2)
    observed_at = time.monotonic()
    window._latest_live_status = LiveStatus(
        control,
        runtime,
        received_monotonic_s=observed_at,
        generation_changed_monotonic_s=observed_at,
        control_generation_changed_monotonic_s=observed_at,
    )
    window._refresh_endpoint_controls()
    assert window._profile_capture_available() is False
    assert not window.export_profile_button.isEnabled()
    assert not window._profile_export_pending
    assert window.monitor_worker is None
    window.close()


def test_shared_worker_publishes_fake_writes_in_priority_order(qtbot):
    import threading

    from scara_studio.protocol import Operation

    class FakeWritableClient:
        def __init__(self):
            self.writes = []
            self.closed = False
            self.lock = threading.Lock()

        def connect(self):
            pass

        def close(self):
            self.closed = True

        def read_extension_snapshot(self):
            return status_pair()

        def write_control_request(self, request):
            with self.lock:
                self.writes.append(request.request_id)

    client = FakeWritableClient()
    states = []
    worker = SharedReadOnlyMonitorWorker(
        client_factory=lambda *_: client,
        extension_poll_interval_ms=1000,
        write_gate=lambda _request, status: status is not None,
    )
    worker.connection_state.connect(states.append)
    worker.connect_extension("127.0.0.1", 1503, 1)
    worker.start()
    qtbot.waitUntil(lambda: any(state.startswith("connected") for state in states), timeout=2000)

    requests = [
        valid_worker_request(Operation.UPLOAD_CHUNK, 1),
        valid_worker_request(Operation.HEARTBEAT, 2),
        valid_worker_request(Operation.RUN, 3),
        valid_worker_request(Operation.STOP, 4),
        valid_worker_request(Operation.PAUSE, 5),
    ]
    assert all(worker.queue_extension_request(request) for request in requests)
    qtbot.waitUntil(lambda: len(client.writes) == 5, timeout=2000)

    worker.stop_monitor()
    assert worker.wait(2000)
    assert client.writes == [4, 3, 5, 2, 1]
    assert client.closed


def test_shipped_worker_configuration_rejects_extension_writes_by_default():
    from scara_studio.protocol import Operation

    worker = SharedReadOnlyMonitorWorker()
    rejected = []
    worker.request_rejected.connect(lambda request, reason: rejected.append((request, reason)))
    request = valid_worker_request(Operation.STOP, 1)

    assert not worker.queue_extension_request(request)
    assert rejected == [(request, "Extension writes are disabled in this GUI build")]
    assert not worker.isRunning()


def test_worker_validates_full_request_contract_before_queueing():
    from scara_studio.protocol import ControlRequest, Operation

    worker = SharedReadOnlyMonitorWorker(write_gate=lambda _request, _status: True)
    rejected = []
    worker.request_rejected.connect(lambda request, reason: rejected.append((request, reason)))
    invalid = ControlRequest(Operation.RUN, request_id=1)

    assert not worker.queue_extension_request(invalid)
    assert rejected[0][0] == invalid
    assert "Invalid extension request" in rejected[0][1]
    assert "nonzero" in rejected[0][1]
    assert not worker.isRunning()


def test_due_extension_telemetry_preempts_next_queued_upload_chunk(qtbot):
    import threading
    import time

    from scara_studio.protocol import Operation

    class FakeWritableClient:
        def __init__(self):
            self.events = []
            self.lock = threading.Lock()
            self.first_write_started = threading.Event()
            self.closed = False

        def connect(self):
            pass

        def close(self):
            self.closed = True

        def read_extension_snapshot(self):
            with self.lock:
                self.events.append(("read", time.monotonic()))
            return status_pair()

        def write_control_request(self, request):
            with self.lock:
                self.events.append((f"write-start-{request.request_id}", time.monotonic()))
            if request.request_id == 1:
                self.first_write_started.set()
                time.sleep(0.16)
            with self.lock:
                self.events.append((f"write-end-{request.request_id}", time.monotonic()))

    client = FakeWritableClient()
    worker = SharedReadOnlyMonitorWorker(
        client_factory=lambda *_: client,
        extension_poll_interval_ms=100,
        write_gate=lambda _request, status: status is not None,
    )
    worker.connect_extension("127.0.0.1", 1503, 1)
    worker.start()
    qtbot.waitUntil(lambda: bool(client.events), timeout=2000)

    first = valid_worker_request(Operation.UPLOAD_CHUNK, 1)
    second = valid_worker_request(Operation.UPLOAD_CHUNK, 2)
    assert worker.queue_extension_request(first)
    qtbot.waitUntil(client.first_write_started.is_set, timeout=2000)
    assert worker.queue_extension_request(second)
    qtbot.waitUntil(
        lambda: any(name == "write-end-2" for name, _ in client.events), timeout=2000
    )

    worker.stop_monitor()
    assert worker.wait(2000)
    names = [name for name, _ in client.events]
    end_first = names.index("write-end-1")
    start_second = names.index("write-start-2")
    assert any(name == "read" for name in names[end_first + 1:start_second])
    assert client.closed


def test_live_status_age_and_disconnect_error_remain_visible(qtbot, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(app_module.time, "monotonic", lambda: now[0])
    window = MainWindow()
    qtbot.addWidget(window)
    window._monitor_connected = True
    control, runtime = status_pair()
    runtime = replace(
        runtime,
        flags=0x0004,
        digital_inputs=0xA001,
        di_quality=0x0001,
        di_age_ms=24,
    )
    window._live_status_received(LiveStatus(control, runtime, received_monotonic_s=9.0))
    assert "PLC generation age 1000 ms" in window.live_status_details.text()
    assert "DI 0xA001 FRESH (24 ms)" in window.live_status_details.text()

    now[0] = 10.6
    window._refresh_live_freshness()
    assert "STALE" in window.live_status_label.text()
    age_ms = int(window.live_status_details.text().rsplit("PLC generation age ", 1)[1].split()[0])
    assert age_ms > 1500

    window._live_monitor_error("test link loss")
    window._live_connection_state("disconnected")
    assert "ERROR · test link loss" in window.live_status_label.text()
    window.close()


def test_live_pose_is_hidden_until_controller_marks_it_valid_and_fresh(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._monitor_connected = True
    control, runtime = status_pair()
    runtime = replace(runtime, pose_um=(12500, -23750, 81000))

    window._live_status_received(LiveStatus(control, runtime, time.monotonic()))
    assert "Live pose unavailable" in window.live_status_details.text()
    assert "Live pose 0.000" not in window.live_status_details.text()
    assert "12.500, -23.750, 81.000 mm" not in window.live_status_details.text()

    runtime = replace(
        runtime,
        flags=RUNTIME_FLAG_POSE_VALID | RUNTIME_FLAG_FEEDBACK_FRESH,
        feedback_age_ms=699,
    )
    window._live_status_received(LiveStatus(control, runtime, time.monotonic()))
    assert runtime.pose_valid
    assert runtime.motion_feedback_fresh
    assert "Live pose 12.500, -23.750, 81.000 mm" in window.live_status_details.text()

    runtime = replace(runtime, feedback_age_ms=700)
    window._live_status_received(LiveStatus(control, runtime, time.monotonic()))
    assert not runtime.motion_feedback_fresh
    assert "Live pose withheld" in window.live_status_details.text()
    assert "12.500, -23.750, 81.000 mm" not in window.live_status_details.text()

    runtime = replace(runtime, feedback_age_ms=701)
    window._live_status_received(LiveStatus(control, runtime, time.monotonic()))
    assert not runtime.motion_feedback_fresh

    window._set_language(window.language_combo.findData("th"))
    assert "ซ่อนตำแหน่งสด" in window.live_status_details.text()
    window._set_language(window.language_combo.findData("en"))
    assert "Live pose withheld" in window.live_status_details.text()
    window.close()


def test_recent_transport_reads_do_not_hide_an_unchanged_plc_generation(qtbot, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(app_module.time, "monotonic", lambda: now[0])
    window = MainWindow()
    qtbot.addWidget(window)
    document = dict(window.document)
    document.update({
        "execution_mode": "codesys",
        "codesys_execution": "encoder_counts",
    })
    window.editor.set_document(document)
    window._document_changed()
    window._monitor_connected = True
    control, runtime = status_pair()
    fingerprint = 0x1234ABCD
    control = replace(
        control,
        calibration_fingerprint=fingerprint,
        snapshot_generation=2,
    )
    runtime = replace(runtime, flags=0b11, calibration_fingerprint=fingerprint, feedback_age_ms=100)
    window._live_status_received(
        LiveStatus(
            control,
            runtime,
            received_monotonic_s=9.5,
            generation_changed_monotonic_s=8.0,
        )
    )

    assert "STALE" in window.live_status_label.text()
    assert "PLC generation age 2000 ms" in window.live_status_details.text()
    assert "transport read age 500 ms" in window.live_status_details.text()
    assert "source map cleared" in window.live_status_details.text()
    assert not window.capture_teach_button.isEnabled()

    recovered = replace(runtime, generation=runtime.generation + 2)
    window._live_status_received(
        LiveStatus(
            control,
            recovered,
            received_monotonic_s=10.0,
            generation_changed_monotonic_s=10.0,
        )
    )
    assert "STALE" not in window.live_status_label.text()
    assert app_module.teach_capture_block_reason(
        window._latest_live_status,
        now_monotonic_s=10.0,
    ) is None
    # A fresh read-only monitor frame cannot authorize count Teach capture.
    assert not window.capture_teach_button.isEnabled()

    panel = window.direct_psoc_panel
    panel.configure_backend(
        "codesys",
        client_factory=lambda: object(),
        service_factory=lambda _client: object(),
        endpoint="opc.tcp://127.0.0.1:4840",
    )

    class ConnectedWorker:
        _client_session = 9

        def isRunning(self):
            return True

    panel._worker = ConnectedWorker()
    panel._connected = True
    panel._last_snapshot = _count_control_snapshot(10.0)
    window._refresh_teach_capture_controls()
    assert window.capture_teach_button.isEnabled()
    panel._worker = None
    panel._connected = False
    window.close()


def test_main_window_uses_one_opcua_worker_for_status_and_telemetry(qtbot, monkeypatch):
    created = []

    class Signal:
        def __init__(self):
            self.slots = []

        def connect(self, callback):
            self.slots.append(callback)

        def emit(self, *args):
            for callback in tuple(self.slots):
                callback(*args)

    class Worker:
        def __init__(self, *, parent=None):
            self.parent = parent
            self.endpoint = None
            self.running = False
            self.disconnect_calls = 0
            self.status_received = Signal()
            self.connection_state = Signal()
            self.error_message = Signal()
            self.telemetry_received = Signal()
            self.legacy_connection_state = Signal()
            self.legacy_error_message = Signal()
            self.finished = Signal()
            created.append(self)

        def connect_opcua(self, endpoint):
            self.endpoint = endpoint

        def isRunning(self):
            return self.running

        def start(self):
            self.running = True

        def disconnect_extension(self):
            self.disconnect_calls += 1

        def stop_monitor(self):
            self.retire()

        def retire(self):
            self.running = False
            self.finished.emit()

        def wait(self, _timeout_ms):
            return not self.running

    def forbidden_modbus_worker(**_kwargs):
        raise AssertionError("The Studio UI must not construct a Modbus worker")

    monkeypatch.setattr(app_module, "OpcUaReadOnlyMonitorWorker", Worker)
    monkeypatch.setattr(
        app_module, "SharedReadOnlyMonitorWorker", forbidden_modbus_worker,
        raising=False,
    )
    window = MainWindow()
    qtbot.addWidget(window)
    endpoint = "opc.tcp://127.0.0.1:4841"
    window.opcua_endpoint_edit.setText(endpoint)
    window.connect_monitor()

    assert len(created) == 1
    worker = created[0]
    assert worker.endpoint == endpoint
    assert worker.running
    assert not hasattr(worker, "connect_legacy")
    assert window.monitor_worker is window.legacy_telemetry_worker is worker
    assert window._monitor_requested and window._legacy_telemetry_requested
    assert window.legacy_telemetry_view.connect_button is None
    assert window.legacy_telemetry_view.disconnect_button is None
    assert "opc.tcp://127.0.0.1:4841" in window.live_status_label.text()

    window.disconnect_monitor()
    assert worker.disconnect_calls == 1
    assert worker.running
    worker.retire()
    assert window.monitor_worker is None
    assert window.legacy_telemetry_worker is None
    assert not window._monitor_requested and not window._legacy_telemetry_requested
    assert window.connect_monitor_button.isEnabled()
    window.close()


def test_nonloopback_opcua_endpoint_is_rejected_before_worker_creation(qtbot, monkeypatch):
    created = []

    def factory(**kwargs):
        created.append(kwargs)
        raise AssertionError("Invalid OPC UA endpoint must be rejected before worker creation")

    monkeypatch.setattr(app_module, "OpcUaReadOnlyMonitorWorker", factory)
    window = MainWindow()
    qtbot.addWidget(window)
    window.opcua_endpoint_edit.setText("opc.tcp://192.0.2.1:4840")

    window.connect_monitor()

    assert created == []
    assert "localhost" in window.statusBar().currentMessage()
    assert window.monitor_worker is None
    assert not window._monitor_requested
    assert window.connect_monitor_button.isEnabled()
    window.close()
