from __future__ import annotations

import pytest
from scara_studio.live_monitor import LiveStatusError, ReadOnlyLiveMonitor
from scara_studio.protocol import ControlResult, RuntimeSnapshot


def _status_pair(
    *,
    control_boot_id: int = 0,
    runtime_boot_id: int = 0,
    capabilities: int = 0,
    control_session_id: int = 0,
    runtime_session_id: int = 0,
    control_revision: int = 0,
    runtime_revision: int = 0,
    control_crc: int = 0,
    runtime_crc: int = 0,
    control_calibration_fingerprint: int = 0,
    runtime_calibration_fingerprint: int = 0,
    control_tool_fingerprint: int = 0,
    runtime_tool_fingerprint: int = 0,
    runtime_generation: int = 2,
    control_generation: int | None = None,
    uptime_ms: int = 100,
) -> tuple[ControlResult, RuntimeSnapshot]:
    control = ControlResult(
        capabilities=capabilities,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=control_boot_id,
        session_id=control_session_id,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=control_revision,
        active_crc32=control_crc,
        calibration_fingerprint=control_calibration_fingerprint,
        tool_fingerprint=control_tool_fingerprint,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=control_generation,
    )
    runtime = RuntimeSnapshot(
        generation=runtime_generation,
        boot_id=runtime_boot_id,
        session_id=runtime_session_id,
        run_id=0,
        program_revision=runtime_revision,
        image_crc32=runtime_crc,
        program_state=0,
        action_phase=0,
        active_pc=0xFFFF,
        instruction_count=0,
        source_ordinal=0,
        occurrence_ordinal=0,
        action_id=0,
        last_completed_pc=0xFFFF,
        last_action_result=0,
        completed_action_id=0,
        error=0,
        controller_reject_reason=0,
        controller_fault_word=0,
        command_owner=0,
        elapsed_run_ms=0,
        elapsed_action_ms=0,
        heartbeat_age_ms=0,
        pose_um=(0, 0, 0),
        calibration_fingerprint=runtime_calibration_fingerprint,
        tool_fingerprint=runtime_tool_fingerprint,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0xFFFF_FFFF,
        uptime_ms=uptime_ms,
    )
    return control, runtime


class _Transport:
    def __init__(self, *pairs: tuple[ControlResult, RuntimeSnapshot]) -> None:
        self.pairs = list(pairs)
        self.connect_calls = 0
        self.close_calls = 0
        self.read_calls = 0
        self.event_header_calls = 0
        self.event_record_calls = 0

    def connect(self) -> None:
        self.connect_calls += 1

    def close(self) -> None:
        self.close_calls += 1

    def read_extension_snapshot(self) -> tuple[ControlResult, RuntimeSnapshot]:
        pair = self.pairs[min(self.read_calls, len(self.pairs) - 1)]
        self.read_calls += 1
        return pair

    def read_event_journal_header(self):
        self.event_header_calls += 1
        raise AssertionError("prototype monitoring must not read the event journal")

    def read_event_journal_records(self, _sequences):
        self.event_record_calls += 1
        raise AssertionError("prototype monitoring must not read event records")


def test_zero_boot_zero_capability_connects_and_omits_event_correlations():
    pair = _status_pair(
        control_session_id=7,
        runtime_session_id=9,
        control_revision=2,
        runtime_revision=3,
        control_crc=0x1234,
        runtime_crc=0x5678,
        control_calibration_fingerprint=0x1111,
        runtime_calibration_fingerprint=0x2222,
        control_tool_fingerprint=0x3333,
        runtime_tool_fingerprint=0x4444,
    )
    transport = _Transport(pair)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 4.0)

    status = monitor.connect()

    assert monitor.connected
    assert status.prototype_read_only
    assert status.control.boot_id == status.runtime.boot_id == 0
    assert status.control.capabilities == 0
    assert not status.event_journal_supported
    assert status.event_journal_header is None
    assert status.event_journal_records == ()
    assert status.event_journal_gap is None
    assert transport.connect_calls == transport.read_calls == 1
    assert transport.event_header_calls == transport.event_record_calls == 0


@pytest.mark.parametrize(
    "control_boot_id,runtime_boot_id,capabilities",
    [(0, 0, 1), (0, 55, 0), (55, 0, 0)],
)
def test_only_exact_zero_boot_zero_capability_pair_is_prototype(
    control_boot_id: int, runtime_boot_id: int, capabilities: int
):
    transport = _Transport(
        _status_pair(
            control_boot_id=control_boot_id,
            runtime_boot_id=runtime_boot_id,
            capabilities=capabilities,
        )
    )
    monitor = ReadOnlyLiveMonitor(transport)

    with pytest.raises(LiveStatusError, match="boot identity mismatch"):
        monitor.connect()

    assert not monitor.connected
    assert transport.close_calls == 1


def test_prototype_accepts_generation_reset_but_keeps_repeated_frames_stale():
    now = [1.0]
    pair = _status_pair(runtime_generation=6, control_generation=6)
    transport = _Transport(
        pair,
        pair,
        _status_pair(runtime_generation=2, control_generation=2, uptime_ms=105),
        _status_pair(runtime_generation=2, control_generation=2, uptime_ms=105),
    )
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: now[0])

    first = monitor.connect()
    assert first.prototype_read_only
    assert first.snapshot_age_ms(1.0) == 0

    now[0] = 1.25
    repeated = monitor.poll()
    assert repeated.generation_changed_monotonic_s == 1.0
    assert repeated.snapshot_age_ms(1.25) == pytest.approx(250)

    now[0] = 1.5
    reset = monitor.poll()
    assert reset.runtime.generation == 2
    assert reset.runtime.uptime_ms == 105
    assert reset.generation_changed_monotonic_s == 1.5
    assert reset.control_generation_changed_monotonic_s == 1.5
    assert reset.snapshot_age_ms(1.5) == 0

    now[0] = 1.75
    repeated_reset_frame = monitor.poll()
    assert repeated_reset_frame.generation_changed_monotonic_s == 1.5
    assert repeated_reset_frame.control_generation_changed_monotonic_s == 1.5
    assert repeated_reset_frame.snapshot_age_ms(1.75) == pytest.approx(250)


def test_prototype_identity_exemptions_do_not_apply_to_commissioned_status():
    prototype = _status_pair(
        control_calibration_fingerprint=1,
        runtime_calibration_fingerprint=2,
        control_tool_fingerprint=3,
        runtime_tool_fingerprint=4,
    )
    prototype_transport = _Transport(prototype)
    prototype_status = ReadOnlyLiveMonitor(prototype_transport).connect()
    assert prototype_status.prototype_read_only

    commissioned = _status_pair(
        control_boot_id=55,
        runtime_boot_id=55,
        control_calibration_fingerprint=1,
        runtime_calibration_fingerprint=2,
    )
    commissioned_transport = _Transport(commissioned)
    commissioned_monitor = ReadOnlyLiveMonitor(commissioned_transport)
    with pytest.raises(LiveStatusError, match="calibration fingerprint mismatch"):
        commissioned_monitor.connect()
    assert not commissioned_monitor.connected

