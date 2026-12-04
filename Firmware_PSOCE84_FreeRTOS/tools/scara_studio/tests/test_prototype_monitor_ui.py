from __future__ import annotations

import time
from types import SimpleNamespace

import scara_studio.app as app_module
from scara_studio.app import MainWindow
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import (
    DI_QUALITY_VALID,
    RUNTIME_FLAG_DI_FRESH,
    ActionPhase,
    ControlResult,
    ProgramState,
    RuntimeSnapshot,
)


def _status(*, boot_id: int = 0, now: float | None = None) -> LiveStatus:
    received = time.monotonic() if now is None else now
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=boot_id,
        session_id=9,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=3,
        active_crc32=0x12345678,
        calibration_fingerprint=0,
        tool_fingerprint=0,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=None,
    )
    runtime = RuntimeSnapshot(
        generation=136142,
        boot_id=boot_id,
        session_id=9,
        run_id=4,
        program_revision=3,
        image_crc32=0x12345678,
        program_state=int(ProgramState.RUNNING),
        action_phase=int(ActionPhase.WAIT_TERMINAL),
        active_pc=0,
        instruction_count=1,
        source_ordinal=1,
        occurrence_ordinal=1,
        action_id=6,
        last_completed_pc=0,
        last_action_result=0,
        completed_action_id=0,
        error=0,
        controller_reject_reason=0,
        controller_fault_word=0,
        command_owner=0,
        elapsed_run_ms=250,
        elapsed_action_ms=100,
        heartbeat_age_ms=0,
        pose_um=(123_000, 45_000, 6_000),
        calibration_fingerprint=0,
        tool_fingerprint=0,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=RUNTIME_FLAG_DI_FRESH,
        feedback_age_ms=0xFFFF_FFFF,
        uptime_ms=123_456,
        digital_inputs=0xA501,
        di_quality=DI_QUALITY_VALID,
        di_age_ms=12,
    )
    return LiveStatus(
        control,
        runtime,
        received,
        generation_changed_monotonic_s=received,
        control_generation_changed_monotonic_s=None,
    )


def test_prototype_status_is_visible_bilingual_and_keeps_correlated_controls_closed(
    qtbot, monkeypatch
):
    window = MainWindow()
    qtbot.addWidget(window)
    window._monitor_connected = True
    window._latest_live_status = None
    projector_calls = []

    class ProjectorSpy:
        def observe(self, *_args, **_kwargs):
            projector_calls.append(True)
            return (SimpleNamespace(message="must not be projected"),)

    window._live_runtime_event_projector = ProjectorSpy()
    compiled_calls = []
    window._compiled_draft_for_live = lambda: compiled_calls.append(True)
    source_calls = []
    monkeypatch.setattr(
        app_module,
        "resolve_live_source",
        lambda *_args, **_kwargs: source_calls.append(True),
    )

    window._live_status_received(_status())

    assert "Connected · Prototype · read-only · boot identity unavailable" in window.live_status_label.text()
    details = window.live_status_details.text()
    assert "uptime 123456 ms" in details
    assert "generation 136142" in details
    assert "raw DI 0xA501" in details
    assert "DI quality 0x0001 (FRESH, age 12 ms)" in details
    assert "snapshot age" in details
    assert "pose unavailable" in details
    assert "123.000" not in details
    assert not projector_calls
    assert not compiled_calls
    assert not source_calls
    assert window.editor._live_node_id is None
    assert "must not be projected" not in window.log.toPlainText()
    assert not window.controller_parameters_page.apply_button.isEnabled()
    assert not window.bind_profile_button.isEnabled()
    assert not window.export_profile_button.isEnabled()
    assert not window.capture_teach_button.isEnabled()
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    assert window._current_settings_apply_blocker() is not None
    assert "PROTOTYPE CONNECTED" in window.live_precheck_label.text()
    assert "upload and controller commands remain unavailable" in window.live_precheck_label.text()

    window._begin_settings_apply(None)
    assert not window._settings_transaction_active

    thai_index = window.language_combo.findData("th")
    window._set_language(thai_index)
    assert "เชื่อมต่อแล้ว · ต้นแบบ · อ่านอย่างเดียว" in window.live_status_label.text()
    assert "เวลาเปิดทำงาน 123456 ms" in window.live_status_details.text()
    assert "เชื่อมต่อต้นแบบแล้ว" in window.live_precheck_label.text()
    assert "ยังไม่สามารถอัปโหลดหรือส่งคำสั่งคอนโทรลเลอร์ได้" in window.live_precheck_label.text()
    assert not projector_calls


def test_connect_button_requests_only_the_configured_opcua_endpoint(qtbot, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)

    class Signal:
        def __init__(self):
            self.callbacks = []

        def connect(self, callback):
            self.callbacks.append(callback)

        def emit(self, *args):
            for callback in tuple(self.callbacks):
                callback(*args)

    class WorkerSpy:
        def __init__(self):
            self.endpoint = None
            self.started = False
            self.disconnect_calls = 0
            self.status_received = Signal()
            self.connection_state = Signal()
            self.error_message = Signal()
            self.telemetry_received = Signal()
            self.legacy_connection_state = Signal()
            self.legacy_error_message = Signal()
            self.finished = Signal()

        def connect_opcua(self, endpoint):
            self.endpoint = endpoint

        def isRunning(self):
            return self.started

        def start(self):
            self.started = True

        def disconnect_extension(self):
            self.disconnect_calls += 1

        def retire(self):
            self.started = False
            self.finished.emit()

        def stop_monitor(self):
            self.retire()

        def wait(self, _timeout_ms):
            return not self.started

    workers = []

    def factory(**_kwargs):
        worker = WorkerSpy()
        workers.append(worker)
        return worker

    monkeypatch.setattr(app_module, "OpcUaReadOnlyMonitorWorker", factory)
    endpoint = "opc.tcp://127.0.0.1:4841"
    window.opcua_endpoint_edit.setText(endpoint)
    window.connect_monitor_button.click()

    worker = workers[0]
    assert worker.endpoint == endpoint
    assert worker.started
    assert window._monitor_requested
    assert window._legacy_telemetry_requested
    assert window.monitor_worker is window.legacy_telemetry_worker is worker
    assert not window.connect_monitor_button.isEnabled()
    assert window.disconnect_monitor_button.isEnabled()

    window.disconnect_monitor()
    assert worker.disconnect_calls == 1
    assert worker.started
    worker.retire()
    assert window.monitor_worker is None


def test_nonprototype_status_keeps_the_existing_runtime_projection_path(qtbot, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    window._monitor_connected = True
    status = _status(boot_id=55)
    calls = []

    class ProjectorSpy:
        def observe(self, received_status, compiled, **_kwargs):
            calls.append(("events", received_status, compiled))
            return ()

    window._live_runtime_event_projector = ProjectorSpy()
    compiled = object()
    window._compiled_draft_for_live = lambda: compiled
    monkeypatch.setattr(
        app_module,
        "resolve_live_source",
        lambda received_status, mapped, **_kwargs: calls.append(
            ("source", received_status, mapped)
        ),
    )

    window._live_status_received(status)

    assert not status.prototype_read_only
    assert window.live_status_label.text().startswith("PLC READ-ONLY · RUNNING")
    assert [entry[0] for entry in calls] == ["events", "source"]
    assert all(entry[1] is status and entry[2] is compiled for entry in calls)
