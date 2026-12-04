"""Home configuration remains valid when source telemetry ages during CMD8."""

import struct
from dataclasses import replace

import pytest

from scara_studio.psoc_direct import (
    CMD_READ_HOME_CONFIG,
    DirectPsocSnapshot,
    DirectPsocSafetyError,
    MOTION_BASE_HR,
    MOTION_DONE,
)
from test_psoc_direct import IncrementalDirectClient, make_async_armed_service, make_service


def test_async_cmd8_uses_correlated_fc04_home_config_without_fc03():
    service, client, now = make_async_armed_service()
    service._keepalive_mode = "fc04"
    sequence = 41
    words = list(client.words)
    words[96] = sequence
    words[97] = MOTION_DONE
    words[98] = 0
    words[113] = CMD_READ_HOME_CONFIG
    words[121:125] = [0, 1, 0, 0]
    client.words = words
    service._busy = True
    service._active_command = "read_home_config"
    service._active_sequence = sequence
    service._active_axis_mask = 1
    service._active_started_s = now[0]
    service._active_deadline_s = now[0] + 60.0
    service._home_config_read_pending = (
        client.connection_generation, 0, sequence, now[0]
    )
    service._last_heartbeat_s = now[0]
    service._last_armed_safety_read_ms = 78.0
    service.snapshot = replace(
        service.snapshot,
        words=tuple(words),
        received_monotonic_s=now[0],
        safety_fc04_elapsed_ms=78.0,
        safety_received_monotonic_s=now[0],
        input_word_received_monotonic_s=(now[0],) * 125,
    )
    generator = service._read_pending_home_config_async(service.snapshot, now[0])
    with pytest.raises(StopIteration):
        next(generator)
    assert service._home_config_read_pending is None
    assert service.home_config_masks == (0, 1, 0, 0)
    assert service.command_status == "done"
    assert not client.started


def test_sync_cmd8_delayed_done_caches_config_but_stale_feedback_blocks_home_offset():
    service, client, now = make_service()
    client.words[91] = 350
    client.words[120] = 350
    client.home_config_words = (0, 1, 0, 0)
    service.poll()
    service.arm()
    client.after_command_return = lambda: now.__setitem__(0, now[0] + 0.070)

    sequence = service.submit("read_home_config", 0)
    now[0] += 0.100
    client.words[91] = 20
    client.words[120] = 700
    client.accepted_sequence = sequence
    client.active_command = CMD_READ_HOME_CONFIG
    client.motion_state = MOTION_DONE
    service.poll()
    assert service.command_status == "reading_home_config"

    service.poll()

    assert service.command_status == "done"
    assert service.home_config_masks == (0, 1, 0, 0)
    writes_before = len(client.command_writes)
    with pytest.raises(DirectPsocSafetyError, match="fresh online, axis status, and encoder"):
        service.submit("home_offset", 0, 123, 10, 10)
    assert len(client.command_writes) == writes_before


def test_async_delayed_cmd8_done_caches_config_but_stale_feedback_blocks_home_offset():
    service, client, now = make_async_armed_service()
    service._keepalive_mode = "fc04"
    client.words[91] = 350
    client.words[120] = 350
    service.snapshot = DirectPsocSnapshot(
        tuple(client.words), client.ao_commands, now[0],
        fc04_elapsed_ms=1.0, fc03_elapsed_ms=0.0, ao_commands_fresh=True,
        input_word_received_monotonic_s=(now[0],) * 125,
        ao_commands_received_monotonic_s=now[0],
        safety_fc04_elapsed_ms=1.0, safety_received_monotonic_s=now[0],
    )
    assert service.queue_action("submit", "read_home_config", 0, token="cmd8")
    service.advance(now=now[0])
    cmd8_words = struct.unpack(">16H", client.started[-1][1][6:])
    sequence = cmd8_words[0]

    # FC16 takes 60 ms; the drive completes CMD8 80 ms later. Encoder and
    # axis-status source ages are still valid at dispatch and CMD8 completion.
    now[0] += 0.060
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    now[0] += 0.080
    client.words[91] = 490
    client.words[120] = 490
    client.words[96] = sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    client.words[121:125] = [0, 1, 0, 0]
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)

    # The safety FC04 takes 30 ms. Axis status remains fresh, but the source
    # encoder sample reaches the 700 ms freshness limit and is no longer valid.
    now[0] += 0.030
    client.words[91] = 20
    client.words[120] = 700
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert service.command_status == "done"
    assert service.home_config_masks == (0, 1, 0, 0)
    assert not any(request[1][0] == 3 for request in client.started)

    writes_before = sum(request[1][0] == 16 for request in client.started)
    assert service.queue_action("submit", "home_offset", 0, 123, token="cmd10")
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    now[0] += 0.010
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert service.home_config_masks == (0, 1, 0, 0)
    assert sum(request[1][0] == 16 for request in client.started) == writes_before
    events = service.drain_events()
    assert any(
        name == "action_finished" and item[0] == "cmd10" and not item[1]
        and "fresh online, axis status, and encoder" in item[2]
        for name, item in events
    ), (service.enabled, service.command_status, service.snapshot.effective_source_age_ms(120, now[0]),
        service._flow_kind, service._pending_tid, list(service._actions), events)
