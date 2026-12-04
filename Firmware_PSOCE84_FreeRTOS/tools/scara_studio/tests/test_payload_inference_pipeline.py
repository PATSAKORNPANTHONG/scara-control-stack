from __future__ import annotations

import struct
from dataclasses import dataclass, replace

import pytest

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.payload_inference import (
    PAYLOAD_INFERENCE_ABORTED,
    PAYLOAD_INFERENCE_RESULT_IR,
    PAYLOAD_INFERENCE_RESULT_WORDS,
)
from scara_studio.psoc_direct import (
    DIRECT_INPUT_WORDS,
    MOTION_IDLE,
    PAYLOAD_INFERENCE_CAPABILITY,
    DirectPsocAsyncService,
)

_CM33_FIXTURE_REVISION = 0x2345
_CM33_FIXTURE_SEQUENCE = 0x4567
_CM33_FIXTURE_BOOT = 42
_CM33_FIXTURE_SESSION = 0x12345678
_CM33_FIXTURE_TRIAL = 0x90ABCDEF


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _put_i32(words: list[int], offset: int, value: int) -> None:
    _put_u32(words, offset, value & 0xFFFF_FFFF)


def _cm33_result_register_fixture(*, state: int = 3, reason: int = 0) -> tuple[int, ...]:
    """Mirror the valid register image asserted by test_payload_inference_cm33.c."""
    words = [0] * PAYLOAD_INFERENCE_RESULT_WORDS
    # Values correspond to set_result() in tools/tests/test_payload_inference_cm33.c.
    words[0:8] = (
        0x504C, 1, state, reason, 1, 150,
        _CM33_FIXTURE_REVISION, _CM33_FIXTURE_SEQUENCE,
    )
    _put_u32(words, 8, _CM33_FIXTURE_BOOT)
    _put_u32(words, 10, _CM33_FIXTURE_SESSION)
    _put_u32(words, 12, _CM33_FIXTURE_TRIAL)
    _put_i32(words, 14, -1_234_567)
    _put_u32(words, 16, 0x00010203)
    _put_u32(words, 18, 0x00040506)
    _put_u32(words, 20, 0x11223344)
    _put_u32(words, 22, 0x55667788)
    _put_u32(words, 24, 8)
    return tuple(words)


def _main_input_fixture() -> tuple[int, ...]:
    words = [0] * DIRECT_INPUT_WORDS
    words[80] = 8
    words[81] = PAYLOAD_INFERENCE_CAPABILITY
    words[91:94] = (20, 20, 20)
    words[97] = MOTION_IDLE
    words[99] = 0x0007
    words[120] = 35
    return tuple(words)


def _fc04_response(words: tuple[int, ...]) -> bytes:
    data = struct.pack(f">{len(words)}H", *words)
    return bytes((4, len(data))) + data


def _fc03_response(words: tuple[int, ...] = (0, 0, 0, 0)) -> bytes:
    data = struct.pack(f">{len(words)}H", *words)
    return bytes((3, len(data))) + data


class _Client:
    connected = True
    connection_generation = 1
    timeout_s = 1.0


def _studio_snapshot_from_cm33_registers(
    result_words: tuple[int, ...],
):
    """Pass fixture registers through Studio's normal monitor and decoder path."""
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    flow = service._poll_monitor()

    request = next(flow)
    assert request.pdu == struct.pack(">BHH", 4, 0, DIRECT_INPUT_WORDS)
    request = flow.send((_fc04_response(_main_input_fixture()), 10.0, 10.0))
    assert request.pdu == struct.pack(">BHH", 3, 0, 4)
    request = flow.send((_fc03_response(), 10.0, 10.0))
    assert request.pdu == struct.pack(
        ">BHH", 4, PAYLOAD_INFERENCE_RESULT_IR, PAYLOAD_INFERENCE_RESULT_WORDS
    )

    with pytest.raises(StopIteration) as stopped:
        flow.send((_fc04_response(result_words), 10.0, 10.0))
    snapshot = stopped.value.value
    assert snapshot.payload_inference is not None
    return snapshot


@dataclass(frozen=True)
class _MotionIdentity:
    sequence: int
    command_code: int
    axis_mask: int
    session_generation: int


def _runner_waiting_for_inference(snapshot):
    statuses = []
    actions = []
    now = 10.0
    session = (object(), 1)
    identity = _MotionIdentity(_CM33_FIXTURE_SEQUENCE, 1, 0x04, 1)
    current_snapshot = [replace(snapshot, payload_inference=None)]

    def queue_action(kind, *args, token=""):
        actions.append((kind, args, token))
        return True

    runner = DirectPsocSequenceRunner(
        queue_action=queue_action,
        snapshot_supplier=lambda: current_snapshot[0],
        precondition=lambda **_kwargs: None,
        stop_allowed=lambda: True,
        disarm_allowed=lambda: True,
        session_supplier=lambda: session,
        motion_identity_supplier=lambda: identity,
        armed_supplier=lambda: True,
        status_changed=statuses.append,
        monotonic=lambda: now,
    )
    # Arrange the same correlated DONE + service-idle boundary used by the
    # runner tests, then let the register-poll result arrive during its wait.
    runner._state = "running"
    runner._session = session
    runner._connection_session = session
    runner._current_block_occurrence = 1
    runner._current = {
        "id": "move_z",
        "type": "move_z_counts",
        "payload_estimate": True,
    }
    runner._payload_tag_context = {
        "session_id": _CM33_FIXTURE_SESSION,
        "trial_id": _CM33_FIXTURE_TRIAL,
        "revision": _CM33_FIXTURE_REVISION,
    }
    runner._payload_inference_boot_id = _CM33_FIXTURE_BOOT
    runner._motion_ticket = identity
    runner._motion_done_confirmed = True
    runner._motion_done_detail = (
        f"Fresh controller feedback confirmed sequence {identity.sequence} and DONE."
    )
    runner._motion_idle_observation = (
        runner._run_counter,
        1,
        session,
        identity,
    )
    runner._motion_identity_supplier = lambda: identity
    runner._tick_motion_idle(now)
    assert runner.state == "running"

    current_snapshot[0] = snapshot
    runner.tick()
    return runner, statuses, actions


def test_cm33_register_fixture_flows_through_studio_decode_and_runner_correlation():
    snapshot = _studio_snapshot_from_cm33_registers(_cm33_result_register_fixture())
    result = snapshot.payload_inference

    assert result is not None
    assert result.valid
    assert result.mass_mg == -1_234_567
    assert result.mass_g == -1234.567
    assert (
        result.producer_boot,
        result.tag_revision,
        result.motion_sequence,
        result.session_id,
        result.trial_id,
    ) == (
        _CM33_FIXTURE_BOOT,
        _CM33_FIXTURE_REVISION,
        _CM33_FIXTURE_SEQUENCE,
        _CM33_FIXTURE_SESSION,
        _CM33_FIXTURE_TRIAL,
    )

    runner, statuses, actions = _runner_waiting_for_inference(snapshot)

    assert runner.state == "completed"
    assert "payload estimate -1234.567 g is valid" in statuses[-1].message.lower()
    assert actions == []


@pytest.mark.parametrize(
    ("word_offset", "value", "is_u32"),
    (
        (6, 0x2344, False),  # tag revision
        (7, 0x4566, False),  # motion sequence
        (8, 43, True),  # producer boot
        (10, 0x12345679, True),  # tag session
        (12, 0x90ABCDEE, True),  # tag trial
    ),
)
def test_stale_cm33_identity_cannot_complete_a_different_runner_request(
    word_offset: int,
    value: int,
    is_u32: bool,
):
    words = list(_cm33_result_register_fixture())
    if is_u32:
        _put_u32(words, word_offset, value)
    else:
        words[word_offset] = value
    snapshot = _studio_snapshot_from_cm33_registers(tuple(words))
    assert snapshot.payload_inference is not None

    runner, _statuses, actions = _runner_waiting_for_inference(snapshot)

    assert runner.state == "running"
    assert runner.current_block_id == "move_z"
    assert actions == []


def test_matching_aborted_cm33_register_result_finishes_without_exposing_mass():
    snapshot = _studio_snapshot_from_cm33_registers(
        _cm33_result_register_fixture(state=PAYLOAD_INFERENCE_ABORTED, reason=3)
    )
    result = snapshot.payload_inference

    assert result is not None
    assert result.terminal
    assert not result.valid
    assert result.mass_g is None

    runner, statuses, actions = _runner_waiting_for_inference(snapshot)

    assert runner.state == "completed"
    assert "estimate unavailable" in statuses[-1].message.lower()
    assert "aborted" in statuses[-1].message.lower()
    assert actions == []
