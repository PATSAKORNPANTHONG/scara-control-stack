from __future__ import annotations

import pytest
from scara_studio.protocol import ControlRequest, Operation, decode_control_request
from scara_studio.runtime_model import (
    ActionIdentity,
    ActionPhase,
    ActionReport,
    ActionResult,
    CommandArbiter,
    CommandOwner,
    CorrelatedActionLatch,
    PersistentBootClockModel,
    ProtocolSessionModel,
    PureZActionRequest,
    RequestReplayGuard,
    RuntimePrerequisites,
    RuntimeSnapshotPublishModel,
    SequencerStopGateModel,
    StopHandshakeModel,
    StopHandshakeState,
    VisualRuntimeBridgeModel,
    validate_pure_z_action,
)


def identity(*, pc: int = 4, action_id: int = 41) -> ActionIdentity:
    return ActionIdentity(
        boot_id=7,
        session_id=13,
        run_id=21,
        program_revision=8,
        image_crc32=0xA1B2C3D4,
        pc=pc,
        action_id=action_id,
    )


def ready() -> RuntimePrerequisites:
    return RuntimePrerequisites(True, True, True, True, True, True, True)


def test_auto_ownership_blocks_manual_actions_but_stop_is_always_permitted():
    arbiter = CommandArbiter()
    assert not arbiter.permit_manual_action()
    assert arbiter.acquire_manual(program_active=False)
    assert arbiter.owner == CommandOwner.MANUAL
    assert arbiter.permit_manual_action()
    assert arbiter.release(CommandOwner.MANUAL)

    acquired, reasons = arbiter.acquire_auto(ready())
    assert acquired and not reasons
    assert arbiter.owner == CommandOwner.AUTO
    assert not arbiter.permit_manual_action()
    assert arbiter.stop_permitted

    arbiter.start_auto_action()
    assert not arbiter.acquire_manual(program_active=False)
    assert not arbiter.release(CommandOwner.AUTO)
    arbiter.finish_action()
    assert arbiter.release(CommandOwner.AUTO)


def test_auto_acquire_fails_closed_on_prerequisite_or_busy_owner():
    arbiter = CommandArbiter()
    unsafe = RuntimePrerequisites(True, True, True, True, True, False, False)
    acquired, reasons = arbiter.acquire_auto(unsafe)
    assert not acquired
    assert reasons == ("machine binding mismatch", "feedback is stale or unknown")

    assert arbiter.acquire_manual(program_active=False)
    acquired, reasons = arbiter.acquire_auto(ready())
    assert not acquired
    assert "command owner is busy" in reasons


def test_priority_stop_gate_does_not_clear_from_stale_confirmation():
    arbiter = CommandArbiter()
    acquired, reasons = arbiter.acquire_auto(ready())
    assert acquired and not reasons
    arbiter.start_auto_action()

    arbiter.request_stop()
    assert arbiter.stop_permitted
    assert arbiter.stop_latched
    assert not arbiter.permit_manual_action()
    assert not arbiter.observe_stop_feedback(stop_confirmed=True)
    assert arbiter.stop_latched and arbiter.owner == CommandOwner.AUTO

    assert not arbiter.observe_stop_feedback(stop_confirmed=False)
    assert arbiter.stop_confirmation_armed
    assert arbiter.observe_stop_feedback(stop_confirmed=True)
    assert not arbiter.stop_latched and not arbiter.active_action
    assert arbiter.owner == CommandOwner.NONE


def test_priority_stop_clear_requires_explicit_clear_while_request_is_held():
    arbiter = CommandArbiter()
    assert arbiter.acquire_manual(program_active=False)
    arbiter.request_stop()
    arbiter.observe_stop_feedback(stop_confirmed=False, stop_request=True)
    assert not arbiter.observe_stop_feedback(
        stop_confirmed=True, stop_request=True, clear_request=False,
    )
    assert arbiter.observe_stop_feedback(
        stop_confirmed=True, stop_request=True, clear_request=True,
    )
    assert arbiter.owner == CommandOwner.NONE


def test_stop_handshake_requires_new_sequence_ack_stopping_and_fresh_all_axis_status():
    handshake = StopHandshakeModel()
    assert handshake.begin(request_id=42, baseline_sequence=100, now_ms=0xFFFF_FF00)
    assert not handshake.begin(request_id=43, baseline_sequence=100, now_ms=0xFFFF_FF01)

    stale_mailbox = handshake.tick(
        now_ms=0xFFFF_FF10, legacy_sequence=100, legacy_command=4,
        legacy_commit=True, gateway_sequence=100, gateway_state=3,
        gateway_fault=0, axis_status=(1, 1, 1), status_age_ms=(10, 10, 10),
        stop_success_mask=7, stop_failure_mask=0,
    )
    assert stale_mailbox.state == StopHandshakeState.WAIT_DISPATCH
    assert not stale_mailbox.done_pulse

    issued = handshake.tick(
        now_ms=0xFFFF_FF20, legacy_sequence=101, legacy_command=4,
        legacy_commit=True, gateway_sequence=100, gateway_state=3,
        gateway_fault=0, axis_status=(1, 1, 1), status_age_ms=(10, 10, 10),
        stop_success_mask=7, stop_failure_mask=0,
    )
    assert issued.state == StopHandshakeState.WAIT_GATEWAY
    assert issued.dispatched_sequence == 101

    mismatched = handshake.tick(
        now_ms=0xFFFF_FF30, legacy_sequence=101, legacy_command=4,
        legacy_commit=True, gateway_sequence=100, gateway_state=5,
        gateway_fault=0, axis_status=(1, 1, 1), status_age_ms=(10, 10, 10),
        stop_success_mask=7, stop_failure_mask=0,
    )
    assert mismatched.state == StopHandshakeState.WAIT_GATEWAY
    assert not mismatched.done_pulse

    stopping = handshake.tick(
        now_ms=0xFFFF_FF40, legacy_sequence=101, legacy_command=4,
        legacy_commit=True, gateway_sequence=101, gateway_state=5,
        gateway_fault=0, axis_status=(1, 1, 1), status_age_ms=(10, 10, 10),
        stop_success_mask=7, stop_failure_mask=0,
    )
    assert stopping.state == StopHandshakeState.WAIT_GATEWAY
    assert handshake.saw_stopping

    terminal = handshake.tick(
        now_ms=0x0000_0010, legacy_sequence=101, legacy_command=4,
        legacy_commit=True, gateway_sequence=101, gateway_state=3,
        gateway_fault=0, axis_status=(1, 1, 1), status_age_ms=(699, 0, 20),
        stop_success_mask=7, stop_failure_mask=0,
    )
    assert terminal.state == StopHandshakeState.CONFIRMED
    assert terminal.done_pulse and not terminal.failed_pulse
    assert handshake.stop_confirmed


@pytest.mark.parametrize(
    ("axis_status", "status_age_ms", "success_mask", "failure_mask", "gateway_fault"),
    [
        ((1, 1, 1), (10, 10, 10), 0b011, 0, 0),
        ((1, 1, 1), (10, 10, 10), 0b111, 0b010, 0),
        ((1, 0, 1), (10, 10, 10), 0b111, 0, 0),
        ((1, 1, 1), (10, 700, 10), 0b111, 0, 0),
        ((1, 1, 1), (10, 701, 10), 0b111, 0, 0),
        ((1, 1, 1), (10, 10, 10), 0b111, 0, 5),
    ],
)
def test_stop_handshake_rejects_unverified_or_faulted_done(
    axis_status, status_age_ms, success_mask, failure_mask, gateway_fault,
):
    handshake = StopHandshakeModel()
    handshake.begin(request_id=8, baseline_sequence=20, now_ms=100)
    handshake.tick(
        now_ms=101, legacy_sequence=21, legacy_command=4, legacy_commit=True,
        gateway_sequence=20, gateway_state=3, gateway_fault=0,
        axis_status=(1, 1, 1), status_age_ms=(1, 1, 1),
        stop_success_mask=7, stop_failure_mask=0,
    )
    handshake.tick(
        now_ms=110, legacy_sequence=21, legacy_command=4, legacy_commit=True,
        gateway_sequence=21, gateway_state=5, gateway_fault=0,
        axis_status=(1, 1, 1), status_age_ms=(1, 1, 1),
        stop_success_mask=7, stop_failure_mask=0,
    )
    failed = handshake.tick(
        now_ms=120, legacy_sequence=21, legacy_command=4, legacy_commit=True,
        gateway_sequence=21, gateway_state=3, gateway_fault=gateway_fault,
        axis_status=axis_status, status_age_ms=status_age_ms,
        stop_success_mask=success_mask, stop_failure_mask=failure_mask,
    )
    assert failed.state == StopHandshakeState.UNCONFIRMED
    assert failed.failed_pulse and not failed.done_pulse
    assert not handshake.stop_confirmed
    assert failed.failure_reason == 14


def test_stop_handshake_times_out_unconfirmed_and_handles_u32_tick_wrap():
    handshake = StopHandshakeModel(timeout_ms=100)
    handshake.begin(request_id=1, baseline_sequence=0xFFFF, now_ms=0xFFFF_FFF0)
    timed_out = handshake.tick(
        now_ms=0x0000_0054, legacy_sequence=0xFFFF, legacy_command=4,
        legacy_commit=True, gateway_sequence=0xFFFF, gateway_state=3,
        gateway_fault=0, axis_status=(1, 1, 1), status_age_ms=(0, 0, 0),
        stop_success_mask=7, stop_failure_mask=0,
    )
    assert timed_out.state == StopHandshakeState.UNCONFIRMED
    assert timed_out.failed_pulse and timed_out.failure_reason == 13
    assert not handshake.stop_confirmed


def test_sequencer_stop_gate_rejects_old_latched_confirmation_and_waits_for_fresh_low_high():
    gate = SequencerStopGateModel()
    gate.begin()

    # State=3 from the previous STOP can remain TRUE indefinitely. It cannot
    # complete this stop until the monitor has first reset to a non-confirmed state.
    assert gate.tick(stop_confirmed=True) is None
    assert gate.waiting and not gate.armed
    assert gate.tick(stop_confirmed=True) is None

    assert gate.tick(stop_confirmed=False) is None
    assert gate.armed
    assert gate.tick(stop_confirmed=True) == "DONE"
    assert not gate.waiting


def test_sequencer_stop_gate_faults_only_after_fresh_confirmation():
    gate = SequencerStopGateModel()
    gate.begin(fault_after_stop=True)
    assert gate.tick(stop_confirmed=True) is None
    assert gate.tick(stop_confirmed=False) is None
    assert gate.tick(stop_confirmed=True) == "FAULT"


def test_correlated_latch_separates_ack_from_completion_and_ignores_stale_result():
    latch = CorrelatedActionLatch()
    current = identity()
    latch.begin(current)

    old = ActionReport(identity(action_id=40), accepted=True)
    assert not latch.consume(old)
    assert latch.phase == ActionPhase.WAIT_ACCEPT

    assert not latch.consume(ActionReport(current, accepted=True))
    assert latch.phase == ActionPhase.WAIT_TERMINAL
    assert latch.result == ActionResult.NONE

    next_action = identity(pc=5, action_id=42)
    # A terminal report is the only transition to success, and its full key
    # includes boot/session/run/revision/PC/action ID.
    assert latch.consume(ActionReport(current, terminal=ActionResult.SUCCESS))
    assert latch.phase == ActionPhase.SUCCESS
    latch.begin(next_action)
    assert not latch.consume(ActionReport(current, terminal=ActionResult.SUCCESS))
    assert latch.phase == ActionPhase.WAIT_ACCEPT


def test_rejected_ack_fails_action_without_claiming_success():
    latch = CorrelatedActionLatch()
    current = identity()
    latch.begin(current)
    assert latch.consume(ActionReport(current, accepted=False))
    assert latch.phase == ActionPhase.FAILURE
    assert latch.result == ActionResult.REJECTED


@pytest.mark.parametrize("accepted", (None, True))
def test_correlated_terminal_observation_completes_even_if_ack_was_missed(accepted):
    latch = CorrelatedActionLatch()
    current = identity()
    latch.begin(current)

    # Polling may skip the separate acceptance snapshot, or see ACK and DONE
    # together. The exact action identity and terminal result are sufficient.
    assert latch.consume(
        ActionReport(current, accepted=accepted, terminal=ActionResult.SUCCESS),
    )
    assert latch.phase == ActionPhase.SUCCESS
    assert latch.result == ActionResult.SUCCESS


@pytest.mark.parametrize(
    "terminal",
    (ActionResult.TIMEOUT, ActionResult.ABORTED, ActionResult.FAULT),
)
def test_correlated_non_success_terminal_is_latched_to_the_exact_action(terminal):
    latch = CorrelatedActionLatch()
    current = identity()
    latch.begin(current)

    assert not latch.consume(
        ActionReport(identity(action_id=current.action_id + 1), terminal=terminal),
    )
    assert latch.consume(ActionReport(current, accepted=True, terminal=terminal))
    assert latch.phase == ActionPhase.FAILURE
    assert latch.result == terminal


def test_guarded_pure_z_action_returns_z_only_intent_with_signed_um_conversion():
    decision = validate_pure_z_action(PureZActionRequest(
        action_id=0x1234,
        axis_mask=0x0004,
        target_z_um=-12_500,
        speed_rpm=60,
        acceleration=100,
        enabled=True,
        auto_permitted=True,
        machine_binding_valid=True,
        target_validated=True,
        z_axis_ready=True,
    ))
    assert decision.dispatch_valid
    assert decision.reject_reason == 0
    assert decision.action_id == 0x1234
    assert decision.target_z_mm == -12.5
    assert decision.speed_rpm == 60
    assert decision.acceleration == 100


@pytest.mark.parametrize(
    ("overrides", "expected_reason"),
    (
        ({"enabled": False}, 14),
        ({"enabled": True, "auto_permitted": False}, 5),
        ({"enabled": True, "auto_permitted": True, "action_id": 0}, 2),
        ({"enabled": True, "auto_permitted": True, "machine_binding_valid": False}, 10),
        ({"enabled": True, "auto_permitted": True, "target_validated": False}, 10),
        ({"enabled": True, "auto_permitted": True, "axis_mask": 0x0003}, 2),
        ({"enabled": True, "auto_permitted": True, "z_axis_ready": False}, 11),
        ({"enabled": True, "auto_permitted": True, "speed_rpm": 0}, 2),
        ({"enabled": True, "auto_permitted": True, "speed_rpm": 256}, 2),
        ({"enabled": True, "auto_permitted": True, "acceleration": 0}, 2),
        ({"enabled": True, "auto_permitted": True, "acceleration": 256}, 2),
    ),
)
def test_pure_z_action_rejects_each_closed_or_invalid_gate(overrides, expected_reason):
    values = {
        "action_id": 41,
        "axis_mask": 0x0004,
        "target_z_um": 25_000,
        "speed_rpm": 60,
        "acceleration": 100,
        "enabled": True,
        "auto_permitted": True,
        "machine_binding_valid": True,
        "target_validated": True,
        "z_axis_ready": True,
    }
    values.update(overrides)
    decision = validate_pure_z_action(PureZActionRequest(**values))
    assert not decision.dispatch_valid
    assert decision.reject_reason == expected_reason
    assert decision.action_id == 0
    assert decision.target_z_mm is None


@pytest.mark.parametrize(
    ("field", "value"),
    (("action_id", 0x1_0000_0000), ("target_z_um", 1 << 31),
     ("target_z_um", -(1 << 31) - 1), ("speed_rpm", 65_536)),
)
def test_pure_z_action_model_rejects_values_outside_plc_widths(field, value):
    values = {
        "action_id": 41,
        "axis_mask": 4,
        "target_z_um": 25_000,
        "speed_rpm": 60,
        "acceleration": 100,
    }
    values[field] = value
    with pytest.raises(ValueError, match=field):
        PureZActionRequest(**values)


def test_pending_action_cannot_be_replaced_and_identity_cannot_wrap_to_zero():
    latch = CorrelatedActionLatch()
    latch.begin(identity())
    with pytest.raises(RuntimeError, match="pending"):
        latch.begin(identity(pc=5, action_id=42))
    with pytest.raises(ValueError, match="action_id"):
        identity(action_id=0)


def test_request_replay_is_idempotent_but_altered_or_stale_requests_are_rejected():
    guard = RequestReplayGuard(boot_id=7, session_id=13)
    request = ControlRequest(
        Operation.RUN,
        request_id=2,
        session_id=13,
        boot_id=7,
        run_id=21,
        program_revision=8,
        image_crc32=0xA1B2C3D4,
        commit_token=5,
    )
    assert guard.check(request) == "NEW"

    retry = ControlRequest(
        Operation.RUN,
        request_id=2,
        session_id=13,
        boot_id=7,
        run_id=21,
        program_revision=8,
        image_crc32=0xA1B2C3D4,
        commit_token=6,
    )
    assert guard.check(retry) == "DUPLICATE"

    altered = ControlRequest(
        Operation.RUN,
        request_id=2,
        session_id=13,
        boot_id=7,
        run_id=22,
        program_revision=8,
        image_crc32=0xA1B2C3D4,
        commit_token=7,
    )
    with pytest.raises(ValueError, match="altered content"):
        guard.check(altered)

    stale = ControlRequest(Operation.HEARTBEAT, request_id=1, session_id=13, boot_id=7)
    with pytest.raises(ValueError, match="Stale"):
        guard.check(stale)

    foreign = ControlRequest(Operation.RUN, request_id=3, session_id=99, boot_id=7)
    with pytest.raises(ValueError, match="boot/session"):
        guard.check(foreign)


def test_protocol_session_lease_replay_and_pending_result_survive_heartbeat():
    session = ProtocolSessionModel()
    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=13, commit_token=1)
    decision = session.process(
        hello, now_ms=0, boot_id=7, boot_identity_valid=True, execution_busy=False,
    )
    assert decision.result == 1
    assert decision.lease_remaining_ms == 1000

    begin = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=2, session_id=13, boot_id=7,
        upload_id=51, program_revision=3, total_image_words=40,
        image_crc32=0x11223344, commit_token=2,
    )
    decision = session.process(
        begin, now_ms=100, boot_id=7, boot_identity_valid=True, execution_busy=False,
    )
    assert decision.result == 3 and decision.new_command

    heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=3, session_id=13, boot_id=7, commit_token=3,
    )
    decision = session.process(
        heartbeat, now_ms=200, boot_id=7, boot_identity_valid=True, execution_busy=True,
    )
    assert decision.result == 1 and decision.lease_remaining_ms == 1000

    retry = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=2, session_id=13, boot_id=7,
        upload_id=51, program_revision=3, total_image_words=40,
        image_crc32=0x11223344, commit_token=4,
    )
    decision = session.process(
        retry, now_ms=300, boot_id=7, boot_identity_valid=True, execution_busy=True,
    )
    assert decision.duplicate and not decision.new_command and decision.result == 3

    heartbeat_retry = ControlRequest(
        Operation.HEARTBEAT, request_id=3, session_id=13, boot_id=7, commit_token=5,
    )
    decision = session.process(
        heartbeat_retry, now_ms=900, boot_id=7, boot_identity_valid=True, execution_busy=True,
    )
    assert decision.duplicate and decision.lease_remaining_ms == 300

    decision = session.process(
        retry, now_ms=1200, boot_id=7, boot_identity_valid=True, execution_busy=True,
        stop_on_lease_expiry=False,
    )
    assert decision.lease_expired and not decision.stop_request
    assert decision.result == 2 and decision.reason == 13
    assert not decision.session_active and not decision.new_command


def test_protocol_session_latches_stop_on_expiry_only_for_motion_execution():
    session = ProtocolSessionModel()
    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=13)
    assert session.process(
        hello, now_ms=0, boot_id=7, boot_identity_valid=True, execution_busy=False,
    ).session_active

    upload_expiry = session.tick(now_ms=1000, stop_on_lease_expiry=False)
    assert upload_expiry.lease_expired and not upload_expiry.stop_request

    active_run = ProtocolSessionModel()
    assert active_run.process(
        hello, now_ms=0, boot_id=7, boot_identity_valid=True, execution_busy=False,
    ).session_active
    run_expiry = active_run.tick(now_ms=1000, stop_on_lease_expiry=True)
    assert run_expiry.lease_expired and run_expiry.stop_request


def test_session_guard_fails_closed_on_unverified_boot_and_wrong_session():
    session = ProtocolSessionModel()
    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=13)
    decision = session.process(
        hello, now_ms=0, boot_id=0, boot_identity_valid=False, execution_busy=False,
    )
    assert decision.result == 2 and decision.reason == 4
    assert not decision.session_active

    accepted = session.process(
        hello, now_ms=0, boot_id=7, boot_identity_valid=True, execution_busy=False,
    )
    assert accepted.session_active
    foreign = ControlRequest(
        Operation.HEARTBEAT, request_id=2, session_id=99, boot_id=7,
    )
    decision = session.process(
        foreign, now_ms=200, boot_id=7, boot_identity_valid=True, execution_busy=False,
    )
    assert decision.result == 2 and decision.reason == 4
    assert decision.lease_remaining_ms == 800


@pytest.mark.parametrize(
    "operation",
    (Operation.RUN, Operation.STEP, Operation.PAUSE, Operation.RESUME,
     Operation.RESET_RUN),
)
def test_bridge_consumes_and_idempotently_rejects_run_controls_until_commissioned(operation):
    bridge = VisualRuntimeBridgeModel()
    session_id, boot_id = 13, 7
    hello = ControlRequest(
        Operation.HELLO, request_id=1, session_id=session_id, commit_token=1,
    )
    accepted_hello = bridge.process(
        hello, now_ms=0, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=False,
    )
    assert accepted_hello.session_active

    fields = {"run_id": 22}
    if operation == Operation.RUN:
        fields.update(program_revision=8, image_crc32=0xA1B2C3D4)
    request = ControlRequest(
        operation, request_id=2, session_id=session_id,
        boot_id=boot_id, commit_token=2, **fields,
    )
    decode_control_request(request.header_words())

    decision = bridge.process(
        request, now_ms=10, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=False,
    )
    assert (decision.result, decision.reason) == (2, 14)
    assert not decision.new_command
    assert bridge.status.response_request_id == request.request_id
    assert (bridge.status.result, bridge.status.reason) == (2, 14)
    assert bridge.session.session_active
    assert bridge.session.last_request_id == request.request_id
    assert bridge.session.last_nonheartbeat_request_id == request.request_id
    assert bridge.session.last_nonheartbeat_result == 2

    duplicate = bridge.process(
        request, now_ms=11, boot_id=boot_id,
        boot_identity_valid=True, execution_busy=False,
    )
    assert duplicate.duplicate
    assert not duplicate.new_command
    assert (duplicate.result, duplicate.reason) == (2, 14)
    assert bridge.session.last_request_id == request.request_id


def test_v41_bridge_accepts_one_stop_pending_until_terminal_and_keeps_latch_fail_closed():
    bridge = VisualRuntimeBridgeModel()
    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=13, commit_token=1)
    assert bridge.process(
        hello, now_ms=0, boot_id=7,
        boot_identity_valid=True, execution_busy=False,
    ).session_active

    stop = ControlRequest(
        Operation.STOP, request_id=2, session_id=13,
        boot_id=7, run_id=22, commit_token=2,
    )
    accepted = bridge.process(
        stop, now_ms=10, boot_id=7,
        boot_identity_valid=True, execution_busy=False,
    )
    assert accepted.new_command and accepted.result == 3
    assert accepted.stop_request and bridge.stop_active

    duplicate_stop = ControlRequest(
        Operation.STOP, request_id=2, session_id=13,
        boot_id=7, run_id=22, commit_token=99,
    )
    replayed = bridge.process(
        duplicate_stop, now_ms=11, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
    )
    assert replayed.duplicate and not replayed.new_command
    assert (replayed.result, replayed.reason) == (3, 0)
    assert bridge.status.response_request_id == 2
    assert (bridge.status.result, bridge.status.reason) == (3, 0)
    assert bridge.stop_active and bridge.session.last_request_id == 2

    altered_duplicate = ControlRequest(
        Operation.STOP, request_id=2, session_id=13,
        boot_id=7, run_id=23, commit_token=100,
    )
    altered = bridge.process(
        altered_duplicate, now_ms=12, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
    )
    assert not altered.new_command
    assert (bridge.status.result, bridge.status.reason) == (2, 15)
    assert bridge.stop_active and bridge.session.last_request_id == 2

    overlapping = ControlRequest(
        Operation.STOP, request_id=3, session_id=13,
        boot_id=7, run_id=22, commit_token=3,
    )
    rejected = bridge.process(
        overlapping, now_ms=20, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
    )
    assert not rejected.new_command
    assert (bridge.status.result, bridge.status.reason) == (2, 5)
    assert bridge.session.last_request_id == 2

    assert bridge.complete(2, 2, 13)
    assert not bridge.stop_active
    assert bridge.session.stop_latched
    bridge.tick(now_ms=30, stop_on_lease_expiry=False, stop_confirmed=False)
    assert bridge.session.stop_latched  # A timeout/reject never clears the stop latch.

    retry = ControlRequest(
        Operation.STOP, request_id=4, session_id=13,
        boot_id=7, run_id=22, commit_token=4,
    )
    retried = bridge.process(
        retry, now_ms=40, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
    )
    assert retried.new_command and bridge.stop_active
    assert bridge.complete(4, 1)
    bridge.tick(now_ms=50, stop_on_lease_expiry=False, stop_confirmed=True)
    assert not bridge.session.stop_latched


def test_v39_bridge_keeps_heartbeat_out_of_nonheartbeat_result_and_ticks_pending_expiry():
    bridge = VisualRuntimeBridgeModel()
    hello = ControlRequest(Operation.HELLO, request_id=1, session_id=13, commit_token=1)
    bridge.process(
        hello, now_ms=0, boot_id=7,
        boot_identity_valid=True, execution_busy=False,
    )
    begin = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=2, session_id=13, boot_id=7,
        upload_id=51, program_revision=3, total_image_words=40,
        image_crc32=0x11223344, commit_token=2,
    )
    bridge.process(
        begin, now_ms=100, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
    )
    assert bridge.status.response_request_id == 2 and bridge.status.result == 3

    heartbeat = ControlRequest(
        Operation.HEARTBEAT, request_id=3, session_id=13, boot_id=7, commit_token=9,
    )
    bridge.process(
        heartbeat, now_ms=200, boot_id=7,
        boot_identity_valid=True, execution_busy=True,
    )
    assert bridge.status.response_request_id == 2
    assert bridge.status.result == 3 and bridge.status.heartbeat_token == 9
    assert bridge.complete(2, 1)
    assert (bridge.status.response_request_id, bridge.status.result, bridge.status.reason) == (2, 1, 0)

    next_begin = ControlRequest(
        Operation.BEGIN_UPLOAD, request_id=4, session_id=13, boot_id=7,
        upload_id=52, program_revision=4, total_image_words=40,
        image_crc32=0x55667788, commit_token=10,
    )
    bridge.process(
        next_begin, now_ms=250, boot_id=7,
        boot_identity_valid=True, execution_busy=False,
    )
    assert bridge.status.result == 3
    expiry = bridge.tick(now_ms=1200, stop_on_lease_expiry=False)
    assert expiry.lease_expired and not expiry.stop_request
    assert (bridge.status.response_request_id, bridge.status.result, bridge.status.reason) == (4, 2, 13)
    status_words = bridge.to_control_result(boot_id=7).to_words()
    assert status_words[8:10] == (0, 0)
    assert status_words[29] == 0
    assert status_words[12:14] == (2, 13)


def test_persistent_boot_clock_advances_once_per_application_start_and_is_gated():
    first_runtime = PersistentBootClockModel(persisted_generation=41)
    first = first_runtime.sample(now_ms=0xFFFF_FFF0, persistence_commissioned=False)
    next_scan = first_runtime.sample(now_ms=5, persistence_commissioned=True)
    assert first.boot_id == next_scan.boot_id == 41
    assert first.now_ms == 0xFFFF_FFF0 and next_scan.now_ms == 5
    assert not first.identity_valid and not next_scan.identity_valid

    after_restart = PersistentBootClockModel(persisted_generation=first_runtime.generation)
    restarted = after_restart.sample(now_ms=10, persistence_commissioned=True)
    assert restarted.boot_id == 42
    assert restarted.identity_valid


def test_persistent_boot_clock_never_wraps_or_accepts_zero_identity():
    exhausted = PersistentBootClockModel(persisted_generation=0xFFFF_FFFF)
    snapshot = exhausted.sample(now_ms=7, persistence_commissioned=True)
    assert snapshot.boot_id == 0xFFFF_FFFF
    assert snapshot.generation_exhausted
    assert not snapshot.identity_valid

    fresh_uncommissioned = PersistentBootClockModel(persisted_generation=0)
    snapshot = fresh_uncommissioned.sample(now_ms=0, persistence_commissioned=False)
    assert snapshot.boot_id == 0
    assert not snapshot.identity_valid


def test_runtime_snapshot_publisher_never_exposes_accepted_partial_payload():
    from scara_studio.protocol import RUNTIME_MAGIC, RUNTIME_VERSION, RuntimeSnapshot

    image = [0] * 320
    previous = [0] * 64
    previous[0:2] = [RUNTIME_MAGIC, RUNTIME_VERSION]
    previous[14] = 1
    image[256:320] = previous
    image[258:260] = [0, 2]
    image[318:320] = [0, 2]

    updated = [0] * 64
    updated[0:2] = [RUNTIME_MAGIC, RUNTIME_VERSION]
    updated[14] = 6
    updated[38:40] = [0xFFFF, 0xFFFE]
    publisher = RuntimeSnapshotPublishModel(generation=2)
    visible_states = publisher.publish(tuple(updated), image)

    assert len(visible_states) == 5
    for intermediate in visible_states[:-1]:
        with pytest.raises(ValueError):
            RuntimeSnapshot.from_words(intermediate)
    final = RuntimeSnapshot.from_words(visible_states[-1])
    assert final.generation == 4
    assert final.program_state == 6
    assert final.pose_um[0] == -2
