from __future__ import annotations

import struct
from dataclasses import replace

import pytest

from scara_studio.psoc_direct import (
    CMD_DISABLE,
    CMD_ENABLE,
    CMD_MOVE_J,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
    MAX_JOG_STEP_COUNTS,
    MAX_UNREFERENCED_JOG_STEP_COUNTS,
    MOTION_DONE,
    MOTION_EXECUTING,
    MOTION_IDLE,
    MOTION_BASE_HR,
)


def fresh_snapshot(
    now: float,
    *,
    sequence: int = 40,
    state: int = MOTION_IDLE,
    online_mask: int = 0b111,
    statuses: tuple[int, int, int] = (1, 1, 1),
    counts: tuple[int, int, int] = (0, 0, 0),
) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[91:94] = [0, 0, 0]
    words[96] = sequence
    words[97] = state
    words[99] = online_mask
    words[106:109] = list(statuses)
    words[120] = 0
    for offset, value in zip((100, 102, 104), counts):
        _put_i32(words, offset, value)
    return DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), now)


def _put_i32(words: list[int], offset: int, value: int) -> None:
    value &= 0xFFFF_FFFF
    words[offset] = value >> 16
    words[offset + 1] = value & 0xFFFF


def _get_i32(words, offset: int) -> int:
    return struct.unpack(">i", struct.pack(">HH", *words[offset : offset + 2]))[0]


class RecordingClient:
    def __init__(self) -> None:
        self.connected = True
        self.connection_generation = 7
        self.register_writes: list[tuple[int, tuple[int, ...]]] = []

    def write_multiple_registers(self, offset: int, words) -> None:
        self.register_writes.append((offset, tuple(words)))


class IncrementalClient:
    def __init__(self) -> None:
        self.connected = True
        self.connection_generation = 7
        self._pending: tuple[int, bytes, int] | None = None
        self._response: bytes | None = None
        self.started: list[tuple[int, bytes, int, float | None]] = []
        self._tid = 0

    @property
    def pending(self) -> bool:
        return self._pending is not None

    @property
    def pending_deadline_s(self) -> None:
        return None

    def begin_exchange(
        self, pdu: bytes, expected_function: int, timeout_s: float | None = None
    ) -> int:
        self._tid += 1
        self._pending = (self._tid, bytes(pdu), expected_function)
        self.started.append((self._tid, bytes(pdu), expected_function, timeout_s))
        return self._tid

    def pump_exchange(self):
        if self._response is None:
            return None
        self._pending = None
        response, self._response = self._response, None
        return response

    def complete(self, response: bytes) -> None:
        self._response = bytes(response)


def armed_service(*, async_service: bool = False, now: float = 20.0, enabled_mask: int = 0):
    client = IncrementalClient() if async_service else RecordingClient()
    service_type = DirectPsocAsyncService if async_service else DirectPsocService
    service = service_type(client, clock=lambda: now)
    service.snapshot = fresh_snapshot(now)
    service._armed = True
    service._armed_since_s = now
    service._last_heartbeat_s = now
    service._enabled_mask = enabled_mask
    if async_service:
        service._async_arm_confirmed = True
        service._keepalive_mode = "fc04"
        service._next_poll_s = now + 10.0
    return service, client


def terminal_snapshot(now: float, sequence: int, command: int) -> DirectPsocSnapshot:
    snapshot = fresh_snapshot(now, sequence=sequence, state=MOTION_DONE)
    words = list(snapshot.words)
    words[113] = command
    return replace(snapshot, words=tuple(words))


@pytest.mark.parametrize("mask", [0, 8, -1, True, 1.0, "7"])
def test_sync_enable_disable_axis_mask_rejects_invalid_masks_without_writing(mask):
    service, client = armed_service()

    with pytest.raises(ValueError, match="axis mask"):
        service.submit("enable", axis_mask=mask)

    assert client.register_writes == []


def test_axis_mask_keyword_is_limited_to_enable_and_disable():
    service, client = armed_service()

    with pytest.raises(ValueError, match="only supported"):
        service.submit("jog_plus", axis_mask=0b111)

    assert client.register_writes == []


def test_sync_enable_disable_axis_mask_publishes_selected_axes():
    for command, expected_command in (("enable", CMD_ENABLE), ("disable", CMD_DISABLE)):
        service, client = armed_service()
        sequence = service.submit(command, axis_mask=0b101)

        assert sequence == 41
        assert len(client.register_writes) == 1
        offset, words = client.register_writes[0]
        assert offset == MOTION_BASE_HR
        assert words[1] == expected_command
        assert words[12] == 0b101


@pytest.mark.parametrize(
    "snapshot,reason",
    [
        (fresh_snapshot(20.0, online_mask=0b011), "not reported online"),
        (fresh_snapshot(20.0, statuses=(1, 2, 1)), "stopped"),
        (fresh_snapshot(20.0, state=MOTION_EXECUTING), "idle or done"),
    ],
)
def test_all_axis_release_requires_fresh_online_stopped_axes(snapshot, reason):
    service, client = armed_service()
    service.snapshot = snapshot

    with pytest.raises(DirectPsocSafetyError, match=reason):
        service.submit("disable", axis_mask=0b111)

    assert not service.teach_hold_required
    assert client.register_writes == []


def test_disable_rejects_stale_selected_axis_status():
    service, client = armed_service()
    words = list(service.snapshot.words)
    words[91] = 701
    service.snapshot = replace(service.snapshot, words=tuple(words))

    with pytest.raises(DirectPsocSafetyError, match="online/status data is stale"):
        service.submit("disable", axis_mask=0b001)

    assert not service.teach_hold_required
    assert client.register_writes == []


def test_all_axis_release_latches_on_submission_and_waits_for_correlated_done():
    now = 20.0
    service, client = armed_service(enabled_mask=0b111, now=now)
    sequence = service.submit("disable", axis_mask=0b111)

    assert service.teach_hold_required
    assert client.register_writes[0][1][1] == CMD_DISABLE
    assert client.register_writes[0][1][12] == 0b111

    ack_only = fresh_snapshot(now, sequence=sequence, state=MOTION_IDLE)
    words = list(ack_only.words)
    words[113] = CMD_DISABLE
    service._advance_command(replace(ack_only, words=tuple(words)), now)
    assert service.busy
    assert service.teach_hold_required
    assert len(client.register_writes) == 1

    service._advance_command(terminal_snapshot(now, sequence, CMD_DISABLE), now)
    assert service.command_status == "done"
    assert service.enabled_mask == 0
    assert service.teach_hold_required
    assert len(client.register_writes) == 1


def test_any_disable_latches_until_all_axis_enable_done():
    now = 20.0
    service, client = armed_service(enabled_mask=0b111, now=now)
    sequence = service.submit("disable", axis=0)
    assert service.teach_hold_required
    service._advance_command(terminal_snapshot(now, sequence, CMD_DISABLE), now)
    assert service.enabled_mask == 0b110
    assert service.teach_hold_required

    sequence = service.submit("enable", axis_mask=0b001)
    service._advance_command(terminal_snapshot(now, sequence, CMD_ENABLE), now)
    assert service.enabled_mask == 0b111
    assert service.teach_hold_required

    sequence = service.submit("enable", axis_mask=0b111)
    service._advance_command(terminal_snapshot(now, sequence, CMD_ENABLE), now)
    assert not service.teach_hold_required


def test_teach_hold_clears_only_after_correlated_all_axis_enable_done():
    now = 20.0
    service, client = armed_service(now=now)
    service.restore_teach_hold_required(True)

    sequence = service.submit("enable", axis_mask=0b011)
    service._advance_command(terminal_snapshot(now, sequence, CMD_ENABLE), now)
    assert service.enabled_mask == 0b011
    assert service.teach_hold_required

    sequence = service.submit("enable", axis_mask=0b111)
    ack_only = fresh_snapshot(now, sequence=sequence, state=MOTION_IDLE)
    service._advance_command(ack_only, now)
    assert service.teach_hold_required
    service._advance_command(terminal_snapshot(now, sequence, CMD_ENABLE), now)
    assert service.enabled_mask == 0b111
    assert not service.teach_hold_required
    assert [entry[1][1] for entry in client.register_writes] == [CMD_ENABLE, CMD_ENABLE]


def test_teach_hold_survives_timeout_and_session_change():
    now = 20.0
    service, client = armed_service(now=now)
    service.restore_teach_hold_required(True)
    service._clear_after_transport_failure("timeout")

    assert service.teach_hold_required
    client.connection_generation += 1
    service._sync_client_session()
    assert service.teach_hold_required


@pytest.mark.parametrize("operation", ["jog", "move", "home", "home_all"])
def test_teach_hold_blocks_jog_movej_and_home(operation):
    service, client = armed_service(enabled_mask=0b111)
    service.restore_teach_hold_required(True)

    with pytest.raises(DirectPsocSafetyError, match="Teach hold"):
        if operation == "jog":
            service.submit("jog_plus", axis=0, step_counts=1)
        elif operation == "move":
            service.move_counts(0b001, (1, 0, 0), 10, 1, 1000)
        elif operation == "home":
            service.submit("home_offset", axis=0)
        else:
            service.home_offset_all((0, 0, 0), 10, 1)

    assert client.register_writes == []


def test_referenced_jog_gets_int32_request_limit_but_keeps_calibration_bounds():
    now = 20.0
    service, client = armed_service(enabled_mask=0b001, now=now)
    service._referenced_axis_mask = 0b001
    service.snapshot = fresh_snapshot(now, counts=(-54_000, 187_000, 350_000))

    sequence = service.submit("jog_plus", axis=0, step_counts=1001)
    assert client.register_writes[-1][1][1] == CMD_MOVE_J
    assert sequence == 41

    service, client = armed_service(enabled_mask=0b001, now=now)
    service._referenced_axis_mask = 0b001
    service.snapshot = fresh_snapshot(now, counts=(-54_000, 187_000, 350_000))
    with pytest.raises(DirectPsocSafetyError, match="J1 jog blocked"):
        service.submit("jog_plus", axis=0, step_counts=100_000)
    assert client.register_writes == []


def test_unreferenced_jog_remains_capped_and_reference_cap_stays_signed32():
    service, client = armed_service(enabled_mask=0b001)
    with pytest.raises(ValueError, match=f"1..{MAX_UNREFERENCED_JOG_STEP_COUNTS}"):
        service.submit("jog_plus", axis=0, step_counts=MAX_UNREFERENCED_JOG_STEP_COUNTS + 1)
    assert client.register_writes == []

    service._referenced_axis_mask = 0b001
    with pytest.raises(ValueError, match=f"1..{MAX_JOG_STEP_COUNTS}"):
        service.submit("jog_plus", axis=0, step_counts=MAX_JOG_STEP_COUNTS + 1)
    assert client.register_writes == []


@pytest.mark.parametrize("async_service", [False, True])
def test_unreferenced_j3_positive_recovery_jog_accepts_50000(async_service):
    now = 20.0
    service, client = armed_service(
        async_service=async_service, enabled_mask=0b100, now=now
    )
    service.snapshot = fresh_snapshot(now, counts=(0, 0, 350_000))

    if async_service:
        flow = service._submit_async("jog_plus", axis=2, step_counts=50_000)
        request = next(flow)
        assert request.function == 16
        words = struct.unpack(">16H", request.pdu[6:])
        flow.close()
    else:
        assert service.submit("jog_plus", axis=2, step_counts=50_000) == 41
        words = client.register_writes[-1][1]

    assert words[1] == CMD_MOVE_J
    assert words[12] == 0b100
    assert _get_i32(words, 4) == 0
    assert _get_i32(words, 6) == 0
    assert _get_i32(words, 8) == 400_000


@pytest.mark.parametrize("async_service", [False, True])
@pytest.mark.parametrize(
    "axis,command",
    [
        (0, "jog_plus"),
        (0, "jog_minus"),
        (1, "jog_plus"),
        (1, "jog_minus"),
        (2, "jog_minus"),
    ],
)
def test_unreferenced_jog_rejects_steps_over_1000_except_j3_positive(
    async_service, axis, command
):
    service, client = armed_service(
        async_service=async_service, enabled_mask=1 << axis
    )

    with pytest.raises(ValueError, match=r"1\.\.1000"):
        if async_service:
            next(service._submit_async(command, axis=axis, step_counts=1001))
        else:
            service.submit(command, axis=axis, step_counts=1001)

    if not async_service:
        assert client.register_writes == []


@pytest.mark.parametrize("async_service", [False, True])
def test_referenced_j3_positive_jog_keeps_reference_limit_above_recovery_cap(
    async_service,
):
    now = 20.0
    service, client = armed_service(
        async_service=async_service, enabled_mask=0b100, now=now
    )
    service._referenced_axis_mask = 0b100
    service.snapshot = fresh_snapshot(now, counts=(0, 0, 350_000))

    if async_service:
        flow = service._submit_async("jog_plus", axis=2, step_counts=50_001)
        request = next(flow)
        assert request.function == 16
        words = struct.unpack(">16H", request.pdu[6:])
        flow.close()
    else:
        assert service.submit("jog_plus", axis=2, step_counts=50_001) == 41
        words = client.register_writes[-1][1]

    assert words[1] == CMD_MOVE_J
    assert words[12] == 0b100
    assert _get_i32(words, 8) == 400_001


def test_referenced_jog_still_rejects_int32_target_overflow_and_stale_ir120():
    now = 20.0
    service, client = armed_service(enabled_mask=0b010, now=now)
    service._referenced_axis_mask = 0b010
    service.snapshot = fresh_snapshot(now, counts=(0, (1 << 31) - 1, 350_000))
    with pytest.raises(ValueError, match="signed 32-bit"):
        service.submit("jog_plus", axis=1, step_counts=1)

    stale = list(fresh_snapshot(now, counts=(-54_000, 187_000, 350_000)).words)
    stale[120] = 701
    service.snapshot = replace(service.snapshot, words=tuple(stale))
    with pytest.raises(DirectPsocSafetyError, match="fresh encoder feedback"):
        service.submit("jog_plus", axis=1, step_counts=1001)
    assert client.register_writes == []


def test_async_jog_uses_the_same_reference_limit_and_calibration_guards():
    now = 20.0
    service, _client = armed_service(async_service=True, now=now, enabled_mask=0b001)
    with pytest.raises(ValueError, match=f"1..{MAX_UNREFERENCED_JOG_STEP_COUNTS}"):
        next(service._submit_async("jog_plus", axis=0, step_counts=1001))

    service._referenced_axis_mask = 0b001
    service.snapshot = fresh_snapshot(now, counts=(-54_000, 187_000, 350_000))
    flow = service._submit_async("jog_plus", axis=0, step_counts=1001)
    request = next(flow)
    assert request.function == 16
    jog_words = struct.unpack(">16H", request.pdu[6:])
    assert jog_words[1] == CMD_MOVE_J
    assert jog_words[12] == 0b001
    flow.close()

    service.snapshot = fresh_snapshot(now, counts=(-54_000, 187_000, 350_000))
    with pytest.raises(DirectPsocSafetyError, match="J1 jog blocked"):
        next(service._submit_async("jog_plus", axis=0, step_counts=100_000))


def test_async_axis_mask_queue_forwards_release_and_retains_latch_until_done():
    now = 20.0
    service, client = armed_service(async_service=True, now=now, enabled_mask=0b111)
    assert service.queue_action("submit", "disable", axis_mask=0b111, token="release")
    service.advance(now=now)

    _tid, request, function, _timeout = client.started[-1]
    assert function == 16
    assert request[0] == 16
    assert struct.unpack(">HH", request[1:5]) == (MOTION_BASE_HR, 16)
    words = struct.unpack(">16H", request[6:])
    assert words[1] == CMD_DISABLE
    assert words[12] == 0b111
    assert service.teach_hold_required

    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now, io_ready=True)
    assert service.active_motion_identity is not None
    assert service.active_motion_identity.sequence == words[0]
    assert service.teach_hold_required
    service._advance_command(terminal_snapshot(now, words[0], CMD_DISABLE), now)
    assert service.enabled_mask == 0
    assert service.teach_hold_required

    assert service.queue_action("submit", "enable", axis_mask=0b111, token="hold")
    service.advance(now=now)
    enable_request = client.started[-1][1]
    enable_words = struct.unpack(">16H", enable_request[6:])
    assert enable_words[1] == CMD_ENABLE
    assert enable_words[12] == 0b111
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now, io_ready=True)
    assert service.teach_hold_required
    service._advance_command(terminal_snapshot(now, enable_words[0], CMD_ENABLE), now)
    assert not service.teach_hold_required


def test_async_queue_rejects_axis_mask_for_non_enable_or_disable_actions():
    service, _client = armed_service(async_service=True)

    with pytest.raises(ValueError, match="only supported"):
        service.queue_action("submit", "jog_plus", axis_mask=0b111)


@pytest.mark.parametrize("mask", [0, 8, True, 1.0])
def test_async_queue_rejects_invalid_enable_disable_masks(mask):
    service, _client = armed_service(async_service=True)

    with pytest.raises(ValueError, match="axis mask"):
        service.queue_action("submit", "enable", axis_mask=mask)


def test_teach_hold_restore_is_monotonic_and_rejects_non_boolean_values():
    service, _client = armed_service()
    service.restore_teach_hold_required(False)
    assert not service.teach_hold_required
    service.restore_teach_hold_required(True)
    service.restore_teach_hold_required(False)
    assert service.teach_hold_required
    with pytest.raises(ValueError, match="bool"):
        service.restore_teach_hold_required(1)
