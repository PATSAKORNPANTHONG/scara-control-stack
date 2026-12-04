from __future__ import annotations

import zlib

import pytest
from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    FW_COMMAND_BY_OPERATION,
    INTERFACE_VERSION,
    OP_ACQUIRE,
    OP_JOG,
    OP_MOVE_J,
    OP_READ_HOME_CONFIG,
    OP_RESET_FAULT,
    OP_STOP,
    REQUEST_CRC_WORD_OFFSET,
    REQUEST_MAGIC,
    REQUEST_WORDS,
    RESULT_ACCEPTED,
    RESULT_REJECTED,
    RESULT_SUCCEEDED,
    OpcUaControlClient,
    OpcUaControlError,
    OpcUaControlFrame,
    OpcUaControlService,
    OpcUaControlUncertainError,
    decode_control_frame,
    decode_control_request,
    encode_request,
)
from scara_studio.psoc_direct import CMD_STOP, MOTION_DONE, MOTION_STOPPING

from Codesys_File.opcua_control_cross_layer_checks import (
    CONTROL_CONTROLLER,
    assert_home_offset_speed_contract,
    assert_plc_control_source_contract,
    ir58_nonwrap_rollback,
    ir96_accepted_sequence_reset,
    load_control_declarations,
    op11_home_offset_within_limits,
    op13_count_move_within_limits,
    operation_timeout_or_reject,
)


def test_home_offset_keeps_seek_speed_and_routes_frozen_offset_rpm():
    assert_home_offset_speed_contract()


@pytest.mark.parametrize("original,replacement", [
    ("HomeOffsetSpeedRequest_RPM[I] := UAAxisSpeed_RPM[I];", "HomeSpeedRequest_RPM[I] := UAAxisSpeed_RPM[I];"),
    ("MoveSpeedRequestRPM := HomeOffsetCommonSpeedRequest_RPM;", "MoveSpeedRequestRPM := Speed_RPM;"),
    ("MotionImage[13 + I] := UINT_TO_WORD(HomeOffsetSpeedRequest_RPM[I]);", "MotionImage[13 + I] := UINT#60;"),
    ("MoveAccelerationRequest := HomeOffsetAccelerationRequest;", "MoveAccelerationRequest := Acceleration;"),
])
def test_home_offset_contract_detects_wrong_speed_destination(original, replacement):
    source = CONTROL_CONTROLLER.read_text(encoding="utf-8")
    assert original in source
    with pytest.raises(ValueError):
        assert_home_offset_speed_contract(source.replace(original, replacement))


def test_plc_gvl_exposes_the_frozen_control_symbol_shapes():
    declarations = load_control_declarations()

    assert declarations == {
        "InterfaceSignature": ("STRING", None),
        "Request": ("WORD[]", 32),
        "CommitId": ("UDINT", None),
        "Heartbeat": ("WORD[]", 4),
        "StopId": ("UDINT", None),
        "Frame": ("WORD[]", 160),
    }


def test_plc_bridge_and_crc_source_match_python_v1_layout():
    assert_plc_control_source_contract()
    assert REQUEST_WORDS == 32
    assert FRAME_WORDS == 160
    assert REQUEST_CRC_WORD_OFFSET == 28


def test_plc_stop_preserves_reported_masks_until_a_correlated_terminal_result():
    # The static contract rejects optimistic disable/reference claims at STOP
    # acceptance and checks that fallback uncertainty only clears known-state.
    assert_plc_control_source_contract()


def test_request_encoding_matches_signed_counts_u32_order_and_standard_crc32():
    words = encode_request(
        session_id=0x11223344,
        request_id=0x55667788,
        operation=OP_MOVE_J,
        axis_mask=0b101,
        targets=(-1, 0x12345678, -(1 << 31)),
        rpm=(0x0122, 0x0344, 0x0566),
        acceleration=0x77,
        timeout_ms=0x00010203,
        channel=0x10,
        value=0x20,
        do_group_mask=0x30,
        home_config_axis=2,
    )

    assert len(words) == REQUEST_WORDS
    assert words[0:8] == (
        REQUEST_MAGIC,
        INTERFACE_VERSION,
        0x1122,
        0x3344,
        0x5566,
        0x7788,
        OP_MOVE_J,
        0b101,
    )
    assert words[8:14] == (0xFFFF, 0xFFFF, 0x1234, 0x5678, 0x8000, 0x0000)
    assert words[14:18] == (0x0122, 0x0344, 0x0566, 0x77)
    assert words[18:24] == (0x0001, 0x0203, 0x10, 0x20, 0x30, 2)
    assert words[24:28] == (0, 0, 0, 0)
    assert words[30:32] == (0, 0)

    serialized = b"".join(word.to_bytes(2, "big") for word in words[:28])
    crc = zlib.crc32(serialized) & 0xFFFF_FFFF
    assert words[28:30] == ((crc >> 16, crc & 0xFFFF))
    assert decode_control_request(words)

    corrupted = list(words)
    corrupted[9] ^= 1
    assert not decode_control_request(corrupted)


def _replace_request_word(words: tuple[int, ...], index: int, value: int) -> tuple[int, ...]:
    rewritten = list(words)
    rewritten[index] = value
    checksum = zlib.crc32(b"".join(word.to_bytes(2, "big") for word in rewritten[:28]))
    checksum &= 0xFFFF_FFFF
    rewritten[28:30] = [(checksum >> 16) & 0xFFFF, checksum & 0xFFFF]
    return tuple(rewritten)


@pytest.mark.parametrize("channel", (0x0100, 0xFFFF))
def test_plc_rejects_full_width_ao_channel_values_before_usint_cast(channel):
    request = encode_request(
        session_id=11,
        request_id=12,
        operation=15,
        channel=channel,
        value=5000,
    )

    # The wire codec preserves WORD-wide values. The PLC source contract must
    # reject these values before WORD_TO_USINT can alias them to AO0..AO3.
    assert request[20] == channel
    assert decode_control_request(request)
    assert_plc_control_source_contract()


@pytest.mark.parametrize("operation", (5, 6, 8, 9, 10, 11, 12, 13))
@pytest.mark.parametrize("raw_mask", (0x0009, 0xFFFF))
def test_plc_rejects_high_axis_mask_bits_without_truncating(operation, raw_mask):
    valid = encode_request(
        session_id=21,
        request_id=22,
        operation=operation,
        axis_mask=1,
    )
    forged = _replace_request_word(valid, 7, raw_mask)

    # Preserve a valid CRC so the bridge reaches semantic mask validation.
    assert forged[7] == raw_mask
    assert decode_control_request(forged) is False
    assert_plc_control_source_contract()


@pytest.mark.parametrize("operation", (OP_JOG, 10, 11, 13))
def test_home_and_jog_require_explicit_nonzero_raw_timeout(operation):
    request = encode_request(
        session_id=23,
        request_id=24,
        operation=operation,
        axis_mask=1,
        targets=(100, 0, 0),
        rpm=(30, 0, 0),
        acceleration=10,
        timeout_ms=0,
    )

    assert request[18:20] == (0, 0)
    assert decode_control_request(request)
    # The PLC must reject this raw zero even though its execution watchdog
    # separately installs a bounded timeout for accepted requests.
    assert_plc_control_source_contract()


class _GatewayReceiptAgeModel:
    """Model the bridge's IR58 uptime-counter receipt-age estimate."""

    unavailable = 0xFFFF
    stale_limit_ms = 700
    counter_period_ms = 100

    def __init__(self):
        self.counter_seen = False
        self.receipt_established = False
        self.last_counter = 0
        self.last_receipt_ms = 0

    def scan(self, counter: int, now_ms: int) -> int:
        if not self.counter_seen:
            self.counter_seen = True
            self.last_counter = counter
            self.last_receipt_ms = now_ms
            return self.unavailable
        if counter != self.last_counter:
            self.last_counter = counter
            self.last_receipt_ms = now_ms
            self.receipt_established = True
            return self.counter_period_ms
        if not self.receipt_established:
            return self.unavailable
        elapsed = now_ms - self.last_receipt_ms
        return min(self.counter_period_ms + elapsed, 0xFFFE)

    def is_fresh(self, age_ms: int) -> bool:
        return age_ms != self.unavailable and age_ms < self.stale_limit_ms


def test_gateway_receipt_age_stays_unavailable_until_ir58_advances():
    assert_plc_control_source_contract()
    age_model = _GatewayReceiptAgeModel()

    # A stable KeepLastValue counter across startup scans does not prove that
    # the PLC has received any new gateway data.
    assert age_model.scan(counter=0x1234, now_ms=0) == age_model.unavailable
    second_scan_age = age_model.scan(counter=0x1234, now_ms=250)
    assert second_scan_age == age_model.unavailable
    assert age_model.is_fresh(second_scan_age) is False

    # A counter advance establishes receipt conservatively one 100 ms period
    # old. The estimated age must still cross the normal 700 ms freshness gate.
    assert age_model.scan(counter=0x1235, now_ms=300) == 100
    age_before_limit = age_model.scan(counter=0x1235, now_ms=899)
    assert age_before_limit == 699
    assert age_model.is_fresh(age_before_limit) is True
    age_at_limit = age_model.scan(counter=0x1235, now_ms=900)
    assert age_at_limit == 700
    assert age_model.is_fresh(age_at_limit) is False
    age_past_limit = age_model.scan(counter=0x1235, now_ms=901)
    assert age_past_limit == 701
    assert age_model.is_fresh(age_past_limit) is False


class _DownstreamStaleEpisodeModel:
    """Model one stale-receipt transition without executing the PLC source."""

    def __init__(self, *, owner_active: bool, action_active: bool):
        self.owner_active = owner_active
        self.armed = owner_active
        self.action_active = action_active
        self.dispatch_pending = action_active
        self.downstream_stale_episode = False
        self.enabled_mask = 0x7
        self.enable_known_mask = 0x7
        self.referenced_mask = 0x7
        self.teach_hold_required = False
        self.reference_reset_pulse = False
        self.priority_stop_pulse = False
        self.result = RESULT_ACCEPTED if action_active else 0
        self.reason = 0

    def scan(
        self,
        *,
        age_ms: int,
        receipt_established: bool,
        counter_rollback: bool = False,
        accepted_sequence_reset: bool = False,
    ) -> None:
        self.reference_reset_pulse = False
        self.priority_stop_pulse = False
        stale = counter_rollback or accepted_sequence_reset or (
            receipt_established
            and (age_ms == 0xFFFF or age_ms > _GatewayReceiptAgeModel.stale_limit_ms)
        )
        if stale and not self.downstream_stale_episode:
            self.downstream_stale_episode = True
            self.armed = False
            self.enable_known_mask = 0
            self.referenced_mask = 0
            self.teach_hold_required = True
            self.reference_reset_pulse = True
            self.priority_stop_pulse = self.owner_active or self.action_active
            if self.action_active:
                self.action_active = False
                self.dispatch_pending = False
                self.result = 4
                self.reason = 3
        elif receipt_established and 0 <= age_ms <= _GatewayReceiptAgeModel.stale_limit_ms:
            self.downstream_stale_episode = False


def test_idle_stale_episode_disarms_once_and_resets_references_without_clearing_enabled_mask():
    model = _DownstreamStaleEpisodeModel(owner_active=True, action_active=False)

    model.scan(age_ms=701, receipt_established=True)
    assert not model.armed
    assert model.enable_known_mask == 0
    assert model.referenced_mask == 0
    assert model.enabled_mask == 0x7
    assert model.teach_hold_required
    assert model.reference_reset_pulse
    assert model.priority_stop_pulse

    model.scan(age_ms=800, receipt_established=True)
    assert not model.reference_reset_pulse
    assert not model.priority_stop_pulse

    model.scan(age_ms=100, receipt_established=True)
    assert not model.reference_reset_pulse
    assert not model.priority_stop_pulse
    model.scan(age_ms=701, receipt_established=True)
    assert model.reference_reset_pulse
    assert model.priority_stop_pulse
    assert_plc_control_source_contract()


def test_active_stale_episode_fails_ticket_once_and_never_replays_it_after_fresh_data():
    model = _DownstreamStaleEpisodeModel(owner_active=True, action_active=True)

    model.scan(age_ms=701, receipt_established=True)
    assert model.result == 4
    assert model.reason == 3
    assert not model.action_active
    assert not model.dispatch_pending
    assert not model.armed
    assert model.owner_active
    assert model.reference_reset_pulse
    assert model.priority_stop_pulse

    model.scan(age_ms=100, receipt_established=True)
    assert model.result == 4
    assert not model.action_active
    assert not model.dispatch_pending
    assert not model.reference_reset_pulse
    assert not model.priority_stop_pulse
    assert_plc_control_source_contract()


def test_unowned_startup_does_not_stop_but_established_idle_staleness_invalidates_reference():
    model = _DownstreamStaleEpisodeModel(owner_active=False, action_active=False)

    model.scan(age_ms=0xFFFF, receipt_established=False)
    assert not model.reference_reset_pulse
    assert not model.priority_stop_pulse
    assert model.referenced_mask == 0x7

    model.scan(age_ms=701, receipt_established=True)
    assert model.reference_reset_pulse
    assert not model.priority_stop_pulse
    assert model.referenced_mask == 0
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("previous", "current", "elapsed_ms", "is_rollback"),
    (
        (0xFFFE, 0, 200, False),
        (0xFFFE, 0x0001, 300, False),
        (0xFFF8, 0x0002, 300, True),
        (0xFFFE, 0x0004, 100, True),
        (0x1234, 0x0001, 100, True),
        (0x1234, 0x1235, 100, False),
    ),
)
def test_ir58_rollback_detection_requires_a_bounded_natural_modulo_wrap(
    previous, current, elapsed_ms, is_rollback
):
    assert ir58_nonwrap_rollback(previous, current, elapsed_ms) is is_rollback
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("previous", "current", "is_reset"),
    ((1, 0, True), (0xFFFF, 0, True), (0, 0, False), (1, 2, False)),
)
def test_ir96_nonzero_to_zero_transition_is_gateway_reset_evidence(
    previous, current, is_reset
):
    assert ir96_accepted_sequence_reset(previous, current) is is_reset
    assert_plc_control_source_contract()


def test_ir96_reset_uses_the_stale_episode_stop_and_active_ticket_failure_path():
    model = _DownstreamStaleEpisodeModel(owner_active=True, action_active=True)

    # Unlike IR58 rollback, this transition is directly observed in the full
    # raw ADU, so an equal IR58 value does not delay invalidation.
    model.scan(
        age_ms=100,
        receipt_established=True,
        accepted_sequence_reset=ir96_accepted_sequence_reset(52, 0),
    )

    assert not model.armed
    assert model.enable_known_mask == 0
    assert model.referenced_mask == 0
    assert model.teach_hold_required
    assert model.reference_reset_pulse
    assert model.priority_stop_pulse
    assert model.result == 4
    assert model.reason == 3
    assert not model.action_active
    assert not model.dispatch_pending
    assert model.owner_active
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("previous_counter", "current_counter"),
    ((100, 100), (100, 101), (100, 1000)),
    ids=("equal-counter", "counter-ahead", "counter-far-ahead"),
)
def test_ir96_reset_transition_is_independent_of_ir58_counter_relation(
    previous_counter, current_counter
):
    # IR96 comes from the current complete raw ADU, so its nonzero-to-zero
    # transition remains reset evidence when the uptime word aliases or looks
    # ahead of the old value after reboot.
    assert previous_counter <= current_counter
    assert ir96_accepted_sequence_reset(52, 0)
    assert_plc_control_source_contract()


class _ResetPulseMailboxModel:
    """Model cancellation of an uncertain mailbox before same-scan STOP."""

    def __init__(self):
        self.sequence = 41
        self.accepted_sequence = 40
        self.command_pending = True
        self.motion_commit = True
        self.command_ack_timed_out = False
        self.command_rejected = False
        self.reject_reason = 0
        self.motion_image = (41, 1)  # pending motion, not yet ACKed
        self.stop_request_pending = False
        self.action_state = "pending"
        self.post_reset_writes: list[tuple[int, int]] = []

    def scan(self, *, reset_pulse=False, priority_stop=False, late_ack=None):
        if reset_pulse:
            if self.command_pending:
                self.command_pending = False
                self.motion_commit = False
                self.command_ack_timed_out = True
                self.command_rejected = True
                self.reject_reason = 11
                self.motion_image = (0, 0)
            self.action_state = "failed_unknown"
        if priority_stop:
            self.stop_request_pending = True
        if late_ack is not None:
            self.accepted_sequence = late_ack
        if self.command_pending and self.accepted_sequence == self.sequence:
            self.command_pending = False
            self.motion_commit = False
            self.command_ack_timed_out = False
            self.motion_image = (0, 0)
        if self.stop_request_pending and not self.command_pending:
            self.sequence = (self.sequence + 1) & 0xFFFF or 1
            self.motion_image = (self.sequence, 4)
            self.command_pending = True
            self.motion_commit = True
            self.command_ack_timed_out = False
            self.command_rejected = False
            self.reject_reason = 0
            self.stop_request_pending = False
        elif self.command_pending:
            self.motion_commit = True
        if self.motion_commit:
            self.post_reset_writes.append(self.motion_image)


def test_reset_pulse_neutralizes_unacked_motion_before_new_sequence_priority_stop():
    assert_plc_control_source_contract()
    model = _ResetPulseMailboxModel()

    # The stale reset and priority STOP arrive in one PLC scan. The old image
    # is neutralized, then STOP is issued with a fresh nonzero sequence.
    model.scan(reset_pulse=True, priority_stop=True)
    stop_sequence = model.sequence
    assert stop_sequence == 42
    assert model.accepted_sequence == 40
    assert model.motion_image == (stop_sequence, 4)
    assert model.command_pending
    assert model.motion_commit
    assert model.action_state == "failed_unknown"
    assert model.command_rejected is False  # STOP now owns the output status.
    assert model.post_reset_writes == [(stop_sequence, 4)]

    # A late ACK for the interrupted motion cannot complete or replace STOP;
    # subsequent cyclic writes repeat only the new STOP image.
    model.scan(late_ack=41)
    assert model.accepted_sequence == 41
    assert model.sequence == stop_sequence
    assert model.command_pending
    assert model.motion_image == (stop_sequence, 4)
    assert model.action_state == "failed_unknown"
    assert model.post_reset_writes == [(stop_sequence, 4), (stop_sequence, 4)]


@pytest.mark.parametrize("acceleration", (0, 256, 0xFFFF))
def test_plc_jog_requires_acceleration_in_the_1_to_255_range(acceleration):
    request = encode_request(
        session_id=25,
        request_id=26,
        operation=OP_JOG,
        axis_mask=1,
        acceleration=acceleration,
        timeout_ms=1000,
    )

    assert request[17] == acceleration
    assert decode_control_request(request)
    assert_plc_control_source_contract()


@pytest.mark.parametrize("axis_mask", (0, 1, 3, 4))
def test_plc_fault_reset_requires_exact_all_axis_mask(axis_mask):
    request = encode_request(
        session_id=27,
        request_id=28,
        operation=OP_RESET_FAULT,
        axis_mask=axis_mask,
    )

    assert request[7] == axis_mask
    assert decode_control_request(request)
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("home_config_axis", "axis_mask"),
    ((0, 0), (0, 2), (1, 1), (1, 3), (2, 2)),
)
def test_plc_home_config_read_requires_exact_selected_axis_mask(home_config_axis, axis_mask):
    request = encode_request(
        session_id=29,
        request_id=30,
        operation=OP_READ_HOME_CONFIG,
        axis_mask=axis_mask,
        home_config_axis=home_config_axis,
    )

    assert request[7] == axis_mask
    assert decode_control_request(request)
    assert_plc_control_source_contract()


class _IoEchoCommitModel:
    """Small offline model of the bridge's acceptance-to-echo gate."""

    def __init__(self, session_id: int, request_id: int):
        self.session_id = session_id
        self.request_id = request_id
        self.acceptance_identity: tuple[int, int] | None = None
        self.acceptance_counter: int | None = None

    def observe_acceptance(
        self,
        *,
        controller_identity: tuple[int, int],
        accepted: bool,
        raw_counter: int,
    ) -> None:
        if (
            accepted
            and controller_identity == (self.session_id, self.request_id)
            and self.acceptance_identity is None
        ):
            self.acceptance_identity = controller_identity
            self.acceptance_counter = raw_counter

    def can_complete(
        self,
        *,
        controller_identity: tuple[int, int],
        raw_counter: int,
        raw_is_fresh: bool,
        mirror_matches: bool,
    ) -> bool:
        return (
            self.acceptance_identity == (self.session_id, self.request_id)
            and controller_identity == (self.session_id, self.request_id)
            and self.acceptance_counter is not None
            and raw_counter != self.acceptance_counter
            and raw_is_fresh
            and mirror_matches
        )


def test_io_echo_waits_for_exact_acceptance_then_new_fresh_raw_sample():
    assert_plc_control_source_contract()
    gate = _IoEchoCommitModel(session_id=31, request_id=7)
    active_identity = (31, 7)
    gate.observe_acceptance(
        controller_identity=active_identity,
        accepted=True,
        raw_counter=100,
    )

    # A pre-existing matching mirror and repeated scans of its same raw sample
    # cannot complete the just accepted output request.
    for _ in range(3):
        assert not gate.can_complete(
            controller_identity=active_identity,
            raw_counter=100,
            raw_is_fresh=True,
            mirror_matches=True,
        )

    # A fresh sample with a stale mirror still waits; another later sample
    # completes only when the exact accepted output is reflected.
    assert not gate.can_complete(
        controller_identity=active_identity,
        raw_counter=101,
        raw_is_fresh=True,
        mirror_matches=False,
    )
    assert gate.can_complete(
        controller_identity=active_identity,
        raw_counter=102,
        raw_is_fresh=True,
        mirror_matches=True,
    )
    assert not gate.can_complete(
        controller_identity=active_identity,
        raw_counter=103,
        raw_is_fresh=False,
        mirror_matches=True,
    )
    assert not gate.can_complete(
        controller_identity=(31, 8),
        raw_counter=103,
        raw_is_fresh=True,
        mirror_matches=True,
    )
    assert not gate.can_complete(
        controller_identity=(32, 7),
        raw_counter=103,
        raw_is_fresh=True,
        mirror_matches=True,
    )

    wrong_request = _IoEchoCommitModel(session_id=31, request_id=9)
    wrong_request.observe_acceptance(
        controller_identity=active_identity,
        accepted=True,
        raw_counter=100,
    )
    assert wrong_request.acceptance_identity is None


class _MotionTicketModel:
    """Model controller-ticket identity across an external safety STOP."""

    def __init__(self, identity, operation, firmware_command, preceding_sequence):
        self.identity = identity
        self.operation = operation
        self.firmware_command = firmware_command
        self.preceding_sequence = preceding_sequence
        self.state = "pending"
        self.armed = True

    def interrupt(self, *, stop_id_changed=False, active_command=0, sequence=0):
        external_command_stop = (
            active_command == CMD_STOP
            and sequence != 0
            and sequence != self.preceding_sequence
        )
        if self.state == "pending" and self.operation != OP_STOP and (
            stop_id_changed or external_command_stop
        ):
            self.state = "failed_unknown"
            self.armed = False
            return True
        return False

    def begin(self, identity, operation, firmware_command, preceding_sequence):
        return _MotionTicketModel(identity, operation, firmware_command, preceding_sequence)

    def observe_done(self, *, identity, firmware_command, sequence):
        if (
            self.state == "pending"
            and identity == self.identity
            and firmware_command == self.firmware_command
            and sequence != 0
            and sequence != self.preceding_sequence
        ):
            self.state = "done"
            return True
        return False


class _ActiveStopGuardModel:
    """Model exact-owner OP7 validation before active-ticket replacement."""

    def __init__(self, owner_session: int, pending_ticket):
        self.owner_session = owner_session
        self.pending_ticket = pending_ticket
        self.last_request_id = pending_ticket.identity[1]
        self.last_reason = 0
        self.stop_dispatches = 0
        self.stop_result = None

    def submit_stop(self, *, owner_session: int, request_id: int, axis_mask: int) -> bool:
        if owner_session != self.owner_session or request_id <= self.last_request_id:
            return False
        self.last_request_id = request_id
        if self.pending_ticket is not None and axis_mask != 0x0007:
            self.last_reason = 10
            return False
        if axis_mask != 0x0007:
            self.last_reason = 10
            self.stop_result = "rejected"
            return False
        self.pending_ticket = None
        self.stop_dispatches += 1
        return True


@pytest.mark.parametrize("interrupt_kind", ("stop_id", "external_cmd4"))
def test_external_stop_fails_motion_ticket_and_late_done_cannot_finish_new_stop(interrupt_kind):
    assert_plc_control_source_contract()
    old_ticket = _MotionTicketModel(
        identity=(41, 10),
        operation=OP_MOVE_J,
        firmware_command=1,
        preceding_sequence=70,
    )
    if interrupt_kind == "stop_id":
        interrupted = old_ticket.interrupt(stop_id_changed=True)
    else:
        interrupted = old_ticket.interrupt(active_command=CMD_STOP, sequence=71)

    assert interrupted
    assert old_ticket.state == "failed_unknown"
    assert old_ticket.armed is False

    # A newly accepted correlated OP7 ticket owns the only completion slot.
    new_stop = old_ticket.begin(
        identity=(41, 11),
        operation=OP_STOP,
        firmware_command=CMD_STOP,
        preceding_sequence=71,
    )
    assert not new_stop.observe_done(
        identity=(41, 10),
        firmware_command=1,
        sequence=70,
    )
    assert new_stop.state == "pending"
    assert new_stop.observe_done(
        identity=(41, 11),
        firmware_command=CMD_STOP,
        sequence=72,
    )
    assert new_stop.state == "done"


def test_malformed_busy_stop_keeps_old_owner_ticket_without_done_or_stop_dispatch():
    assert_plc_control_source_contract()
    old_ticket = _MotionTicketModel(
        identity=(41, 10),
        operation=OP_MOVE_J,
        firmware_command=1,
        preceding_sequence=70,
    )
    old_ticket.state = "accepted"
    guard = _ActiveStopGuardModel(owner_session=41, pending_ticket=old_ticket)

    # An unrelated session cannot consume the request ID or touch the ticket.
    assert not guard.submit_stop(owner_session=42, request_id=11, axis_mask=1)
    assert guard.last_request_id == 10
    assert guard.pending_ticket is old_ticket

    # The exact owner may send OP7, but a malformed mask is rejected before
    # replacing the old ticket, emitting a STOP pulse, or claiming completion.
    assert not guard.submit_stop(owner_session=41, request_id=11, axis_mask=1)
    assert guard.last_request_id == 11
    assert guard.last_reason == 10
    assert guard.pending_ticket is old_ticket
    assert old_ticket.identity == (41, 10)
    assert old_ticket.state == "accepted"
    assert guard.stop_dispatches == 0
    assert guard.stop_result is None


def test_plc_ua_count_and_jog_soft_limits_convert_before_dint_subtraction():
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("actual_count", "zero_count", "expected_delta"),
    (
        (2**31 - 1, -(2**31), 2**32 - 1),
        (-(2**31), 2**31 - 1, -(2**32 - 1)),
    ),
)
def test_current_position_deltas_preserve_signed_dint_extrema(
    actual_count, zero_count, expected_delta
):
    assert float(actual_count) - float(zero_count) == float(expected_delta)
    assert_plc_control_source_contract()


def _op11_home_offset_is_valid(**overrides: object) -> bool:
    values: dict[str, object] = {
        "axis_mask": 0x7,
        "requested_counts": (1000, 2000, 30),
        "actual_counts": (0, 0, 0),
        "zero_j1_count": 0,
        "zero_j2_count": 0,
        "counts_per_degree_j1": 100.0,
        "counts_per_degree_j2": 100.0,
        "j1_count_sign": 1,
        "j2_count_sign": 1,
        "compensation_ratio": 0.0,
        "j1_min_deg": -100.0,
        "j1_max_deg": 100.0,
        "j2_min_deg": -100.0,
        "j2_max_deg": 100.0,
        "z_min_count": 0,
        "z_max_count": 100,
    }
    values.update(overrides)
    return op11_home_offset_within_limits(**values)  # type: ignore[arg-type]


def test_op11_home_offset_accepts_targets_inside_retained_joint_and_z_limits():
    assert _op11_home_offset_is_valid()
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("axis_mask", "requested_counts"),
    (
        (0x1, (10100, 0, 0)),
        (0x2, (0, 10100, 0)),
        (0x4, (0, 0, 101)),
    ),
)
def test_op11_home_offset_rejects_targets_outside_retained_j1_j2_or_z_limits(
    axis_mask, requested_counts
):
    assert not _op11_home_offset_is_valid(
        axis_mask=axis_mask,
        requested_counts=requested_counts,
    )
    assert_plc_control_source_contract()


def test_op11_home_offset_checks_compensated_j2_using_fresh_unselected_actual_count():
    assert not _op11_home_offset_is_valid(
        axis_mask=0x1,
        requested_counts=(10000, 999999, 0),
        actual_counts=(0, 0, 0),
        compensation_ratio=1.5,
    )
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    "limit_model",
    (op11_home_offset_within_limits, op13_count_move_within_limits),
    ids=("op11-home-offset", "op13-count-move"),
)
def test_disabled_j2_compensation_keeps_joint2_at_the_uncompensated_inside_edge(limit_model):
    request = {
        "axis_mask": 0x3,
        "requested_counts": (10000, 0, 0),
        "actual_counts": (0, 0, 0),
        "zero_j1_count": 0,
        "zero_j2_count": 0,
        "counts_per_degree_j1": 100.0,
        "counts_per_degree_j2": 100.0,
        "j1_count_sign": 1,
        "j2_count_sign": 1,
        "compensation_ratio": 1.5,
        "j1_min_deg": -100.0,
        "j1_max_deg": 100.0,
        "j2_min_deg": -100.0,
        "j2_max_deg": 100.0,
        "z_min_count": 0,
        "z_max_count": 100,
    }
    assert limit_model(**request, j2_comp_enabled=False)
    assert not limit_model(**request, j2_comp_enabled=True)
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    "limit_model",
    (op11_home_offset_within_limits, op13_count_move_within_limits),
    ids=("op11-home-offset", "op13-count-move"),
)
def test_disabled_j2_compensation_still_rejects_the_joint2_outside_edge(limit_model):
    request = {
        "axis_mask": 0x3,
        "requested_counts": (10000, 10100, 0),
        "actual_counts": (0, 0, 0),
        "zero_j1_count": 0,
        "zero_j2_count": 0,
        "counts_per_degree_j1": 100.0,
        "counts_per_degree_j2": 100.0,
        "j1_count_sign": 1,
        "j2_count_sign": 1,
        "compensation_ratio": 1.5,
        "j1_min_deg": -100.0,
        "j1_max_deg": 100.0,
        "j2_min_deg": -100.0,
        "j2_max_deg": 100.0,
        "z_min_count": 0,
        "z_max_count": 100,
    }
    assert not limit_model(**request, j2_comp_enabled=False)
    assert limit_model(**request, j2_comp_enabled=True)
    assert_plc_control_source_contract()


class _ResetArmLifecycleModel:
    """Model fail-closed reset gating around an armed controller fault."""

    def __init__(self):
        self.armed = True
        self.action_active = False
        self.faulted = False
        self.enabled_mask = 0x7
        self.enable_known_mask = 0x7
        self.referenced_mask = 0x5
        self.teach_hold_required = False
        self.reset_pending = False

    def controller_fault(self) -> None:
        self.faulted = True
        self.action_active = False
        self.armed = False
        self.enable_known_mask = 0
        self.teach_hold_required = True

    def submit_reset(self) -> bool:
        if self.armed or self.reset_pending:
            return False
        self.reset_pending = True
        return True

    def start_actuator_action(self) -> bool:
        if not self.armed or self.faulted:
            return False
        self.action_active = True
        return True

    def complete_reset(self) -> None:
        assert self.reset_pending
        self.armed = False
        self.enabled_mask = 0
        self.enable_known_mask = 0
        self.referenced_mask = 0
        self.teach_hold_required = True
        self.faulted = False
        self.reset_pending = False

    def submit_arm(self) -> bool:
        if self.faulted:
            return False
        self.armed = True
        return True

    def submit_actuator(self) -> bool:
        return self.armed and not self.faulted


def test_armed_fault_reset_stays_disarmed_until_a_new_op3_arm():
    model = _ResetArmLifecycleModel()

    # OP8 is rejected while armed. A controller fault then closes the gate and
    # invalidates only enable knowledge while preserving confirmed masks.
    assert model.start_actuator_action()
    assert model.action_active
    assert not model.submit_reset()
    model.controller_fault()
    assert not model.action_active
    assert not model.armed
    assert model.enable_known_mask == 0
    assert model.enabled_mask == 0x7
    assert model.referenced_mask == 0x5
    assert model.teach_hold_required

    # Reset terminal success clears the old motion state but cannot re-arm.
    assert model.submit_reset()
    model.complete_reset()
    assert not model.submit_actuator()
    assert model.enabled_mask == 0
    assert model.enable_known_mask == 0
    assert model.referenced_mask == 0
    assert model.teach_hold_required

    # The same owner must explicitly issue OP3 before any actuator operation.
    assert model.submit_arm()
    assert model.submit_actuator()
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    ("extreme_count", "zero_count"),
    ((-(2**31), 2**31 - 1), (2**31 - 1, -(2**31))),
)
def test_op11_home_offset_rejects_signed_dint_extrema_without_integer_subtraction(
    extreme_count, zero_count,
):
    assert not _op11_home_offset_is_valid(
        axis_mask=0x1,
        requested_counts=(extreme_count, 0, 0),
        zero_j1_count=zero_count,
    )
    assert_plc_control_source_contract()


@pytest.mark.parametrize("operation", (5, 6, 8, 12))
@pytest.mark.parametrize(
    ("raw_timeout_ms", "expected_timeout_ms"),
    ((0, 600000), (1500, 1500), (0xFFFFFFFF, None)),
)
def test_nonmotion_operation_timeouts_are_bounded_before_dispatch(
    operation, raw_timeout_ms, expected_timeout_ms
):
    assert operation_timeout_or_reject(operation, raw_timeout_ms) == expected_timeout_ms
    request = encode_request(
        session_id=101,
        request_id=102,
        operation=operation,
        axis_mask=0x7 if operation == 8 else 0x1,
        timeout_ms=raw_timeout_ms,
    )
    assert request[18:20] == (raw_timeout_ms >> 16, raw_timeout_ms & 0xFFFF)
    assert_plc_control_source_contract()


@pytest.mark.parametrize("raw_timeout_ms", (0, 1500, 0xFFFFFFFF))
def test_op7_stop_always_uses_fixed_five_second_deadline(raw_timeout_ms):
    assert operation_timeout_or_reject(7, raw_timeout_ms) == 5000
    request = encode_request(
        session_id=103,
        request_id=104,
        operation=OP_STOP,
        axis_mask=0x7,
        timeout_ms=raw_timeout_ms,
    )
    assert request[18:20] == (raw_timeout_ms >> 16, raw_timeout_ms & 0xFFFF)
    assert_plc_control_source_contract()


def _control_frame(
    *,
    generation: int,
    owner_session: int,
    request_id: int,
    operation: int,
    result: int,
    reason: int = 0,
    axis_mask: int = 0,
    firmware_command: int = 0,
    final_sequence: int = 0,
    raw_words: tuple[int, ...] | None = None,
    observed_monotonic_s: float | None = None,
) -> OpcUaControlFrame:
    words = [0] * FRAME_WORDS
    words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    words[2:4] = [(generation >> 16) & 0xFFFF, generation & 0xFFFF]
    words[4:6] = [(owner_session >> 16) & 0xFFFF, owner_session & 0xFFFF]
    words[6:8] = [(request_id >> 16) & 0xFFFF, request_id & 0xFFFF]
    words[8] = result
    words[9] = reason
    words[10] = operation
    words[15] = 25
    raw = [0] * 125 if raw_words is None else list(raw_words)
    assert len(raw) == 125
    if final_sequence:
        raw[96] = final_sequence
    words[16:141] = raw
    words[151] = final_sequence
    words[153:156] = [axis_mask, firmware_command, final_sequence]
    words[158:160] = words[2:4]
    checked = decode_control_frame(words)
    observed = float(generation) if observed_monotonic_s is None else observed_monotonic_s
    return OpcUaControlFrame(checked, generation, observed, observed - 0.025)


def test_control_frame_keeps_all_125_raw_input_words_separate_from_legacy_112():
    raw_words = tuple((index * 71 + 19) & 0xFFFF for index in range(125))
    raw_words = raw_words[:-1] + (0xCAFE,)
    frame = _control_frame(
        generation=2,
        owner_session=0x11223344,
        request_id=7,
        operation=OP_MOVE_J,
        result=RESULT_ACCEPTED,
        raw_words=raw_words,
    )

    assert len(frame.words) == 160
    assert len(frame.raw_words) == 125
    assert frame.raw_words == raw_words
    assert frame.raw_words[124] == 0xCAFE
    assert frame.words[16 + 124] == 0xCAFE


class _FakeControlClient:
    connected = True
    uncertain = False
    connection_generation = 17

    def __init__(self):
        self.requests: list[tuple[tuple[int, ...], int]] = []
        self.frames: list[OpcUaControlFrame] = []
        self.read_count = 0
        self.stop_ids: list[int] = []

    def write_request(self, words, commit_id):
        self.requests.append((tuple(words), commit_id))

    def write_heartbeat(self, words):
        pass

    def write_stop_id(self, stop_id):
        self.stop_ids.append(stop_id)

    def pulse_best_effort_stop(self):
        self.stop_ids.append(0xA55A)
        return 0xA55A

    def read_frame(self):
        self.read_count += 1
        return self.frames.pop(0)


def _pending_motion_service():
    now = [10.0]
    client = _FakeControlClient()
    service = OpcUaControlService(
        client,
        clock=lambda: now[0],
        sleeper=lambda duration: now.__setitem__(0, now[0] + duration),
    )
    service._session_id = 0x10203040
    service._owns_session = True
    service._armed = True
    service._last_frame = _control_frame(
        generation=2,
        owner_session=service._session_id,
        request_id=0,
        operation=0,
        result=0,
    )
    service._last_heartbeat_s = now[0]
    pending = service._send_request(
        OP_MOVE_J,
        axis_mask=0x0001,
        targets=(1234, 0, 0),
        rpm=(60, 0, 0),
        acceleration=20,
        timeout_ms=5000,
        wait_terminal=True,
    )
    return now, client, service, pending


def _fresh_terminal_motion_words(command):
    raw = [0] * 125
    raw[80] = 7
    raw[97] = 3
    raw[99] = 7
    raw[106:109] = [1, 1, 1]
    raw[113] = command
    return tuple(raw)


def test_service_keeps_request_echo_accepted_until_controller_assigns_final_sequence():
    _now, _client, service, pending = _pending_motion_service()
    expected_command = FW_COMMAND_BY_OPERATION[pending.operation]
    accepted = _control_frame(
        generation=4,
        owner_session=pending.session_id,
        request_id=pending.request_id,
        operation=pending.operation,
        result=RESULT_ACCEPTED,
        axis_mask=pending.axis_mask,
        firmware_command=expected_command,
    )

    service._accept_frame(accepted)

    assert pending.acknowledged is True
    assert pending.firmware_sequence is None
    assert service.busy is True
    assert service.command_status == "accepted"
    assert service.active_motion_identity is None

    terminal = _control_frame(
        generation=6,
        owner_session=pending.session_id,
        request_id=pending.request_id,
        operation=pending.operation,
        result=RESULT_SUCCEEDED,
        axis_mask=pending.axis_mask,
        firmware_command=expected_command,
        final_sequence=44,
        raw_words=_fresh_terminal_motion_words(expected_command),
        observed_monotonic_s=_now[0],
    )
    service._accept_frame(terminal)

    assert pending.firmware_sequence == 44
    assert service.busy is False
    assert service.command_status == "done"
    assert service.active_motion_identity is not None
    assert service.active_motion_identity.sequence == 44


def test_service_surfaces_correlated_semantic_rejection_instead_of_uncertain_identity():
    now = [10.0]
    client = _FakeControlClient()
    service = OpcUaControlService(
        client,
        clock=lambda: now[0],
        sleeper=lambda duration: now.__setitem__(0, now[0] + duration),
    )
    service._session_id = 0x10203040
    service._owns_session = True
    service._armed = True
    service._last_frame = _control_frame(
        generation=2,
        owner_session=service._session_id,
        request_id=0,
        operation=0,
        result=0,
    )
    service._last_heartbeat_s = now[0]
    pending = service._send_request(
        OP_READ_HOME_CONFIG,
        axis_mask=0x0001,
        home_config_axis=0,
        timeout_ms=5000,
        wait_terminal=True,
    )
    client.frames = [
        _control_frame(
            generation=4,
            owner_session=pending.session_id,
            request_id=pending.request_id,
            operation=OP_READ_HOME_CONFIG,
            result=RESULT_REJECTED,
            reason=5,
            axis_mask=0x0001,
            firmware_command=FW_COMMAND_BY_OPERATION[OP_READ_HOME_CONFIG],
        )
    ]

    with pytest.raises(OpcUaControlError, match="PLC rejected command: controls are disarmed"):
        service._wait_for_terminal(pending, timeout_s=1.0)

    assert client.read_count == 1
    assert service.busy is False
    assert service.command_status == "rejected"
    assert client.connected is True
    assert client.uncertain is False


def test_service_ignores_wrong_request_terminal_and_waits_past_exact_ack():
    _now, client, service, pending = _pending_motion_service()
    request_words, commit_id = client.requests[0]
    expected_command = FW_COMMAND_BY_OPERATION[OP_MOVE_J]
    assert commit_id == pending.request_id == 1
    assert request_words[2:6] == (0x1020, 0x3040, 0, 1)
    assert decode_control_request(request_words)

    client.frames = [
        _control_frame(
            generation=4,
            owner_session=pending.session_id,
            request_id=pending.request_id + 1,
            operation=pending.operation,
            result=RESULT_SUCCEEDED,
            axis_mask=pending.axis_mask,
            firmware_command=expected_command,
            final_sequence=44,
        ),
        _control_frame(
            generation=6,
            owner_session=pending.session_id,
            request_id=pending.request_id,
            operation=pending.operation,
            result=RESULT_ACCEPTED,
            axis_mask=pending.axis_mask,
            firmware_command=expected_command,
            final_sequence=44,
        ),
        _control_frame(
            generation=8,
            owner_session=pending.session_id,
            request_id=pending.request_id,
            operation=pending.operation,
            result=RESULT_SUCCEEDED,
            axis_mask=pending.axis_mask,
            firmware_command=expected_command,
            final_sequence=44,
            raw_words=_fresh_terminal_motion_words(expected_command),
            observed_monotonic_s=_now[0],
        ),
    ]

    result = service._wait_for_terminal(pending, timeout_s=1.0)

    assert client.read_count == 3
    assert result.result == RESULT_SUCCEEDED
    assert service.busy is False
    assert service.command_status == "done"
    assert service.active_motion_identity is not None
    assert service.active_motion_identity.sequence == 44
    assert service.active_motion_identity.axis_mask == 1


def test_service_fails_closed_when_matching_ack_has_another_owner_session():
    _now, _client, service, pending = _pending_motion_service()
    wrong_owner = _control_frame(
        generation=4,
        owner_session=pending.session_id + 1,
        request_id=pending.request_id,
        operation=pending.operation,
        result=RESULT_SUCCEEDED,
        axis_mask=pending.axis_mask,
        firmware_command=pending.firmware_command,
        final_sequence=44,
    )

    with pytest.raises(OpcUaControlUncertainError, match="exact control-session owner"):
        service._accept_frame(wrong_owner)

    assert service.busy is True
    assert service.command_status == "uncertain"


def test_acquire_uses_a_new_session_nonce_and_requires_exact_terminal_identity():
    now = [20.0]
    client = _FakeControlClient()
    tokens = iter((0x7F001A01, 0x7F001A02))
    service = OpcUaControlService(
        client,
        clock=lambda: now[0],
        sleeper=lambda duration: now.__setitem__(0, now[0] + duration),
        session_id_factory=lambda: next(tokens),
    )
    old_nonce = service._new_session_id()
    service._session_id = old_nonce
    service._owns_session = True
    service._armed = True

    client.connection_generation += 1
    service._sync_client_generation()
    assert service._session_id is None
    assert service._owns_session is False
    assert service._armed is False

    nonce = service._new_session_id()
    assert nonce != old_nonce
    service._session_id = nonce
    service._last_frame = _control_frame(
        generation=2,
        owner_session=0,
        request_id=0,
        operation=0,
        result=0,
    )
    pending = service._send_request(OP_ACQUIRE, session_id=nonce)
    request_words, commit_id = client.requests[-1]
    assert request_words[2:6] == (nonce >> 16, nonce & 0xFFFF, 0, 1)
    assert commit_id == pending.request_id == 1

    service._accept_frame(
        _control_frame(
            generation=4,
            owner_session=0,
            request_id=pending.request_id - 1,
            operation=OP_ACQUIRE,
            result=RESULT_SUCCEEDED,
        )
    )
    assert service.busy is True
    assert service._owns_session is False

    terminal = _control_frame(
        generation=6,
        owner_session=nonce,
        request_id=pending.request_id,
        operation=OP_ACQUIRE,
        result=RESULT_SUCCEEDED,
    )
    service._accept_frame(terminal)

    assert service.busy is False
    assert service._owns_session is True
    assert service.command_status == "done"


def test_client_does_not_retry_after_commit_write_has_uncertain_outcome():
    client = OpcUaControlClient("opc.tcp://127.0.0.1:4840")
    client._connected = True
    client._ua = object()
    client._nodes = {}
    writes: list[str] = []

    def fail_commit(name, _value, _variant):
        writes.append(name)
        if name == "CommitId":
            raise TimeoutError("simulated lost CommitId response")

    client._write_value = fail_commit
    words = encode_request(session_id=9, request_id=3, operation=1)
    with pytest.raises(TimeoutError, match="lost CommitId response"):
        client.write_request(words, 3)
    assert writes == ["Request", "CommitId"]
    assert client.uncertain is True

    with pytest.raises(OpcUaControlUncertainError, match="uncertain outcome"):
        client.write_request(words, 3)
    assert writes == ["Request", "CommitId"]


def _stopped_raw(sequence: int, *, motion_state: int = MOTION_DONE) -> tuple[int, ...]:
    raw = [0] * 125
    raw[80] = 7  # current Direct map version, required for fresh motion feedback
    raw[91:94] = [0, 0, 0]  # source age for each axis status
    raw[96] = sequence
    raw[97] = motion_state
    raw[98] = 0  # no motion fault
    raw[99] = 0x0007  # all axes online
    raw[106:109] = [1, 1, 1]  # all axes report stopped
    raw[113] = CMD_STOP
    return tuple(raw)


def test_busy_stop_publishes_correlated_op7_and_supersedes_pending_motion():
    _now, client, service, old_pending = _pending_motion_service()
    first_sequence = 44
    stop_sequence = 45
    service._snapshot = service._snapshot_from_frame(
        _control_frame(
            generation=2,
            owner_session=old_pending.session_id,
            request_id=old_pending.request_id,
            operation=old_pending.operation,
            result=RESULT_ACCEPTED,
            axis_mask=old_pending.axis_mask,
            firmware_command=old_pending.firmware_command,
            final_sequence=first_sequence,
            raw_words=_stopped_raw(first_sequence),
            observed_monotonic_s=10.0,
        )
    )
    original_read_frame = client.read_frame

    def read_frame_after_stop_supersedes_old_ticket():
        assert service._pending is not old_pending
        return original_read_frame()

    client.read_frame = read_frame_after_stop_supersedes_old_ticket
    client.frames = [
        _control_frame(
            generation=4,
            owner_session=old_pending.session_id,
            request_id=2,
            operation=OP_STOP,
            result=RESULT_ACCEPTED,
            axis_mask=0x0007,
            firmware_command=CMD_STOP,
            final_sequence=stop_sequence,
            raw_words=_stopped_raw(stop_sequence, motion_state=MOTION_STOPPING),
            observed_monotonic_s=10.0,
        ),
        _control_frame(
            generation=6,
            owner_session=old_pending.session_id,
            request_id=2,
            operation=OP_STOP,
            result=RESULT_SUCCEEDED,
            axis_mask=0x0007,
            firmware_command=CMD_STOP,
            final_sequence=stop_sequence,
            raw_words=_stopped_raw(stop_sequence),
            observed_monotonic_s=10.0,
        ),
    ]

    result_sequence = service.submit("stop")

    request_words, commit_id = client.requests[-1]
    assert len(client.requests) == 2
    assert commit_id == 2
    assert request_words[2:8] == (0x1020, 0x3040, 0, 2, OP_STOP, 0x0007)
    assert decode_control_request(request_words)
    assert service._pending is None
    assert old_pending.acknowledged is False
    assert service.busy is False
    assert service.command_status == "done"
    assert result_sequence == stop_sequence
    assert first_sequence != stop_sequence
    assert client.stop_ids == []


def test_best_effort_stop_pulse_cannot_complete_or_clear_pending_action():
    _now, client, service, pending = _pending_motion_service()
    client.uncertain = True

    with pytest.raises(OpcUaControlUncertainError, match="outcome is unknown"):
        service.submit("stop")

    assert client.stop_ids == [0xA55A]
    assert len(client.requests) == 1
    assert client.requests[0][1] == pending.request_id
    assert client.requests[0][0][6] == OP_MOVE_J
    assert service._pending is pending
    assert pending.acknowledged is False
    assert service.busy is True
    assert service.command_status == "uncertain"
