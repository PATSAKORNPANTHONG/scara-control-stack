from __future__ import annotations

import time

import pytest
from scara_studio.opcua_control import (
    OP_DO,
    RESULT_ACCEPTED,
    RESULT_SUCCEEDED,
    OpcUaControlService,
)
from scara_studio.psoc_direct import DirectPsocSnapshot
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel, _DirectPsocWorker
from test_opcua_control import _FakeClient, _frame, _fresh_raw

_SESSION = 0x12345678


class _FakeClock:
    def __init__(self, value: float = 100.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, duration: float) -> None:
        self.value += duration


class _WaitStreamClient(_FakeClient):
    def __init__(self, clock: _FakeClock, *, advance_frames: bool) -> None:
        super().__init__(initial_commit=1)
        self.clock = clock
        self.advance_frames = advance_frames
        self.request_id: int | None = None
        self.operation: int | None = None
        self.started_at = clock()
        self.generation = 2
        self.last_frame = _frame(
            generation=self.generation,
            owner=_SESSION,
            raw_words=_fresh_raw(),
            armed=True,
            observed_s=clock(),
        )

    def write_request(self, words, commit_id: int) -> None:
        super().write_request(words, commit_id)
        self.request_id = (words[4] << 16) | words[5]
        self.operation = words[6]
        self.started_at = self.clock()

    def read_frame(self):
        if self.request_id is None or not self.advance_frames:
            return self.last_frame
        self.generation += 2
        result = (
            RESULT_SUCCEEDED
            if self.clock() - self.started_at >= 0.65
            else RESULT_ACCEPTED
        )
        self.last_frame = _frame(
            generation=self.generation,
            owner=_SESSION,
            request=self.request_id,
            operation=self.operation or OP_DO,
            result=result,
            raw_words=_fresh_raw(),
            armed=True,
            observed_s=self.clock(),
        )
        return self.last_frame


def _owned_service(client: _WaitStreamClient, clock: _FakeClock) -> OpcUaControlService:
    service = OpcUaControlService(
        client,
        clock=clock,
        sleeper=clock.advance,
        session_id_factory=lambda: _SESSION,
    )
    service._session_id = _SESSION
    service._owns_session = True
    service._armed = True
    service._last_frame = client.last_frame
    service._snapshot = service._snapshot_from_frame(client.last_frame)
    return service


def test_wait_frame_observer_publishes_each_fresh_frame_during_delayed_ack() -> None:
    clock = _FakeClock()
    client = _WaitStreamClient(clock, advance_frames=True)
    service = _owned_service(client, clock)
    observed = []
    service.set_wait_frame_observer(
        lambda snapshot, frame: observed.append((snapshot, frame, clock()))
    )
    pending = service._send_request(
        OP_DO,
        axis_mask=0,
        channel=0,
        value=1,
        wait_terminal=True,
        purpose="delayed test IO",
    )

    terminal = service._wait_for_terminal(pending, timeout_s=1.0)

    assert terminal.result == RESULT_SUCCEEDED
    assert clock() - client.started_at >= 0.65
    assert len(observed) >= 12
    generations = [frame.generation for _snapshot, frame, _when in observed]
    assert generations == sorted(set(generations))
    for snapshot, frame, received_at in observed:
        assert snapshot.words == frame.raw_words
        assert snapshot.received_monotonic_s == frame.raw_received_monotonic_s
        assert snapshot.required_motion_data_fresh(received_at)

    service.set_wait_frame_observer(None)
    service._notify_wait_frame_observer(terminal)
    assert len(observed) >= 12


def test_wait_frame_observer_does_not_restamp_unadvanced_stale_frame() -> None:
    clock = _FakeClock()
    client = _WaitStreamClient(clock, advance_frames=False)
    service = _owned_service(client, clock)
    observed = []
    service.set_wait_frame_observer(
        lambda snapshot, frame: observed.append((snapshot, frame))
    )

    clock.advance(0.75)
    service._accept_frame(client.last_frame)
    service._notify_wait_frame_observer(client.last_frame)

    assert observed == []
    assert service.snapshot is not None
    assert service.snapshot.received_monotonic_s == client.last_frame.raw_received_monotonic_s
    assert not service.snapshot.received_fresh(clock())


class _FakeWorkerClient:
    connected = False
    connection_generation = 77
    endpoint = "opc.tcp://127.0.0.1:4840"

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.connected = False


def _snapshot_and_frame(generation: int):
    frame = _frame(
        generation=generation,
        owner=_SESSION,
        raw_words=_fresh_raw(),
        armed=True,
        observed_s=time.monotonic(),
    )
    received = frame.raw_received_monotonic_s
    snapshot = DirectPsocSnapshot(
        words=frame.raw_words,
        ao_commands=(1000, 2000, 3000, 4000),
        received_monotonic_s=received,
        input_word_received_monotonic_s=(received,) * 125,
    )
    return snapshot, frame


class _SignalRecorder:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.emitted = []

    def emit(self, *args) -> None:
        if self.error is not None:
            raise self.error
        self.emitted.append(args)


class _BlockingObservedService:
    def __init__(self, client: _FakeWorkerClient, *, advance_frames: bool) -> None:
        self.client = client
        self.observer = None
        self.interrupt_check = None
        self.advance_frames = advance_frames
        self.observer_changes = []
        self.commands = []
        self.busy = False
        self.enabled = False
        self.enabled_mask = 0
        self.enable_known_mask = 0
        self.referenced_axis_mask = 0
        self.teach_hold_required = True
        self.command_status = "idle"
        self.active_motion_identity = None
        self._generation = 2
        self.snapshot, self.control_frame = _snapshot_and_frame(self._generation)

    def set_wait_frame_observer(self, observer) -> None:
        self.observer = observer
        self.observer_changes.append(observer)

    def set_interrupt_check(self, callback) -> None:
        self.interrupt_check = callback

    def restore_teach_hold_required(self, required: bool) -> None:
        self.teach_hold_required = required

    def set_damaged_do_channels(self, _channels) -> None:
        pass

    def poll(self):
        return self.snapshot

    def arm(self) -> None:
        self.enabled = True
        self.command_status = "armed"

    def submit(self, command, *args, **kwargs):
        self.commands.append(command)
        if command == "enable":
            self.busy = True
            self.command_status = "executing"
            deadline = time.monotonic() + 0.70
            while time.monotonic() < deadline:
                if self.interrupt_check is not None and self.interrupt_check():
                    from scara_studio.opcua_control import OpcUaControlInterruptedError

                    raise OpcUaControlInterruptedError("wait interrupted")
                if self.advance_frames:
                    self._generation += 2
                    self.snapshot, self.control_frame = _snapshot_and_frame(self._generation)
                if self.observer is not None:
                    self.observer(self.snapshot, self.control_frame)
                time.sleep(0.05)
            self.enabled_mask = 0x0007
            self.enable_known_mask = 0x0007
            self.teach_hold_required = False
            self.busy = False
            self.command_status = "done"
            return 1
        return 1

    def close(self) -> None:
        self.client.close()


@pytest.mark.parametrize("stop_queue_available", [True, False])
def test_wait_snapshot_publish_failure_queues_priority_stop_or_disconnect(
    monkeypatch, stop_queue_available,
) -> None:
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    source_signal = _SignalRecorder()
    status_signal = _SignalRecorder()
    worker.sfc_source_ready = source_signal
    worker.snapshot_ready = _SignalRecorder(RuntimeError("snapshot signal failed"))
    worker.status_changed = status_signal
    worker.action_finished = _SignalRecorder()
    snapshot, frame = _snapshot_and_frame(2)
    worker._actions.append(("read_home_config", (0,), "queued-config"))
    disconnected = []

    if stop_queue_available:
        monkeypatch.setattr(worker, "isRunning", lambda: True)
    else:
        monkeypatch.setattr(worker, "queue_action", lambda *_args, **_kwargs: False)
        monkeypatch.setattr(
            worker, "request_disconnect", lambda: disconnected.append(True)
        )

    worker._publish_wait_snapshot(object(), snapshot, frame)

    assert worker._wait_frame_observer_failed
    assert source_signal.emitted == [((snapshot, frame),)]
    assert len(status_signal.emitted) == 1
    assert "Fresh OPC UA wait telemetry could not be published" in status_signal.emitted[0][0]
    if stop_queue_available:
        assert list(worker._actions) == [
            ("stop", (), "wait-frame-publish-failure")
        ]
        assert disconnected == []
    else:
        assert disconnected == [True]


@pytest.mark.parametrize("advance_frames", [True, False])
def test_worker_forwards_matching_wait_frames_and_home_hold_keeps_freshness(
    qtbot, advance_frames,
) -> None:
    client = _FakeWorkerClient()
    service = _BlockingObservedService(client, advance_frames=advance_frames)
    worker = _DirectPsocWorker(
        lambda: client,
        lambda _client: service,
        teach_hold_required=True,
        connection_description="CODESYS OPC UA control test",
    )
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.configure_backend(
        "codesys",
        client_factory=lambda: client,
        service_factory=lambda _client: service,
        endpoint="opc.tcp://127.0.0.1:4840",
    )
    panel._worker = worker
    panel._backend_mode = "codesys"
    worker.snapshot_ready.connect(panel._on_snapshot)
    worker.sfc_source_ready.connect(panel._on_sfc_source_ready)
    worker.connection_changed.connect(panel._on_worker_connection)
    worker.action_finished.connect(panel._on_action_finished)
    worker.drive_state_changed.connect(panel._on_drive_state)
    worker.drive_enable_state_changed.connect(panel._on_drive_enable_state)
    worker.teach_hold_required_changed.connect(panel._on_teach_hold_required_changed)
    published_pairs = []
    worker.sfc_source_ready.connect(published_pairs.append)

    worker.start()
    assert qtbot.waitUntil(lambda: worker.isRunning() and panel._connected, timeout=1000) is None
    assert qtbot.waitUntil(lambda: panel._last_snapshot is not None, timeout=1000) is None
    assert worker.queue_action("arm", token="arm")
    assert qtbot.waitUntil(lambda: panel._armed, timeout=1000) is None
    panel._on_teach_hold_required_changed(True)
    axis = int(panel.axis_combo.currentData() or 0)
    flow = panel._new_home_offset_flow(
        axis,
        int(panel.home_target_spin.value()),
        int(panel.home_speed_spin.value()),
        int(panel.acceleration_spin.value()),
        config_token="home-config-test",
        stage="reading_config",
    )
    panel._home_offset_flow = flow
    assert panel._begin_home_auto_hold(flow)
    assert flow["stage"] == "waiting_hold"

    try:
        assert qtbot.waitUntil(
            lambda: "enable" in service.commands and not service.busy,
            timeout=2000,
        ) is None
        if advance_frames:
            assert qtbot.waitUntil(
                lambda: "read_home_config" in service.commands
                and panel._home_offset_flow is flow,
                timeout=1000,
            ) is None
            assert flow["stage"] != "waiting_hold"
            wait_pairs = [pair for pair in published_pairs if pair[0].received_monotonic_s != 0]
            assert any(
                snapshot.words == frame.raw_words
                and snapshot.received_monotonic_s == frame.raw_received_monotonic_s
                for snapshot, frame in wait_pairs
            )
        else:
            assert qtbot.waitUntil(lambda: panel._home_offset_flow is None, timeout=1000) is None
            assert "read_home_config" not in service.commands
    finally:
        panel._cancel_home_offset_flow("test cleanup", clear_pending=True)
        worker.request_disconnect()
        assert worker.wait(2000)

    assert service.observer is None
    assert service.observer_changes[-1] is None
