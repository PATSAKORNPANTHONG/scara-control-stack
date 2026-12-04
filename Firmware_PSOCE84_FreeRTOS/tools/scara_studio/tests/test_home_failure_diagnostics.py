from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from scara_studio.psoc_direct import (
    CMD_HOME_OFFSET,
    DirectPsocSafetyError,
    MOTION_FAULT_RTU,
    MOTION_STOPPING,
)
from test_psoc_direct import make_async_armed_service


def _set_snapshot_words(service, now: float, **updates: int) -> None:
    words = list(service.snapshot.words)
    for name, value in updates.items():
        words[{"accepted_sequence": 96, "motion_state": 97, "motion_fault": 98,
               "active_command": 113, "rtu_requests": 114, "rtu_success": 115,
               "rtu_empty_timeout": 116, "rtu_invalid_frame": 117,
               "rtu_last_rx_bytes": 118, "rtu_last_result": 119}[name]] = value
    service.snapshot = replace(
        service.snapshot,
        words=tuple(words),
        received_monotonic_s=now,
        input_word_received_monotonic_s=(now,) * len(words),
        safety_received_monotonic_s=now,
    )


def test_home_timeout_logs_original_identity_and_transport_snapshot_once(caplog):
    service, _client, now = make_async_armed_service()
    sequence = 41
    started = now[0]
    deadline = started + 60.0
    service._busy = True
    service._active_command = "home_offset_all"
    service._active_sequence = sequence
    service._active_axis_mask = 0x0007
    service._active_started_s = started
    service._active_deadline_s = deadline
    service._active_targets = (-54_000, 187_000, 650_000)
    service._last_heartbeat_s = deadline - 0.05
    _set_snapshot_words(
        service, deadline,
        accepted_sequence=40,
        motion_state=MOTION_STOPPING,
        motion_fault=MOTION_FAULT_RTU,
        active_command=CMD_HOME_OFFSET,
        rtu_requests=200,
        rtu_success=190,
        rtu_empty_timeout=3,
        rtu_invalid_frame=7,
        rtu_last_rx_bytes=0,
        rtu_last_result=2,
    )
    caplog.set_level(logging.WARNING, logger="scara_studio.psoc_direct")

    service.advance(now=deadline)
    service.advance(now=deadline + 0.01)

    messages = [record.message for record in caplog.records if "HOME command timeout" in record.message]
    assert len(messages) == 1
    message = messages[0]
    assert "command=home_offset_all" in message
    assert "sequence=41" in message
    assert "axis_mask=0x07" in message
    assert "elapsed=60000.0 ms" in message
    assert "deadline=60000.0 ms" in message
    assert "targets=(-54000,187000,650000)" in message
    assert "state=5" in message and "fault=0x0002" in message
    assert "rtu_requests=200" in message and "rtu_last_rx_bytes=0" in message
    assert "rtu_last_result=2" in message
    assert "causality=unconfirmed" in message


def test_home_fault_error_keeps_prefix_and_explains_stopping_rtu_fault():
    service, _client, now = make_async_armed_service()
    _set_snapshot_words(
        service, now[0],
        accepted_sequence=41,
        motion_state=MOTION_STOPPING,
        motion_fault=MOTION_FAULT_RTU,
        active_command=CMD_HOME_OFFSET,
    )

    with pytest.raises(DirectPsocSafetyError) as error:
        service._require_home_axis_ready(service.snapshot, 0, now[0])

    message = str(error.value)
    assert message.startswith("Home command is blocked by a PSoC motion fault")
    assert "state=5" in message
    assert "fault=0x0002" in message and "RTU error" in message
    assert "reason=fault" in message
    assert "accepted_sequence=41" in message
    assert "done_identity=unavailable" in message


def test_nonhome_timeout_does_not_emit_home_timeout_diagnostic(caplog):
    service, _client, now = make_async_armed_service()
    service._busy = True
    service._active_command = "move_counts"
    service._active_sequence = 41
    service._active_axis_mask = 1
    service._active_started_s = now[0]
    service._active_deadline_s = now[0] + 0.1
    caplog.set_level(logging.WARNING, logger="scara_studio.psoc_direct")

    service.advance(now=service._active_deadline_s)

    assert not any("HOME command timeout" in record.message for record in caplog.records)


def test_done_diagnostic_labels_sequence_match_without_claiming_full_completion():
    service, _client, now = make_async_armed_service()
    service._active_sequence = 41
    _set_snapshot_words(service, now[0], accepted_sequence=41, motion_state=3,
                        active_command=0)
    message = service._motion_closure_diagnostic("test", now[0])
    assert "done_identity=sequence_matching_done" in message
    assert "done_identity=matching_done" not in message
