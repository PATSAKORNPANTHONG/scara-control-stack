from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from test_opcua_control import _FakeClient, _frame, _fresh_raw

import scara_studio.opcua_control as opcua_control_module
from scara_studio.opcua_control import (
    OP_HOME_OFFSET_CYCLE,
    OP_STOP,
    RESULT_FAILED,
    RESULT_REJECTED,
    OpcUaControlFrame,
    OpcUaControlInterruptedError,
    OpcUaControlRejectedError,
    OpcUaControlService,
    OpcUaControlUncertainError,
    decode_control_frame,
    decode_control_request,
    encode_request,
)
from scara_studio.psoc_direct import (
    CMD_ENABLE,
    MOTION_DONE,
    DirectPsocSafetyError,
)

_SESSION = 0x66778899


def _armed_service(client: _FakeClient) -> OpcUaControlService:
    initial = _frame(
        generation=2,
        owner=_SESSION,
        enabled_mask=1,
        enable_known_mask=1,
        referenced_mask=1,
        raw_words=_fresh_raw(),
        armed=True,
    )
    service = OpcUaControlService(
        client, clock=lambda: 10.0, sleeper=lambda _delay: None,
    )
    service._session_id = _SESSION
    service._request_id = 20
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 1
    service._enable_known_mask = 1
    service._referenced_axis_mask = 1
    service._last_frame = initial
    service._snapshot = service._snapshot_from_frame(initial)
    return service


def _result_frame(
    *, generation: int, request: int, result: int, mask: int,
    reason: int = 0, sequence: int = 0, enabled_mask: int = 1,
    known_mask: int = 1, referenced_mask: int = 1, observed_s: float = 10.0,
    ack_command: int | None = None, gateway_age_ms: int = 25,
    raw_words: list[int] | None = None,
):
    command = (
        ack_command if ack_command is not None else CMD_ENABLE if sequence else 0
    )
    frame = _frame(
        generation=generation,
        owner=_SESSION,
        request=request,
        operation=OP_HOME_OFFSET_CYCLE,
        result=result,
        reason=reason,
        axis_mask=mask,
        enabled_mask=enabled_mask,
        enable_known_mask=known_mask,
        referenced_mask=referenced_mask,
        firmware_command=command,
        sequence=sequence,
        raw_words=raw_words if raw_words is not None else _fresh_raw(
            sequence=sequence,
            state=MOTION_DONE if result == 2 else 0,
            command=command,
        ),
        armed=True,
        observed_s=observed_s,
    )
    if gateway_age_ms == 25:
        return frame
    words = list(frame.words)
    words[15] = gateway_age_ms
    return OpcUaControlFrame(
        decode_control_frame(words),
        frame.generation,
        observed_s,
        observed_s - gateway_age_ms / 1000.0,
    )


def _with_gateway_age(frame: OpcUaControlFrame, gateway_age_ms: int) -> OpcUaControlFrame:
    words = list(frame.words)
    words[15] = gateway_age_ms
    return OpcUaControlFrame(
        decode_control_frame(words),
        frame.generation,
        frame.outer_changed_monotonic_s,
        frame.outer_changed_monotonic_s - gateway_age_ms / 1000.0,
    )


def _queue_correlated_cycle_terminal(
    client: _FakeClient, *, result: int, reason: int = 0,
) -> None:
    def write_request(words, commit_id):
        client.requests.append((tuple(words), commit_id))
        client.commit_id = commit_id
        client.frames.append(_result_frame(
            generation=4,
            request=(words[4] << 16) | words[5],
            result=result,
            reason=reason,
            mask=words[7],
            sequence=71,
            enabled_mask=words[7],
            known_mask=words[7],
            referenced_mask=0b111,
        ))

    client.write_request = write_request


def test_op17_keeps_v1_wire_signature_and_accepts_signed_three_axis_targets():
    request = encode_request(
        session_id=_SESSION,
        request_id=21,
        operation=OP_HOME_OFFSET_CYCLE,
        axis_mask=0b101,
        targets=(123456, -234567, 0),
        rpm=(40, 40, 40),
        acceleration=12,
        timeout_ms=60_000,
    )

    assert len(request) == 32
    assert request[:2] == (0x5343, 1)
    assert request[6:8] == (17, 0b101)
    assert decode_control_request(request)


def test_home_offset_cycle_is_one_op17_and_waits_for_correlated_final_enable_done(caplog):
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    clock = [10.0]
    service._clock = lambda: clock[0]
    service._sleep = lambda delay: clock.__setitem__(0, clock[0] + 0.2)
    observed_busy = []

    def write_request(words, commit_id):
        client.requests.append((tuple(words), commit_id))
        client.commit_id = commit_id
        request_id = (words[4] << 16) | words[5]
        mask = words[7]
        # A previous request identity cannot complete this operation.
        client.frames.append(_result_frame(
            generation=4, request=request_id - 1, result=2, mask=mask,
            sequence=70, enabled_mask=mask, known_mask=mask, referenced_mask=7,
            observed_s=10.0,
        ))
        client.frames.append(_result_frame(
            generation=6, request=request_id, result=1, mask=mask,
            sequence=71,
            observed_s=10.2,
        ))
        for generation in range(8, 18, 2):
            client.frames.append(_result_frame(
                generation=generation, request=request_id, result=1, mask=mask,
                sequence=71,
                observed_s=10.0 + (generation - 4) / 10,
            ))
        client.frames.append(_result_frame(
            generation=18, request=request_id, result=2, mask=mask,
            sequence=71, enabled_mask=mask, known_mask=mask,
            referenced_mask=0b111,
            observed_s=11.2,
        ))

    client.write_request = write_request
    original_accept = service._accept_frame

    def capture_accept(frame, **kwargs):
        original_accept(frame, **kwargs)
        if frame.result == 1:
            observed_busy.append((service.enabled_mask, service.enable_known_mask,
                                  service.referenced_axis_mask))

    service._accept_frame = capture_accept
    with caplog.at_level(logging.INFO, logger="scara_studio.opcua_control"):
        sequence = service.home_offset_cycle(
            0b100, (111, -222, 333), 30, 20, timeout_ms=1_000,
        )

    assert sequence == 71
    assert len(client.requests) == 1
    request = client.requests[0][0]
    assert request[6] == OP_HOME_OFFSET_CYCLE
    assert request[7] == 0b100
    assert request[8:14] == (0, 111, 0xFFFF, 0xFF22, 0, 333)
    assert request[14:17] == (30, 30, 30)
    assert request[17] == 20
    assert observed_busy and all(state == (1, 1, 1) for state in observed_busy)
    assert service.enabled_mask == 0b100
    assert service.enable_known_mask == 0b100
    assert service.referenced_axis_mask == 0b111
    identity = service.active_motion_identity
    assert identity is not None
    assert (identity.sequence, identity.command_code, identity.axis_mask) == (
        71, CMD_ENABLE, 0b100,
    )
    assert clock[0] >= 11.0  # Fresh BUSY progress is accepted through the wait.
    cycle_logs = [
        record.getMessage() for record in caplog.records
        if "OPC UA Home + Offset Cycle" in record.getMessage()
    ]
    assert any(
        "submitted" in message and "phase=request_baseline" in message
        and "targets=(111, -222, 333)" in message
        for message in cycle_logs
    )
    assert any(
        "terminal outcome=success" in message and "firmware_seq=71" in message
        and "phase=terminal_success" in message
        and "plc_internal_home_phase=unavailable" in message
        for message in cycle_logs
    )


@pytest.mark.parametrize(
    ("failed_phase", "failure_kind"),
    [
        ("request_baseline", "formatter"),
        ("request_baseline", "logger"),
        ("terminal_success", "formatter"),
        ("terminal_success", "logger"),
    ],
)
def test_cycle_diagnostic_failures_do_not_interrupt_submission_or_success(
    monkeypatch, failed_phase, failure_kind,
):
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    _queue_correlated_cycle_terminal(client, result=2)

    if failure_kind == "formatter":
        original_diagnostics = service._home_offset_cycle_feedback_diagnostics

        def fail_selected_phase(frame, *, phase, observed_at_s=None):
            if phase == failed_phase:
                raise RuntimeError("injected diagnostic formatter failure")
            return original_diagnostics(
                frame, phase=phase, observed_at_s=observed_at_s,
            )

        monkeypatch.setattr(
            service, "_home_offset_cycle_feedback_diagnostics", fail_selected_phase,
        )
    elif failed_phase == "request_baseline":
        monkeypatch.setattr(
            opcua_control_module._LOGGER,
            "info",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("injected submit logger failure")
            ),
        )
    else:
        original_log = opcua_control_module._LOGGER.log

        def fail_cycle_terminal(level, message, *args, **kwargs):
            if str(message).startswith("OPC UA Home + Offset Cycle terminal"):
                raise RuntimeError("injected success logger failure")
            return original_log(level, message, *args, **kwargs)

        monkeypatch.setattr(opcua_control_module._LOGGER, "log", fail_cycle_terminal)

    assert service.home_offset_cycle(1, (10, 20, 30), 30, 20, timeout_ms=1_000) == 71
    assert len(client.requests) == 1
    assert service._pending is None
    assert not service.busy
    assert service.command_status == "done"


@pytest.mark.parametrize("failure_kind", ("formatter", "logger"))
def test_cycle_diagnostic_failures_do_not_mask_correlated_rejection(
    monkeypatch, failure_kind,
):
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    _queue_correlated_cycle_terminal(client, result=RESULT_REJECTED, reason=3)

    if failure_kind == "formatter":
        original_diagnostics = service._home_offset_cycle_feedback_diagnostics

        def fail_terminal_formatter(frame, *, phase, observed_at_s=None):
            if phase == "terminal_rejection":
                raise RuntimeError("injected rejection formatter failure")
            return original_diagnostics(
                frame, phase=phase, observed_at_s=observed_at_s,
            )

        monkeypatch.setattr(
            service, "_home_offset_cycle_feedback_diagnostics", fail_terminal_formatter,
        )
    else:
        monkeypatch.setattr(
            opcua_control_module._LOGGER,
            "warning",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("injected rejection logger failure")
            ),
        )

    with pytest.raises(OpcUaControlRejectedError, match="feedback is stale") as rejected:
        service.home_offset_cycle(1, (10, 20, 30), 30, 20, timeout_ms=1_000)

    assert len(client.requests) == 1
    assert rejected.value.reason == 3
    assert service._pending is None
    assert not service.busy
    assert service.command_status == "rejected"
    if failure_kind == "formatter":
        assert "phase=terminal_rejection diagnostics=unavailable" in str(rejected.value)


def test_home_cycle_keeps_waiting_after_one_stage_budget_for_fresh_correlated_progress():
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    clock = [10.0]
    generation = [2]
    service._clock = lambda: clock[0]
    service._sleep = lambda _delay: clock.__setitem__(0, clock[0] + 0.2)

    def read_frame():
        generation[0] += 2
        return _result_frame(
            generation=generation[0], request=21,
            result=2 if clock[0] >= 14.0 else 1, mask=1, sequence=71,
            enabled_mask=1, known_mask=1, referenced_mask=1,
            observed_s=clock[0],
        )

    client.read_frame = read_frame
    assert service.home_offset_cycle(1, (10, 0, 0), 30, 20, timeout_ms=1_000) == 71
    assert clock[0] >= 14.0
    assert [words[6] for words, _commit in client.requests] == [OP_HOME_OFFSET_CYCLE]
    words = client.requests[0][0]
    assert (words[18] << 16) | words[19] == 1_000


@pytest.mark.parametrize(
    ("mask", "stage_timeout_ms", "outer_timeout_s"),
    [(1, 1_000, 7.0), (3, 60_000, 303.0), (7, 60_000, 363.0), (7, 600_000, 602.0)],
)
def test_home_cycle_wait_budget_is_bounded_and_keeps_wire_stage_timeout(
    mask, stage_timeout_ms, outer_timeout_s,
):
    client = _FakeClient()
    service = _armed_service(client)
    sent = {}
    waited = {}

    def send_request(operation, **fields):
        sent.update(operation=operation, **fields)
        return SimpleNamespace(firmware_command=CMD_ENABLE, firmware_sequence=71)

    service._send_request = send_request
    service._wait_for_terminal = lambda _pending, *, timeout_s: waited.update(timeout_s=timeout_s)
    assert service.home_offset_cycle(mask, (10, 20, 30), 30, 20, timeout_ms=stage_timeout_ms) == 71
    assert sent["timeout_ms"] == stage_timeout_ms
    assert sent["action_timeout_s"] == outer_timeout_s
    assert waited["timeout_s"] == outer_timeout_s


def test_home_offset_cycle_preflight_requires_exact_current_armed_owner_and_fresh_frame():
    client = _FakeClient()
    service = _armed_service(client)
    service._last_frame = _frame(generation=4, owner=_SESSION - 1, raw_words=_fresh_raw(), armed=True)

    with pytest.raises(DirectPsocSafetyError, match="owner"):
        service.home_offset_cycle(1, (1, 2, 3), 30, 20, timeout_ms=1000)

    assert client.requests == []


def test_home_offset_cycle_rejects_stale_control_frame_before_writing():
    client = _FakeClient()
    service = _armed_service(client)
    stale_frame = _frame(
        generation=2,
        owner=_SESSION,
        raw_words=_fresh_raw(),
        armed=True,
        observed_s=9.0,
    )
    service._last_frame = stale_frame
    service._snapshot = service._snapshot_from_frame(stale_frame)

    with pytest.raises(DirectPsocSafetyError, match="fresh OPC UA control frame"):
        service.home_offset_cycle(1, (1, 2, 3), 30, 20, timeout_ms=1000)

    assert client.requests == []


def test_home_offset_cycle_rejects_invalid_source_clock_before_writing():
    client = _FakeClient()
    service = _armed_service(client)
    initial = service.control_frame
    assert initial is not None
    invalid_clock_frame = OpcUaControlFrame(
        initial.words, initial.generation, 10.0, 10.01,
    )
    service._last_frame = invalid_clock_frame
    service._snapshot = service._snapshot_from_frame(invalid_clock_frame)

    with pytest.raises(DirectPsocSafetyError, match="source clock is invalid"):
        service.home_offset_cycle(1, (1, 2, 3), 30, 20, timeout_ms=1000)

    assert client.requests == []


def test_stale_raw_feedback_is_delegated_to_plc_and_rejection_reports_source_ages(caplog):
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    initial = service.control_frame
    assert initial is not None
    stale_source_frame = _with_gateway_age(initial, 1_000)
    service._last_frame = stale_source_frame
    service._snapshot = service._snapshot_from_frame(stale_source_frame)
    assert not service.snapshot.required_motion_data_fresh(10.0)
    raw = _fresh_raw()
    raw[58] = 0x1234
    raw[91:94] = [750, 800, 900]
    raw[99] = 0x0007
    raw[120] = 1_100

    def write_request(words, commit_id):
        client.requests.append((tuple(words), commit_id))
        client.commit_id = commit_id
        request_id = (words[4] << 16) | words[5]
        client.frames.append(_result_frame(
            generation=4,
            request=request_id,
            result=3,
            reason=3,
            mask=words[7],
            ack_command=CMD_ENABLE,
            gateway_age_ms=1_000,
            raw_words=raw,
        ))

    client.write_request = write_request

    with caplog.at_level(logging.INFO, logger="scara_studio.opcua_control"):
        with pytest.raises(OpcUaControlRejectedError, match="feedback is stale") as rejected:
            service.home_offset_cycle(1, (10, 0, 0), 30, 20, timeout_ms=1000)

    assert len(client.requests) == 1
    assert client.requests[0][0][6] == OP_HOME_OFFSET_CYCLE
    assert "gateway_age_ms=1000" in str(rejected.value)
    assert "raw_ir58=0x1234" in str(rejected.value)
    assert "status_age_ms=(750,800,900)" in str(rejected.value)
    assert "position_age_ms=1100" in str(rejected.value)
    assert "online_mask=0x0007" in str(rejected.value)
    assert "host_receipt_age_ms=1000.0" in str(rejected.value)
    assert "phase=terminal_rejection" in str(rejected.value)
    assert "elapsed_ms=0.0" in str(rejected.value)
    assert "plc_internal_position_feedback_age_ms=unavailable" in str(rejected.value)
    cycle_logs = [
        record.getMessage() for record in caplog.records
        if "OPC UA Home + Offset Cycle" in record.getMessage()
    ]
    assert any(
        "submitted" in message and "phase=request_baseline" in message
        and "generation=2" in message
        for message in cycle_logs
    )
    assert any(
        "terminal_rejection" in message and "elapsed_ms=0.0" in message
        and "ack_request=21" in message and "position_effective_age_ms=2100" in message
        for message in caplog.messages
    )


def test_correlated_cycle_done_grants_plc_final_masks_without_raw_age_recheck():
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    raw = _fresh_raw(
        sequence=71,
        state=MOTION_DONE,
        command=CMD_ENABLE,
    )
    raw[58] = 0x1234
    raw[91:94] = [750, 800, 900]
    raw[99] = 0x0007
    raw[120] = 1_100

    def write_request(words, commit_id):
        client.requests.append((tuple(words), commit_id))
        client.commit_id = commit_id
        request_id = (words[4] << 16) | words[5]
        client.frames.append(_result_frame(
            generation=4,
            request=request_id,
            result=2,
            mask=words[7],
            sequence=71,
            enabled_mask=words[7],
            known_mask=words[7],
            referenced_mask=0b101,
            gateway_age_ms=1_000,
            raw_words=raw,
        ))

    client.write_request = write_request

    assert service.home_offset_cycle(0b010, (0, 22, 0), 30, 20, timeout_ms=1000) == 71
    assert service.enabled_mask == service.enable_known_mask == 0b010
    assert service.referenced_axis_mask == 0b101

    service.poll()

    assert service.enabled_mask == service.enable_known_mask == 0b010
    assert service.referenced_axis_mask == 0b101
    assert service.command_status == "telemetry_stale"


def test_old_server_unsupported_op17_reports_v72_requirement_without_fallback():
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)

    def write_request(words, commit_id):
        client.requests.append((tuple(words), commit_id))
        client.commit_id = commit_id
        request_id = (words[4] << 16) | words[5]
        client.frames.append(_result_frame(
            generation=4, request=request_id, result=3, mask=words[7], reason=9,
        ))

    client.write_request = write_request

    with pytest.raises(OpcUaControlRejectedError, match="v72"):
        service.home_offset_cycle(1, (10, 0, 0), 30, 20, timeout_ms=1000)

    assert len(client.requests) == 1
    assert client.requests[0][0][6] == OP_HOME_OFFSET_CYCLE


@pytest.mark.parametrize(
    ("result", "ack_command", "sequence"),
    (
        (RESULT_FAILED, 0, 0),
        (RESULT_REJECTED, CMD_ENABLE, 0),
        (RESULT_REJECTED, CMD_ENABLE, 71),
        (RESULT_REJECTED, 0, 71),
    ),
)
def test_dirty_unsupported_cycle_response_fails_closed_without_identity(
    result, ack_command, sequence,
):
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)

    def write_request(words, commit_id):
        client.requests.append((tuple(words), commit_id))
        client.commit_id = commit_id
        request_id = (words[4] << 16) | words[5]
        client.frames.append(_result_frame(
            generation=4,
            request=request_id,
            result=result,
            reason=9,
            mask=words[7],
            ack_command=ack_command,
            sequence=sequence,
        ))

    client.write_request = write_request

    with pytest.raises(OpcUaControlUncertainError, match="clean v72 rejection shape"):
        service.home_offset_cycle(1, (10, 0, 0), 30, 20, timeout_ms=1000)

    assert len(client.requests) == 1
    assert client.requests[0][0][6] == OP_HOME_OFFSET_CYCLE
    assert service.active_motion_identity is None


def test_home_cycle_wait_yields_to_the_priority_stop_request():
    client = _FakeClient(initial_commit=20)
    service = _armed_service(client)
    service.set_interrupt_check(lambda: True)

    with pytest.raises(OpcUaControlInterruptedError):
        service.home_offset_cycle(1, (10, 0, 0), 30, 20, timeout_ms=1000)

    assert service.busy
    assert len(client.requests) == 1
    assert client.requests[0][0][6] == OP_HOME_OFFSET_CYCLE
    service.set_interrupt_check(None)
    service._send_request(OP_STOP, axis_mask=0x0007, wait_terminal=True)
    assert [request[0][6] for request in client.requests] == [
        OP_HOME_OFFSET_CYCLE, OP_STOP,
    ]


@pytest.mark.parametrize("is_all", [False, True])
def test_codesys_home_ui_queues_one_cycle_without_config_or_auto_hold(
    qtbot, monkeypatch, is_all,
):
    from test_opcua_control_ui import _home_hold_panel

    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    panel._teach_hold_required = True
    monkeypatch.setattr(panel, "_axis_manual_data_fresh", lambda _axis: False)

    if is_all:
        panel._home_target_by_axis.update({0: 100, 1: 200, 2: 300})
        panel.home_target_spin.setValue(100)
        panel.home_speed_spin.setValue(30)
        panel.acceleration_spin.setValue(20)
        panel._home_offset_all()
    else:
        panel.axis_combo.setCurrentIndex(1)
        panel.home_target_spin.setValue(-200)
        panel.home_speed_spin.setValue(30)
        panel.acceleration_spin.setValue(20)
        panel._home_offset()

    assert len(worker.actions) == 1
    kind, args, token = worker.actions[0]
    assert kind == "home_offset_cycle"
    assert token.startswith("home-cycle:")
    if is_all:
        assert args[0:2] == (0b111, (100, 200, 300))
    else:
        assert args[0:2] == (0b010, (0, -200, 0))
    assert args[2:] == (30, 20, 60_000)
    assert panel._home_offset_flow["stage"] == "waiting_cycle_done"
    assert not panel._home_hold_timer.isActive()


def test_codesys_home_ui_waits_for_matching_final_enable_done_before_finishing(
    qtbot, monkeypatch,
):
    from test_opcua_control_ui import _home_hold_panel

    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    before = SimpleNamespace(
        sequence=70, command_code=CMD_ENABLE, axis_mask=1, session_generation=7,
    )
    panel._drive_motion_identity = before
    panel._home_offset()
    flow = panel._home_offset_flow
    token = worker.actions[0][2]
    service_session = (id(worker), worker._client_session)

    panel._on_drive_enable_state(1, 1)
    panel._on_drive_state(
        True, False, "done", before, service_session,
    )
    panel._on_action_finished(token, True, "Home + Offset Cycle sequence 71 DONE")

    assert panel._home_offset_flow is flow  # Old identity cannot finish the new cycle.

    current = SimpleNamespace(
        sequence=71, command_code=CMD_ENABLE, axis_mask=1, session_generation=7,
    )
    panel._on_drive_state(True, False, "done", current, service_session)

    assert flow["cycle_action_finished"]
    assert panel._drive_state_generation > flow["cycle_generation_at_dispatch"]
    assert panel._enable_state_generation > flow["cycle_enable_generation_at_dispatch"]
    assert panel._drive_service_session == flow["cycle_service_session"]
    assert panel._enable_state_received
    assert panel._enabled_axis_mask & 1
    assert panel._enable_known_mask & 1
    assert panel._new_correlated_motion_identity(
        current, command=CMD_ENABLE, mask=1, previous=before,
    )

    assert panel._home_offset_flow is None, (
        flow, panel._drive_state_generation, panel._enable_state_generation,
        panel._drive_command_status, panel._drive_service_session,
        panel._enabled_axis_mask, panel._enable_known_mask,
        panel._drive_motion_identity, panel._action_waiting,
    )
    assert not panel._action_waiting


def test_late_home_cycle_result_cannot_clear_prioritized_stop_action(qtbot, monkeypatch):
    from test_opcua_control_ui import _home_hold_panel

    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    panel._home_offset()
    cycle_token = worker.actions[0][2]
    panel._cancel_home_offset_flow("stop_requested", clear_pending=True)
    panel._action_waiting = True
    panel._active_action_token = "stop"

    panel._on_action_finished(cycle_token, True, "late cycle DONE")

    assert panel._home_offset_flow is None
    assert panel._action_waiting
    assert panel._active_action_token == "stop"


def test_worker_calls_one_compound_home_cycle_service_method():
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    class Service:
        def __init__(self):
            self.calls = []

        def home_offset_cycle(self, *args, timeout_ms):
            self.calls.append((args, timeout_ms))
            return 71

    service = Service()
    worker = _DirectPsocWorker(lambda: None, lambda _client: service)
    worker._armed = True

    result = worker._handle_action(
        service,
        ("home_offset_cycle", (0b010, (0, -200, 0), 30, 20, 60_000), "cycle"),
    )

    assert result == (
        "cycle", True, "Home + Offset Cycle sequence 71 DONE", "home_offset_cycle",
    )
    assert service.calls == [((0b010, (0, -200, 0), 30, 20), 60_000)]


def test_real_worker_and_panel_complete_cycle_when_enable_masks_do_not_change(
    qtbot, monkeypatch,
):
    from test_opcua_control_ui import _home_hold_panel

    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    class Client:
        connected = False
        connection_generation = 77
        endpoint = "opc.tcp://127.0.0.1:4840"

        def connect(self):
            self.connected = True

        def close(self):
            self.connected = False

    class Service:
        def __init__(self, client):
            self.client = client
            self.enabled = True
            self.busy = False
            self.command_status = "done"
            self.enabled_mask = 7
            self.enable_known_mask = 7
            self.referenced_axis_mask = 7
            self.teach_hold_required = False
            self.active_motion_identity = None

        def set_wait_frame_observer(self, _callback):
            pass

        def set_interrupt_check(self, _callback):
            pass

        def restore_teach_hold_required(self, _required):
            pass

        def set_damaged_do_channels(self, _channels):
            pass

        def poll(self):
            return SimpleNamespace(map_supported=True, words=(0,) * 125)

        def home_offset_cycle(self, mask, targets, rpm, accel, *, timeout_ms):
            assert (mask, rpm, accel, timeout_ms) == (7, 10, 10, 60_000)
            self.active_motion_identity = SimpleNamespace(
                sequence=71, command_code=CMD_ENABLE, axis_mask=7,
                session_generation=77,
            )
            return 71

        def close(self):
            self.client.close()

    panel, _old_worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    panel.home_speed_spin.setValue(10)
    client = Client()
    service = Service(client)
    worker = _DirectPsocWorker(lambda: client, lambda _client: service)
    panel._worker = worker
    worker.drive_enable_state_changed.connect(panel._on_drive_enable_state)
    worker.drive_state_changed.connect(panel._on_drive_state)
    worker.action_finished.connect(panel._on_action_finished)
    worker.start()
    try:
        assert qtbot.waitUntil(
            lambda: panel._enable_state_received
            and panel._drive_service_session == (id(worker), 77),
            timeout=1500,
        ) is None
        assert panel._enabled_axis_mask == panel._enable_known_mask == 7

        panel._home_offset_all()

        assert qtbot.waitUntil(lambda: panel._home_offset_flow is None, timeout=1500) is None
        assert panel._enabled_axis_mask == panel._enable_known_mask == 7
        assert "Cycle complete" in panel.command_status_label.text()
    finally:
        worker.request_disconnect()
        assert worker.wait(2000)
