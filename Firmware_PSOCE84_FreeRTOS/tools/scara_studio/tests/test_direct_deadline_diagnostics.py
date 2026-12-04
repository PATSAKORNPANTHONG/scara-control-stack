from __future__ import annotations

import struct

import pytest

from scara_studio.psoc_direct import (
    CMD_READ_HOME_CONFIG,
    DirectPsocSafetyError,
    MOTION_DONE,
    MOTION_BASE_HR,
    PLC_WATCHDOG_TIMEOUT_MS,
)
from test_psoc_direct import IncrementalDirectClient, make_async_armed_service


def _start_async_home_config(service, client, now):
    assert service.queue_action("submit", "read_home_config", 0, token="cmd8")
    service.advance(now=now[0])
    cmd8_words = struct.unpack(">16H", client.started[-1][1][6:])
    sequence = cmd8_words[0]
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)

    client.words[96] = sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    client.words[121:125] = [0b001, 0b001, 0b001, 0]
    service._next_poll_s = now[0]
    return sequence


def test_slow_fc04_caches_matching_home_config_without_secondary_fc03():
    service, client, now = make_async_armed_service()
    service._keepalive_mode = "fc04"
    service._last_armed_safety_read_ms = 78.0
    service._last_heartbeat_s = now[0]

    sequence = _start_async_home_config(service, client, now)
    # Wait 62 ms after the CMD8 FC16 response before its matching DONE poll.
    now[0] += 0.062
    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)

    # The 78 ms FC04 contains both the matching CMD8 DONE and its published
    # Home Config image in IR121..IR124, so it completes without an FC03 read.
    now[0] += 0.078
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert service.command_status == "done"
    assert not service.busy
    assert service.home_config_masks == (0b001, 0b001, 0b001, 0)
    assert service.home_config_axis == 0
    assert service.home_config_sequence == sequence
    assert service.home_config_for_axis(0) == (
        (0b001, 0b001, 0b001, 0), 0, sequence, client.connection_generation
    )
    assert service.home_config_for_axis(1) is None
    assert sum(request[1][0] == 16 for request in client.started) == 1
    assert not any(request[1][0] == 3 for request in client.started)
    assert service.enabled
    assert now[0] - service._last_heartbeat_s < PLC_WATCHDOG_TIMEOUT_MS / 1000.0


def test_88ms_fc04_caches_matching_home_config_without_fc03():
    service, client, now = make_async_armed_service()
    service._keepalive_mode = "fc04"
    service._last_armed_safety_read_ms = 88.0
    service._last_heartbeat_s = now[0]

    sequence = _start_async_home_config(service, client, now)
    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)

    # Even with an 88 ms FC04 duration, Home Config comes from this correlated
    # full-map frame, avoiding the secondary FC03 transaction.
    now[0] += 0.088
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert service.command_status == "done"
    assert not service.busy
    assert service.home_config_masks == (0b001, 0b001, 0b001, 0)
    assert service.home_config_axis == 0
    assert service.home_config_sequence == sequence
    assert service.home_config_for_axis(0) == (
        (0b001, 0b001, 0b001, 0), 0, sequence,
        client.connection_generation,
    )
    assert service.home_config_for_axis(1) is None
    assert sum(request[1][0] == 16 for request in client.started) == 1
    assert not any(request[1][0] == 3 for request in client.started)
    assert service.enabled
    assert client.connected
    assert now[0] - service._last_heartbeat_s < PLC_WATCHDOG_TIMEOUT_MS / 1000.0


def test_armed_idle_ao_action_returns_to_fc04_without_secondary_fc03():
    service, client, now = make_async_armed_service()
    service._keepalive_mode = "fc04"
    service._last_armed_safety_read_ms = 78.0
    service._last_heartbeat_s = now[0]
    service._next_poll_s = now[0]

    assert service.queue_action("write_ao", 0, 2500, token="ao-idle")
    service.advance(now=now[0])
    ao_write = client.started[-1][1]
    assert ao_write == struct.pack(">BHH", 6, 0, 2500)

    now[0] += 0.062
    client.complete(ao_write)
    service.advance(now=now[0], io_ready=True)

    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    assert all(request[1][0] != 3 for request in client.started)
    assert service.enabled

