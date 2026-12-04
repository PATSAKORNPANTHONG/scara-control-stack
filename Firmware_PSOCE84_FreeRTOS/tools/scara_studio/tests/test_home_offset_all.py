from __future__ import annotations

import struct
from dataclasses import replace

import pytest

from scara_studio.psoc_direct import (
    CMD_HOME_OFFSET,
    CMD_READ_HOME_CONFIG,
    CMD_STOP,
    DIRECT_ARMED_SAFETY_BASE_IR,
    DIRECT_ARMED_SAFETY_WORDS,
    DIRECT_HOME_CONFIG_BASE_IR,
    DirectPsocSafetyError,
    HOME_CONFIG_WORDS,
    MOTION_BASE_HR,
    MOTION_DONE,
    MOTION_FAULT,
)
from test_psoc_direct import (
    IncrementalDirectClient,
    complete_command,
    make_async_armed_service,
    make_service,
    read_home_config,
)


def _read_config_async(service, client, now, axis: int, *, masks=None) -> int:
    if masks is None:
        masks = (1 << axis, 1 << axis, 1 << axis, 0)
    assert service.queue_action("submit", "read_home_config", axis, token=f"cmd8-{axis}")
    service.advance(now=now[0])
    request = client.started[-1][1]
    words = struct.unpack(">16H", request[6:])
    assert request[0] == 16 and words[1] == CMD_READ_HOME_CONFIG
    sequence = words[0]
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)

    client.words[96] = sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    client.words[
        DIRECT_HOME_CONFIG_BASE_IR:
        DIRECT_HOME_CONFIG_BASE_IR + HOME_CONFIG_WORDS
    ] = list(masks)
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(
        ">BHH", 4, DIRECT_ARMED_SAFETY_BASE_IR, DIRECT_ARMED_SAFETY_WORDS
    )
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert not service.busy
    assert service.home_config_for_axis(axis) is not None
    assert not any(pdu[0] == 3 for _tid, pdu, _function, _timeout in client.started)
    return sequence


def test_sync_home_offset_all_requires_three_fresh_configs_and_publishes_one_cmd10():
    service, client, _now = make_service()
    service.poll()
    service.arm()

    for axis in range(3):
        read_home_config(
            service,
            client,
            axis=axis,
            masks=(1 << axis, 1 << axis, 1 << axis, 0),
        )

    expected = tuple(
        (1 << axis, 1 << axis, 1 << axis, 0) for axis in range(3)
    )
    for axis in range(3):
        assert service.home_config_for_axis(axis) == (
            expected[axis], axis, service.home_config_for_axis(axis)[2],
            client.connection_generation,
        )

    targets = (12345, -23456, 3210)
    sequence = service.home_offset_all(targets, rpm=135, accel=42)
    packet = client.command_writes[-1][1]

    assert packet[0] == sequence
    assert packet[1] == CMD_HOME_OFFSET
    assert packet[12] == 0b111
    assert packet[2:4] == [42, 135]
    assert tuple(
        struct.unpack(">i", struct.pack(">HH", *packet[4 + 2 * axis:6 + 2 * axis]))[0]
        for axis in range(3)
    ) == targets
    assert packet[10:12] == [0, 60_000]
    assert [item[1][1] for item in client.command_writes].count(CMD_HOME_OFFSET) == 1


def test_home_offset_all_rejects_missing_stale_or_invalid_axis_config_without_cmd10():
    service, client, now = make_service()
    service.poll()
    service.arm()
    with pytest.raises(DirectPsocSafetyError, match="fresh HOME CONFIG.*axis 1"):
        service.home_offset_all((10, 20, 30), 50, 10)
    assert client.command_writes == []

    for axis in range(3):
        read_home_config(service, client, axis=axis, masks=(0, 1 << axis, 0, 0))
    now[0] += 9.001
    service.snapshot = client.read_snapshot()
    with pytest.raises(DirectPsocSafetyError, match="fresh HOME CONFIG.*axis 1"):
        service.home_offset_all((10, 20, 30), 50, 10)
    assert [item[1][1] for item in client.command_writes].count(CMD_HOME_OFFSET) == 0

    # In a fresh service, verify the firmware's noLimit guard remains enforced.
    service, client, _now = make_service()
    service.poll()
    service.arm()
    for axis in range(3):
        read_home_config(
            service, client, axis=axis,
            masks=(0, 1 << axis, 0, (1 << axis) if axis == 1 else 0),
        )
    with pytest.raises(DirectPsocSafetyError, match="axis 2.*noLimit"):
        service.home_offset_all((10, 20, 30), 50, 10)
    assert [item[1][1] for item in client.command_writes].count(CMD_HOME_OFFSET) == 0


def test_async_home_offset_all_acceptance_is_not_done_and_reference_needs_mask7_done():
    service, client, now = make_async_armed_service()
    for axis in range(3):
        _read_config_async(service, client, now, axis)
        assert service.home_config_for_axis(axis) is not None

    targets = (100, -200, 300)
    assert service.queue_action(
        "home_offset_all", targets, 77, 25, token="home-all"
    )
    service.advance(now=now[0])
    request = client.started[-1][1]
    words = struct.unpack(">16H", request[6:])
    sequence = words[0]
    assert words[1] == CMD_HOME_OFFSET
    assert words[12] == 0b111
    assert not service.busy  # The FC16 request has started; its reply is not DONE.
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    assert service.busy and service._active_command == "home_offset_all"
    assert service.referenced_axis_mask == 0
    assert any(
        name == "action_finished" and item[0] == "home-all" and item[1]
        and str(sequence) in item[2]
        for name, item in service.drain_events()
    )

    client.words[96] = sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_HOME_OFFSET
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert not service.busy
    assert service.command_status == "done"
    assert service.referenced_axis_mask == 0b111


def test_home_config_axis_cache_is_session_bound_and_cleared_by_stop():
    service, client, _now = make_service()
    service.poll()
    service.arm()
    read_home_config(service, client, axis=0, masks=(0, 1, 0, 0))
    read_home_config(service, client, axis=1, masks=(0, 2, 0, 0))
    assert service.home_config_for_axis(0) is not None
    assert service.home_config_for_axis(1) is not None
    assert service.home_config_for_axis(2) is None

    client.connection_generation += 1
    assert service.home_config_for_axis(0) is None
    assert service.home_config_for_axis(1) is None

    # A new-session read re-arms state; STOP invalidates every axis entry.
    service.poll()
    service.arm()
    read_home_config(service, client, axis=0, masks=(0, 1, 0, 0))
    service.submit("stop")
    assert all(service.home_config_for_axis(axis) is None for axis in range(3))


def _publish_async_home_all():
    service, client, now = make_async_armed_service()
    for axis in range(3):
        _read_config_async(service, client, now, axis)
    assert service.queue_action("home_offset_all", (100, -200, 300), 77, 25, token="all")
    service.advance(now=now[0])
    packet = client.started[-1][1]
    sequence = struct.unpack(">16H", packet[6:])[0]
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    assert service._active_command == "home_offset_all"
    return service, client, now, sequence


@pytest.mark.parametrize(
    ("terminal_case", "expected_busy", "expected_status"),
    (
        ("stale_sequence", True, "awaiting_acceptance"),
        ("wrong_command", True, "awaiting_acceptance"),
        ("wrong_mask_identity", False, "done"),
        ("fault", False, "fault"),
        ("session_change", False, "disconnected"),
    ),
)
def test_mask7_home_done_negative_terminal_identity_never_grants_reference(
    terminal_case, expected_busy, expected_status
):
    service, client, now, sequence = _publish_async_home_all()
    if terminal_case == "session_change":
        client.connection_generation += 1
        service.advance(now=now[0])
    else:
        client.words[96] = sequence - 1 if terminal_case == "stale_sequence" else sequence
        client.words[97] = MOTION_FAULT if terminal_case == "fault" else MOTION_DONE
        client.words[98] = 0x0004 if terminal_case == "fault" else 0
        client.words[113] = (
            CMD_READ_HOME_CONFIG
            if terminal_case == "wrong_command"
            else CMD_HOME_OFFSET
        )
        if terminal_case == "wrong_mask_identity":
            service._active_motion_identity = replace(
                service._active_motion_identity, axis_mask=0x0003
            )
        service._next_poll_s = now[0]
        service.advance(now=now[0])
        client.complete(IncrementalDirectClient.read_response(4, client.words))
        service.advance(now=now[0], io_ready=True)

    assert service.busy is expected_busy
    assert service.command_status == expected_status
    assert service.referenced_axis_mask == 0


def test_mask7_home_timeout_sends_stop_without_granting_reference():
    service, client, now, sequence = _publish_async_home_all()
    # Exercise the command-deadline branch while keeping the 250 ms lease live.
    service._active_deadline_s = now[0] + 0.100
    now[0] = service._active_deadline_s

    service.advance(now=now[0])
    stop_packet = struct.unpack(">16H", client.started[-1][1][6:])
    assert stop_packet[1] == CMD_STOP
    assert service.referenced_axis_mask == 0
    assert service._active_command == "home_offset_all"
    assert client.pending  # Timeout STOP is in flight; no terminal DONE is inferred.
    assert service.referenced_axis_mask == 0
    assert sequence != stop_packet[0]

    # A repeated timer tick while STOP FC16 is pending must not re-arm the
    # expired Home ALL deadline or queue a duplicate STOP.
    service.advance(now=now[0])
    assert client.pending
    assert not service._timeout_stop_due
    assert not any(kind == "stop_timeout" for kind, _args, _token in service._actions)
    assert sum(
        1 for _tid, pdu, _function, _timeout in client.started
        if len(pdu) >= 7 and pdu[0] == 16
        and struct.unpack(">H", pdu[1:3])[0] == MOTION_BASE_HR
        and struct.unpack(">16H", pdu[6:])[1] == CMD_STOP
    ) == 1

    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    assert service._active_command == "stop"
    assert service.command_status == "timeout_stopping"
    assert service.referenced_axis_mask == 0
    stop_requests = [
        pdu for _tid, pdu, _function, _timeout in client.started
        if len(pdu) >= 7 and pdu[0] == 16
        and struct.unpack(">H", pdu[1:3])[0] == MOTION_BASE_HR
        and struct.unpack(">16H", pdu[6:])[1] == CMD_STOP
    ]
    assert len(stop_requests) == 1


def test_mask7_home_stop_preemption_clears_configs_and_old_done_cannot_reference():
    service, client, now, home_sequence = _publish_async_home_all()
    assert service.home_config_for_axis(0) is not None
    assert service.queue_action("stop", token="stop-all")
    service.advance(now=now[0])
    stop_packet = struct.unpack(">16H", client.started[-1][1][6:])
    assert stop_packet[1] == CMD_STOP
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    assert service._active_command == "stop"
    assert service.referenced_axis_mask == 0
    assert all(service.home_config_for_axis(axis) is None for axis in range(3))

    client.words[96] = home_sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_HOME_OFFSET
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert service.referenced_axis_mask == 0
