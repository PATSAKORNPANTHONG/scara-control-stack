"""PLC mailbox acceptance must not outrun downstream motion identity."""

import pytest

from scara_studio.opcua_control import (
    OP_MOVE_J, OP_STOP, RESULT_ACCEPTED, OpcUaControlError,
    OpcUaControlInterruptedError, OpcUaControlService,
)
from scara_studio.psoc_direct import CMD_MOVE_J
from test_opcua_control import _FakeClient, _frame, _fresh_raw
from test_direct_psoc_runner import (
    _Harness, _MotionIdentity, _MotionSnapshot, _document, _encoder_point, _move,
)


def _pending_move():
    clock = [10.0]
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(
        client, clock=lambda: clock[0],
        sleeper=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    owner = 0x12345678
    baseline = _frame(generation=2, owner=owner, raw_words=_fresh_raw(sequence=31), armed=True)
    client.last_frame = baseline
    service._session_id = owner
    service._owns_session = True
    service._armed = True
    service._last_frame = baseline
    service._snapshot = service._snapshot_from_frame(baseline)
    pending = service._send_request(OP_MOVE_J, axis_mask=7, targets=(1, 2, 3), rpm=(10, 10, 10))

    def ack(generation, raw_sequence):
        return _frame(
            generation=generation, owner=owner, request=pending.request_id,
            operation=OP_MOVE_J, result=RESULT_ACCEPTED, axis_mask=7,
            firmware_command=CMD_MOVE_J, sequence=32, armed=True,
            raw_words=_fresh_raw(sequence=raw_sequence, state=2, command=CMD_MOVE_J),
            observed_s=clock[0],
        )

    return clock, client, service, pending, ack


def test_move_ack_waits_for_downstream_identity_and_streams_frames():
    clock, client, service, pending, ack = _pending_move()
    published = []
    service.set_wait_frame_observer(lambda snapshot, frame: published.append(frame))
    client.frames.extend([ack(4, 31), ack(6, 32)])

    result = service._wait_for_ack(pending, timeout_s=1.0)

    assert result.generation == 6
    assert service.active_motion_identity.sequence == 32
    assert service.active_motion_identity.axis_mask == 7
    assert [frame.generation for frame in published] == [4, 6]
    assert service.busy  # Acceptance is still not terminal DONE.
    assert len(client.requests) == 1
    assert clock[0] > 10.0


def test_move_ack_without_downstream_identity_times_out_without_resubmit():
    _clock, client, service, pending, ack = _pending_move()
    client.frames.append(ack(4, 31))
    with pytest.raises(OpcUaControlError, match="Timed out"):
        service._wait_for_ack(pending, timeout_s=0.11)
    assert service.active_motion_identity is None
    assert [words[6] for words, _commit in client.requests] == [OP_MOVE_J, OP_STOP]


def test_move_identity_wait_yields_to_stop():
    _clock, client, service, pending, ack = _pending_move()
    client.frames.append(ack(4, 31))
    service.set_interrupt_check(lambda: pending.acknowledged)
    with pytest.raises(OpcUaControlInterruptedError):
        service._wait_for_ack(pending, timeout_s=1.0)
    assert service.active_motion_identity is None
    assert len(client.requests) == 1


@pytest.mark.parametrize("ticket_generation,owner_change,accepted", [
    (1, False, True), (0x12345678, False, False), (2, False, False),
    (1, True, False),
])
def test_codesys_motion_ticket_uses_transport_generation_and_pins_owner(
    ticket_generation, owner_change, accepted,
):
    harness = _Harness()
    transport = harness.session
    harness.session = (transport, 0x12345678)
    harness.snapshot = _MotionSnapshot(harness.now)
    runner = harness.runner()
    runner.set_backend_mode("codesys")
    runner._connection_session_supplier = lambda: transport
    document = _document([_move()], points=[_encoder_point()], mode="codesys")
    document["codesys_execution"] = "encoder_counts"
    assert runner.start(
        document, confirmed_exclusive_control=True,
        expected_session=harness.session, expected_connection_session=transport,
    )
    if owner_change:
        harness.session = (transport, 0x12345679)
    harness.motion_identity = _MotionIdentity(42, CMD_MOVE_J, 3, ticket_generation)
    runner.on_action_finished(harness.actions[-1][2], True, "accepted")
    assert (runner.state == "running") is accepted
    assert [kind for kind, _args, _token in harness.actions].count("stop") <= 1
    if accepted:
        identity = harness.motion_identity
        assert not runner.on_service_idle("done", motion_identity=identity, service_session=(transport[0], 2))
        assert not runner.on_service_idle("done", motion_identity=identity, service_session=harness.session)
        assert runner.on_service_idle("done", motion_identity=identity, service_session=transport)
        harness.session = (transport, 0x12345679)
        assert not runner.on_service_idle("done", motion_identity=identity, service_session=transport)
