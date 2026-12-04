from __future__ import annotations

import struct

import pytest

from scara_studio.psoc_direct import (
    CMD_MOVE_J,
    MOTION_BASE_HR,
    MOTION_DONE,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
    _i32,
)
from test_direct_sequence_service import (
    IncrementalClient,
    RecordingClient,
    arm_for_write,
    fresh_snapshot,
)


def _snapshot(now: float, counts: tuple[int, int, int]) -> DirectPsocSnapshot:
    base = fresh_snapshot(now)
    words = list(base.words)
    for axis, count in enumerate(counts):
        encoded = count & 0xFFFF_FFFF
        words[100 + axis * 2:102 + axis * 2] = [encoded >> 16, encoded & 0xFFFF]
    return DirectPsocSnapshot(tuple(words), base.ao_commands, now)


def _new_service(asynchronous: bool, counts: tuple[int, int, int], enabled_mask: int):
    now = 20.0
    client = IncrementalClient() if asynchronous else RecordingClient()
    service_type = DirectPsocAsyncService if asynchronous else DirectPsocService
    service = service_type(client, clock=lambda: now)
    arm_for_write(service, _snapshot(now, counts), now, enabled_mask=enabled_mask)
    return service, client, now


def _send_move(service, client, asynchronous: bool, now: float,
               axis_mask: int, targets: tuple[int, int, int], rpm: int):
    if not asynchronous:
        sequence = service.move_counts(axis_mask, targets, rpm, 8, 5000)
        offset, words = client.register_writes[-1]
        assert offset == MOTION_BASE_HR
        return sequence, words

    token = "move-xy"
    assert service.queue_action(
        "move_counts", axis_mask, targets, rpm, 8, 5000, token=token
    )
    service.advance(now=now)
    _tid, request, function, _timeout = client.started[-1]
    assert function == 16
    assert request[0] == 16
    assert struct.unpack(">HH", request[1:5]) == (MOTION_BASE_HR, 16)
    words = struct.unpack(">16H", request[6:])
    sequence = words[0]
    assert service.active_motion_identity is None

    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now, io_ready=True)
    assert ("action_finished", (token, True,
            f"MoveJ sequence {sequence} published", "move_counts")) in service.drain_events()
    assert service.active_motion_identity is not None
    assert service.busy  # FC16 echo confirms publication; only correlated DONE completes it.
    return sequence, words


def _assert_move_payload(words, axis_mask: int, targets: tuple[int, int, int],
                         speeds: tuple[int, int, int]) -> None:
    assert words[1] == CMD_MOVE_J
    assert words[12] == axis_mask
    assert tuple(_i32(words, 4 + 2 * axis) for axis in range(3)) == targets
    assert tuple(words[13:16]) == speeds


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_move_xy_uses_actual_encoder_distance_and_preserves_targets(asynchronous):
    service, client, now = _new_service(asynchronous, (0, 0, 0), enabled_mask=0b011)
    targets = (10_000, 5_000, 0)

    _sequence, words = _send_move(service, client, asynchronous, now, 0b011, targets, 100)

    _assert_move_payload(words, 0b011, targets, (100, 50, 100))


@pytest.mark.parametrize(
    ("counts", "targets", "axis_mask", "rpm", "speeds"),
    (
        ((10_000, 5_000, 0), (0, 2_500, 0), 0b011, 100, (100, 25, 100)),
        ((0, 0, 0), (7_000, -7_000, 0), 0b011, 80, (80, 80, 80)),
        ((0, 0, 0), (64, 10_000, 0), 0b011, 100, (100, 100, 100)),
        ((0, 0, 0), (65, 10_000, 0), 0b011, 100, (1, 100, 100)),
        ((-(1 << 31), (1 << 31) - 1, 0),
         ((1 << 31) - 1, -(1 << 31), 0), 0b011, 300, (300, 300, 300)),
        ((0, 0, 0), (1_000_000, -1_000_000, 500), 0b100, 70, (70, 70, 70)),
    ),
    ids=("reverse", "equal-distance", "at-tolerance", "over-tolerance",
         "signed-32-extremes", "z-only"),
)
def test_move_counts_coordinated_speed_edge_cases(counts, targets, axis_mask, rpm, speeds):
    service, client, now = _new_service(False, counts, enabled_mask=axis_mask)

    _sequence, words = _send_move(service, client, False, now, axis_mask, targets, rpm)

    _assert_move_payload(words, axis_mask, targets, speeds)


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_xy_targets_within_tolerance_still_complete_only_on_correlated_done(asynchronous):
    counts = (100, 200, 300)
    targets = (164, 264, 300)
    service, client, now = _new_service(asynchronous, counts, enabled_mask=0b011)

    sequence, words = _send_move(service, client, asynchronous, now, 0b011, targets, 60)
    _assert_move_payload(words, 0b011, targets, (60, 60, 60))
    identity = service.active_motion_identity
    assert identity is not None
    assert identity.sequence == sequence
    assert identity.command_code == CMD_MOVE_J
    assert identity.axis_mask == 0b011
    assert identity.session_generation == client.connection_generation
    assert service.busy

    terminal = list(fresh_snapshot(now + 0.1, sequence=sequence, state=MOTION_DONE).words)
    terminal[113] = CMD_MOVE_J
    service._advance_command(
        DirectPsocSnapshot(tuple(terminal), (0, 0, 0, 0), now + 0.1), now + 0.1
    )

    assert not service.busy
    assert service.active_motion_identity == identity


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_move_xy_does_not_bypass_unavailable_encoder_feedback(asynchronous):
    service, client, now = _new_service(asynchronous, (0, 0, 0), enabled_mask=0b011)
    words = list(service.snapshot.words)
    words[120] = 0xFFFF
    service.snapshot = DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), now)

    if asynchronous:
        assert service.queue_action(
            "move_counts", 0b011, (100, 50, 0), 100, 8, 5000, token="stale-xy"
        )
        service.advance(now=now)
        events = service.drain_events()
        assert any(event[0] == "action_finished" and event[1][0] == "stale-xy"
                   and event[1][1] is False and "stale" in event[1][2]
                   for event in events)
        assert client.started == []
    else:
        with pytest.raises(DirectPsocSafetyError, match="feedback is stale or unavailable"):
            service.move_counts(0b011, (100, 50, 0), 100, 8, 5000)
        assert client.register_writes == []


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_move_xy_does_not_bypass_enable_for_each_selected_axis(asynchronous):
    service, client, now = _new_service(asynchronous, (0, 0, 0), enabled_mask=0b001)

    if asynchronous:
        assert service.queue_action(
            "move_counts", 0b011, (100, 50, 0), 100, 8, 5000, token="disabled-xy"
        )
        service.advance(now=now)
        events = service.drain_events()
        assert any(event[0] == "action_finished" and event[1][0] == "disabled-xy"
                   and event[1][1] is False and "confirmed enable" in event[1][2]
                   for event in events)
        assert client.started == []
    else:
        with pytest.raises(DirectPsocSafetyError, match="confirmed enable"):
            service.move_counts(0b011, (100, 50, 0), 100, 8, 5000)
        assert client.register_writes == []
