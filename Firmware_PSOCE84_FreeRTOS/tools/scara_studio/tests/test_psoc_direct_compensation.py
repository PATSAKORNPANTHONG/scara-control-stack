from __future__ import annotations

import struct
from dataclasses import replace

import pytest

from scara_studio.direct_motion_calibration import (
    DEFAULT_DIRECT_CALIBRATION,
    DirectMotionCalibration,
)
from scara_studio.psoc_direct import (
    CMD_HOME_OFFSET,
    CMD_MOVE_J,
    CMD_STOP,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
    MOTION_BASE_HR,
    MOTION_DONE,
    MOTION_EXECUTING,
    MOTION_FAULT,
    MOTION_IDLE,
    _i32,
)


def _put_i32(words: list[int], offset: int, value: int) -> None:
    value &= 0xFFFF_FFFF
    words[offset] = value >> 16
    words[offset + 1] = value & 0xFFFF


def _snapshot(
    now: float,
    *,
    counts: tuple[int, int, int] | None = None,
    sequence: int = 40,
    state: int = MOTION_IDLE,
    command: int = 0,
    fault: int = 0,
) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[96] = sequence
    words[97] = state
    words[98] = fault
    words[99] = 0x0007
    words[113] = command
    for offset in (91, 92, 93):
        words[offset] = 20
    words[120] = 0
    if counts is None:
        counts = DEFAULT_DIRECT_CALIBRATION.home_offsets
    for axis, count in enumerate(counts):
        _put_i32(words, 100 + 2 * axis, count)
    return DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), now)


class _Client:
    def __init__(self) -> None:
        self.connected = True
        self.connection_generation = 1
        self.timeout_s = 1.0
        self.writes: list[tuple[int, tuple[int, ...]]] = []
        self.mailbox_sequence = 40

    def write_multiple_registers(self, offset: int, words: list[int]) -> None:
        self.writes.append((offset, tuple(words)))

    def read_holding_registers(self, offset: int, count: int) -> tuple[int, ...]:
        assert (offset, count) == (MOTION_BASE_HR, 1)
        return (self.mailbox_sequence,)


def _service(*, asynchronous: bool = False, counts: tuple[int, int, int] | None = None):
    now = 20.0
    client = _Client()
    cls = DirectPsocAsyncService if asynchronous else DirectPsocService
    service = cls(client, clock=lambda: now)
    service.snapshot = _snapshot(now, counts=counts)
    service._armed = True
    service._last_heartbeat_s = now
    service._enabled_mask = 0x0007
    service._enable_known_mask = 0x0007
    return service, client, now


def _complete_async_write(flow, now: float) -> tuple[int, tuple[int, ...]]:
    exchange = next(flow)
    assert exchange.pdu[0] == 16
    words = struct.unpack(">16H", exchange.pdu[6:])
    sequence = words[0]
    response = struct.pack(">BHH", 16, MOTION_BASE_HR, 16)
    with pytest.raises(StopIteration):
        flow.send((response, now, now))
    return sequence, words


def _set_home_config(service, now: float, axis: int = 0) -> None:
    service._home_config_masks = (1 << axis, 1 << axis, 1 << axis, 0)
    service._home_config_axis = axis
    service._home_config_sequence = 11
    service._home_config_received_s = now
    service._home_config_session = 1


def _advance(service, image: DirectPsocSnapshot, now: float) -> None:
    if isinstance(service, DirectPsocAsyncService):
        flow = service._advance_command_async(image, now)
        with pytest.raises(StopIteration):
            next(flow)
    else:
        service._advance_command(image, now)


def test_bundled_calibration_matches_saved_legacy_profile():
    calibration = DEFAULT_DIRECT_CALIBRATION
    assert calibration.home_offsets == (-54000, 187000, 650000)
    assert calibration.home_speeds == (60, 60, 180)
    assert (calibration.j1_count_sign, calibration.j2_count_sign) == (-1, -1)
    assert (calibration.j2_comp_enable, calibration.j2_comp_j1_ref_counts, calibration.j2_comp_counts) == (
        1, -123060, -21000
    )
    assert (calibration.motor_counts_rev, calibration.gear_j1, calibration.gear_j2) == (
        16384.0, 30.044, 30.044
    )
    assert (calibration.j1_min_deg, calibration.j1_max_deg) == (-30.0, 210.0)
    assert (calibration.j2_min_deg, calibration.j2_max_deg) == (-120.0, 120.0)
    assert (calibration.z_min_count, calibration.z_max_count) == (0, 700000)


def test_compensation_matches_legacy_sign_and_python_rounding():
    calibration = DEFAULT_DIRECT_CALIBRATION
    assert calibration.compensation_counts(100) == 17
    assert calibration.compensation_counts(-100) == -17

    half_ratio = replace(calibration, j2_comp_counts=1, j2_comp_j1_ref_counts=2)
    assert half_ratio.compensation_counts(1) == 0
    assert half_ratio.compensation_counts(3) == 2
    assert half_ratio.compensation_counts(-3) == -2

    disabled = replace(calibration, j2_comp_enable=0)
    assert disabled.compensation_counts(1000) == 0


def test_calibration_rejects_invalid_values_and_unrepresentable_displacements():
    with pytest.raises(ValueError, match="must not be zero"):
        replace(DEFAULT_DIRECT_CALIBRATION, j2_comp_j1_ref_counts=0)
    with pytest.raises(ValueError, match="signed 32-bit"):
        replace(DEFAULT_DIRECT_CALIBRATION, zero_j1=1 << 31)
    with pytest.raises(ValueError, match="difference of signed 32-bit"):
        DEFAULT_DIRECT_CALIBRATION.compensation_counts(1 << 32)
    with pytest.raises(ValueError, match="difference of signed 32-bit"):
        DEFAULT_DIRECT_CALIBRATION.compensation_counts(True)


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_referenced_j1_jog_compensates_j2_and_selects_both_axes(asynchronous):
    service, client, now = _service(asynchronous=asynchronous)
    service._referenced_axis_mask = 0x03

    if asynchronous:
        flow = service._submit_async("jog_plus", 0, 100, 10, 10)
        sequence, request_words = _complete_async_write(flow, now)
        assert service.active_motion_identity.sequence == sequence
    else:
        sequence = service.submit("jog_plus", 0, 100, 10, 10)
        request_words = client.writes[-1][1]

    assert request_words[0] == sequence
    assert request_words[1] == CMD_MOVE_J
    assert request_words[12] == 0x03
    assert _i32(request_words, 4) == -53900
    assert _i32(request_words, 6) == 187017
    assert _i32(request_words, 8) == 650000


def test_coupled_j2_must_be_fresh_online_and_enabled():
    service, client, _now = _service()
    service._referenced_axis_mask = 0x03
    service._enabled_mask = 0x01

    with pytest.raises(DirectPsocSafetyError, match="confirmed enable for every selected axis"):
        service.submit("jog_plus", 0, 100)
    assert client.writes == []


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_compensated_j2_target_checks_signed_32_bit_overflow(asynchronous):
    calibration = DEFAULT_DIRECT_CALIBRATION
    service, client, now = _service(
        asynchronous=asynchronous,
        counts=(calibration.zero_j1, (1 << 31) - 51, calibration.z_zero_count),
    )
    service._referenced_axis_mask = 0x03

    if asynchronous:
        flow = service._submit_async("jog_plus", 0, 1000, 10, 10)
        with pytest.raises(ValueError, match="signed 32-bit"):
            next(flow)
    else:
        with pytest.raises(ValueError, match="signed 32-bit"):
            service.submit("jog_plus", 0, 1000)
    assert client.writes == []


@pytest.mark.parametrize(
    ("axis", "counts", "command", "step", "expected"),
    (
        (0, (DEFAULT_DIRECT_CALIBRATION.zero_j1 + 41_000,
             DEFAULT_DIRECT_CALIBRATION.zero_j2, DEFAULT_DIRECT_CALIBRATION.z_zero_count),
         "jog_plus", 1000, "J1 jog blocked"),
        (1, (DEFAULT_DIRECT_CALIBRATION.zero_j1,
             DEFAULT_DIRECT_CALIBRATION.zero_j2 - 163_900,
             DEFAULT_DIRECT_CALIBRATION.z_zero_count),
         "jog_minus", 1000, "J2 jog blocked"),
        (2, (DEFAULT_DIRECT_CALIBRATION.zero_j1,
             DEFAULT_DIRECT_CALIBRATION.zero_j2, DEFAULT_DIRECT_CALIBRATION.z_max_count),
         "jog_plus", 1, "Z jog blocked"),
    ),
)
def test_referenced_jogs_enforce_legacy_soft_limits(axis, counts, command, step, expected):
    service, client, _now = _service(counts=counts)
    service._referenced_axis_mask = 1 << axis
    service._enabled_mask = 1 << axis

    with pytest.raises(DirectPsocSafetyError, match=expected):
        service.submit(command, axis, step)
    assert client.writes == []


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_raw_move_counts_targets_are_not_compensated(asynchronous):
    service, client, now = _service(asynchronous=asynchronous)
    service._referenced_axis_mask = 0x03
    targets = (-100, 200, 300)
    if asynchronous:
        flow = service._move_counts_async(0x01, targets, 10, 10, 1000)
        sequence, words = _complete_async_write(flow, now)
        assert service.active_motion_identity.sequence == sequence
        assert words[0] == sequence and words[12] == 0x01
        assert tuple(_i32(words, 4 + 2 * axis) for axis in range(3)) == targets
    else:
        sequence = service.move_counts(0x01, targets, 10, 10, 1000)
        words = client.writes[-1][1]
        assert words[0] == sequence and words[12] == 0x01
        assert tuple(_i32(words, 4 + 2 * axis) for axis in range(3)) == targets


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_only_matching_home_done_sets_reference_and_home_start_clears_axis(asynchronous):
    service, _client, now = _service(asynchronous=asynchronous)
    service._referenced_axis_mask = 0x07
    _set_home_config(service, now)

    if asynchronous:
        sequence, _words = _complete_async_write(
            service._submit_async("home_offset", 0, -54000, 60, 10), now
        )
    else:
        sequence = service.submit("home_offset", 0, -54000, 60, 10)
    assert service.referenced_axis_mask == 0x06

    _advance(
        service,
        _snapshot(now + 0.1, sequence=sequence, state=MOTION_EXECUTING, command=CMD_HOME_OFFSET),
        now + 0.1,
    )
    assert service.referenced_axis_mask == 0x06

    wrong_command = _snapshot(
        now + 0.2, sequence=sequence, state=MOTION_DONE, command=CMD_MOVE_J
    )
    _advance(service, wrong_command, now + 0.2)
    assert service.referenced_axis_mask == 0x06

    # A terminal DONE from another sequence cannot mark the axis referenced.
    service._busy = True
    service._active_command = "home_offset"
    service._active_sequence = sequence
    service._active_axis_mask = 0x01
    service._active_deadline_s = now + 60.0
    service._active_home_calibration_generation = service._calibration_generation
    _advance(
        service,
        _snapshot(now + 0.3, sequence=(sequence + 1) & 0xFFFF,
                  state=MOTION_DONE, command=CMD_HOME_OFFSET),
        now + 0.3,
    )
    assert service.referenced_axis_mask == 0x06

    identity = service.active_motion_identity
    assert identity is not None
    service._active_motion_identity = replace(identity, axis_mask=0x02)
    _advance(
        service,
        _snapshot(now + 0.35, sequence=sequence, state=MOTION_DONE, command=CMD_HOME_OFFSET),
        now + 0.35,
    )
    assert service.referenced_axis_mask == 0x06
    service._active_motion_identity = identity

    # Restore the published command identity and accept its matching DONE.
    service._busy = True
    service._active_command = "home_offset"
    service._active_sequence = sequence
    service._active_axis_mask = 0x01
    service._active_deadline_s = now + 60.0
    service._active_home_calibration_generation = service._calibration_generation
    _advance(
        service,
        _snapshot(now + 0.4, sequence=sequence, state=MOTION_DONE, command=CMD_HOME_OFFSET),
        now + 0.4,
    )
    assert service.referenced_axis_mask == 0x07


def test_fault_session_change_stop_timeout_and_calibration_change_clear_references():
    service, client, now = _service()
    service._referenced_axis_mask = 0x07
    service._fail_closed_motion_state("fault")
    assert service.referenced_axis_mask == 0

    service._referenced_axis_mask = 0x07
    client.connection_generation += 1
    service._sync_client_session()
    assert service.referenced_axis_mask == 0

    service._referenced_axis_mask = 0x07
    service.snapshot = _snapshot(now)
    service._armed = True
    service._last_heartbeat_s = now
    service.submit("stop")
    assert service.referenced_axis_mask == 0
    assert client.writes[-1][1][1] == CMD_STOP

    service._referenced_axis_mask = 0x07
    service._busy = True
    service._active_command = "home_offset"
    service._active_sequence = 42
    service._active_axis_mask = 1
    service._active_deadline_s = now
    service._sequence_seeded = True
    service._advance_command(_snapshot(now + 1), now + 1)
    assert service.referenced_axis_mask == 0

    service._referenced_axis_mask = 0x07
    service._busy = False
    service._armed = False
    service.calibration = replace(DEFAULT_DIRECT_CALIBRATION, zero_j1=-53999)
    assert service.referenced_axis_mask == 0


def test_calibration_cannot_change_while_armed_or_busy():
    service, _client, _now = _service()
    service._referenced_axis_mask = 0x03
    service._armed = True
    with pytest.raises(DirectPsocSafetyError, match="Disarm"):
        service.calibration = replace(DEFAULT_DIRECT_CALIBRATION, zero_j1=-53999)
    assert service.calibration is DEFAULT_DIRECT_CALIBRATION
    assert service.referenced_axis_mask == 0x03

    service._armed = False
    service._busy = True
    with pytest.raises(DirectPsocSafetyError, match="Disarm"):
        service.calibration = replace(DEFAULT_DIRECT_CALIBRATION, zero_j1=-53999)
    assert service.referenced_axis_mask == 0x03


@pytest.mark.parametrize("asynchronous", (False, True), ids=("sync", "async"))
def test_z_home_offset_target_must_stay_inside_legacy_soft_limits(asynchronous):
    service, client, now = _service(asynchronous=asynchronous)
    _set_home_config(service, now, axis=2)
    service._home_config_masks = (0x04, 0x04, 0x04, 0)
    service._home_config_axis = 2
    targets = 700001

    if asynchronous:
        flow = service._submit_async("home_offset", 2, targets, 60, 10)
        with pytest.raises(DirectPsocSafetyError, match="Z offset count"):
            next(flow)
    else:
        with pytest.raises(DirectPsocSafetyError, match="Z offset count"):
            service.submit("home_offset", 2, targets, 60, 10)
    assert client.writes == []
