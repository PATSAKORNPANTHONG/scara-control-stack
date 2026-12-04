import struct

import pytest

from scara_studio.payload_tag import (
    PAYLOAD_TAG_BASE_HR,
    PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG,
    PAYLOAD_TAG_WORD_COUNT,
    PAYLOAD_TAG_SCHEMA_VERSION,
    PayloadTagPhase,
    encode_payload_tag,
    mass_grams_to_milligrams,
    validate_payload_tag_words,
)
from scara_studio.psoc_direct import DirectPsocAsyncService
from scara_studio.psoc_direct import (
    DIRECT_ARMED_SAFETY_WORDS,
    DirectPsocSnapshot,
    MOTION_BASE_HR,
    MOTION_IDLE,
    PLC_WATCHDOG_TIMEOUT_MS,
)


def _tag_words(*, phase="finished", revision=7, mass_g=12.345, mass_known=True):
    return encode_payload_tag(
        phase,
        revision=revision,
        session_id=0x12345678,
        trial_id=0x90ABCDEF,
        mass_g=mass_g,
        mass_known=mass_known,
    )


def _fc03_response(words):
    payload = struct.pack(f">{len(words)}H", *words)
    return bytes((3, len(payload))) + payload


def _fc04_response(words=None):
    if words is None:
        values = [0] * DIRECT_ARMED_SAFETY_WORDS
        values[80] = 7
        values[97] = MOTION_IDLE
        words = tuple(values)
    payload = struct.pack(f">{len(words)}H", *words)
    return bytes((4, len(payload))) + payload


def _fc16_echo(offset, count):
    return struct.pack(">BHH", 16, offset, count)


class IncrementalClient:
    def __init__(self):
        self.connected = True
        self.connection_generation = 11
        self.timeout_s = 1.0
        self.pending_deadline_s = None
        self._pending = None
        self._response = None
        self._blocked = True
        self.started = []

    @property
    def pending(self):
        return self._pending is not None

    @property
    def pending_io_interest(self):
        return frozenset(("read",)) if self.pending else frozenset()

    @property
    def fileno(self):
        return -1

    def begin_exchange(self, pdu, expected_function, timeout_s=None):
        tid = len(self.started) + 1
        self._pending = (tid, bytes(pdu), expected_function)
        self.started.append((tid, bytes(pdu), expected_function, timeout_s))
        return tid

    def pump_exchange(self):
        if self._blocked:
            return None
        self._blocked = True
        self._pending = None
        response, self._response = self._response, None
        return response

    def complete(self, response):
        self._response = bytes(response)
        self._blocked = False

    def close(self):
        self.connected = False
        self._pending = None
        self._response = None
        self.connection_generation += 1


def _start_tag(service, client, words=None):
    words = words or _tag_words()
    assert service.queue_action("write_payload_tag", words, token="tag-1")
    service.advance(now=10.0)
    return client.started[-1]


def _complete_and_advance(service, client, response):
    client.complete(response)
    service.advance(now=10.0, io_ready=True)


def test_codec_uses_frozen_register_order_and_big_endian_u32_words():
    words = _tag_words()

    assert len(words) == PAYLOAD_TAG_WORD_COUNT == 12
    assert words == (
        PAYLOAD_TAG_SCHEMA_VERSION,
        7,
        0x1234,
        0x5678,
        0x90AB,
        0xCDEF,
        PayloadTagPhase.FINISHED,
        1,
        0,
        12345,
        0,
        0,
    )
    assert validate_payload_tag_words(words) == words


def test_clear_phase_zeroes_identity_flags_mass_and_reserved_words():
    words = encode_payload_tag(
        "clear",
        revision=1,
        session_id=0,
        trial_id=0,
        mass_g=0,
        mass_known=False,
    )

    assert words == (1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)


@pytest.mark.parametrize(
    ("phase", "expected"),
    (("picking", 1), ("lifting", 2), ("finished", 3), ("aborted", 4)),
)
def test_phase_names_match_the_frozen_phase_values(phase, expected):
    words = _tag_words(phase=phase, mass_g=None, mass_known=False)

    assert words[6] == expected


def test_capture_move_z_sets_only_flag_bit_one_on_picking_tag():
    base = _tag_words(phase="picking")
    with_capture = encode_payload_tag(
        "picking",
        revision=7,
        session_id=0x12345678,
        trial_id=0x90ABCDEF,
        mass_g=12.345,
        mass_known=True,
        capture_move_z=True,
    )
    unknown_mass = encode_payload_tag(
        "picking",
        revision=7,
        session_id=0x12345678,
        trial_id=0x90ABCDEF,
        mass_g=None,
        mass_known=False,
        capture_move_z=True,
    )

    assert with_capture[7] == base[7] | PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG == 0x0003
    assert tuple(word for i, word in enumerate(with_capture) if i != 7) == tuple(
        word for i, word in enumerate(base) if i != 7
    )
    assert unknown_mass[7] == PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG
    assert validate_payload_tag_words(with_capture) == with_capture
    assert validate_payload_tag_words(unknown_mass) == unknown_mass


@pytest.mark.parametrize("phase", ("clear", "lifting", "finished", "aborted"))
def test_encoder_rejects_capture_move_z_outside_picking(phase):
    with pytest.raises(ValueError, match="Picking"):
        encode_payload_tag(
            phase,
            revision=1,
            session_id=1,
            trial_id=1,
            mass_g=1.0,
            mass_known=True,
            capture_move_z=True,
        )


@pytest.mark.parametrize(
    "kwargs",
    (
        {"revision": 0},
        {"revision": 0x10000},
        {"session_id": 0},
        {"session_id": 0x1_0000_0000},
        {"trial_id": 0},
        {"trial_id": 0x1_0000_0000},
        {"mass_g": -0.001},
        {"mass_g": float("nan")},
        {"mass_g": 1_000_000.001},
        {"mass_g": 1.0001},
        {"mass_g": True},
        {"mass_known": 1},
        {"capture_move_z": 1},
        {"mass_g": None},
    ),
)
def test_codec_rejects_out_of_contract_fields(kwargs):
    values = {
        "revision": 7,
        "session_id": 1,
        "trial_id": 1,
        "mass_g": 1.0,
        "mass_known": True,
    }
    values.update(kwargs)

    with pytest.raises(ValueError):
        encode_payload_tag("finished", **values)


@pytest.mark.parametrize(
    "words",
    (
        (1,) * 11,
        (2,) + (0,) * 11,
        (1, 0) + (0,) * 10,
        (1, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0),
        (1, 1, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0),
        (1, 1, 1, 1, 0, 1, 2, 2, 0, 0, 0, 0),
        (1, 1, 1, 1, 0, 1, 1, 4, 0, 0, 0, 0),
        (1, 1, 1, 1, 0, 1, 1, 0, 0, 1, 0, 0),
        (1, 1, 1, 1, 0, 1, 1, 0, 0, 0, 0, 1),
    ),
)
def test_wire_validator_rejects_invalid_length_identity_flags_mass_or_reserved(words):
    with pytest.raises(ValueError):
        validate_payload_tag_words(words)


def test_mass_helper_preserves_milligram_precision_and_unknown_mass():
    assert mass_grams_to_milligrams(6.25) == 6250
    assert mass_grams_to_milligrams(None) is None

    with pytest.raises(ValueError, match="milligram"):
        mass_grams_to_milligrams(1.0001)


def test_async_tag_action_reads_capability_writes_once_and_confirms_readback():
    now = [10.0]
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service._next_poll_s = 100.0
    words = _tag_words()

    first = _start_tag(service, client, words)
    assert first[1] == struct.pack(">BHH", 3, PAYLOAD_TAG_BASE_HR, 2)
    assert first[2] == 3
    _complete_and_advance(service, client, _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, 6)))

    encoded = struct.pack(">BHHB", 16, PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT, 24)
    encoded += struct.pack(">12H", *words)
    assert client.started[-1][1] == encoded
    assert client.started[-1][2] == 16
    _complete_and_advance(
        service,
        client,
        _fc16_echo(PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT),
    )

    assert client.started[-1][1] == struct.pack(">BHH", 3, PAYLOAD_TAG_BASE_HR, 12)
    assert client.started[-1][2] == 3
    _complete_and_advance(service, client, _fc03_response(words))

    events = service.drain_events()
    assert (
        "action_finished",
        ("tag-1", True, "Payload tag commit confirmed by FC16 echo and HR128 readback", "write_payload_tag"),
    ) in events
    assert len(client.started) == 3
    assert service.active_motion_identity is None


def test_async_tag_action_rejects_old_firmware_before_fc16():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0

    assert service.queue_action("write_payload_tag", _tag_words(), token="tag-1")
    service.advance(now=10.0)
    _complete_and_advance(service, client, _fc03_response((0, 0)))

    assert [item[2] for item in client.started] == [3]
    assert not client.pending
    assert any(
        name == "action_finished"
        and payload[0] == "tag-1"
        and payload[1] is False
        and "schema" in payload[2].lower()
        for name, payload in service.drain_events()
    )


def test_async_tag_action_is_rejected_while_motion_is_busy():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0
    service._busy = True
    service._active_command = "move_counts"
    service._active_deadline_s = 20.0

    assert service.queue_action("write_payload_tag", _tag_words(), token="tag-1")
    service.advance(now=10.0)
    events = service.drain_events()

    assert client.started == []
    assert any(
        name == "action_finished"
        and payload[0] == "tag-1"
        and payload[1] is False
        and "blocked" in payload[2].lower()
        for name, payload in events
    ), events


def test_fc16_echo_mismatch_fails_without_readback_or_replay():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0

    _start_tag(service, client)
    _complete_and_advance(service, client, _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, 6)))
    assert client.started[-1][2] == 16
    _complete_and_advance(service, client, _fc16_echo(PAYLOAD_TAG_BASE_HR + 1, 12))

    assert len(client.started) == 2
    assert [item[2] for item in client.started] == [3, 16]
    assert any(name == "action_finished" and payload[0] == "tag-1" and payload[1] is False
               for name, payload in service.drain_events())


def test_readback_mismatch_is_not_reported_as_tag_commit_or_replayed():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0
    words = _tag_words()

    _start_tag(service, client, words)
    _complete_and_advance(service, client, _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, 6)))
    _complete_and_advance(
        service, client, _fc16_echo(PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT)
    )
    changed = list(words)
    changed[9] += 1
    _complete_and_advance(service, client, _fc03_response(tuple(changed)))

    assert len(client.started) == 3
    assert any(
        name == "action_finished"
        and payload[0] == "tag-1"
        and payload[1] is False
        and "readback" in payload[2].lower()
        for name, payload in service.drain_events()
    )
    assert service.active_motion_identity is None


def test_old_firmware_one_word_capability_reply_is_rejected_before_fc16():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0

    _start_tag(service, client)
    _complete_and_advance(service, client, _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION,)))

    assert [item[2] for item in client.started] == [3]
    assert any(
        name == "action_finished"
        and payload[0] == "tag-1"
        and payload[1] is False
        and "schema" in payload[2].lower()
        for name, payload in service.drain_events()
    )


@pytest.mark.parametrize(("retained_revision", "expected_revision"), ((42, 43), (0xFFFF, 1)))
def test_wire_revision_advances_from_firmware_retained_revision(retained_revision, expected_revision):
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0
    words = _tag_words(revision=1)

    _start_tag(service, client, words)
    assert client.started[0][1] == struct.pack(">BHH", 3, PAYLOAD_TAG_BASE_HR, 2)
    _complete_and_advance(
        service, client, _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, retained_revision))
    )

    expected_words = (words[0], expected_revision, *words[2:])
    encoded = struct.pack(">BHHB", 16, PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT, 24)
    encoded += struct.pack(">12H", *expected_words)
    assert client.started[-1][1] == encoded
    _complete_and_advance(
        service,
        client,
        _fc16_echo(PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT),
    )
    _complete_and_advance(service, client, _fc03_response(expected_words))

    assert any(
        name == "action_finished" and payload[0] == "tag-1" and payload[1] is True
        for name, payload in service.drain_events()
    )
    assert service.active_motion_identity is None


def test_consecutive_tag_actions_follow_firmware_revision_not_restarted_caller_revision():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0
    for index, (retained_revision, wire_revision) in enumerate(((42, 43), (43, 44)), start=1):
        words = _tag_words(revision=1)
        token = f"tag-{index}"
        assert service.queue_action("write_payload_tag", words, token=token)
        service.advance(now=10.0)
        _complete_and_advance(
            service,
            client,
            _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, retained_revision)),
        )
        effective_words = (words[0], wire_revision, *words[2:])
        request = client.started[-1][1]
        assert request[:6] == struct.pack(">BHHB", 16, PAYLOAD_TAG_BASE_HR, 12, 24)
        assert struct.unpack(">12H", request[6:]) == effective_words
        _complete_and_advance(
            service,
            client,
            _fc16_echo(PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT),
        )
        _complete_and_advance(service, client, _fc03_response(effective_words))
        assert any(
            name == "action_finished"
            and payload[0] == token
            and payload[1] is True
            for name, payload in service.drain_events()
        )


def _arm_fc04_service(service, now):
    service._sync_client_session()
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = now
    service._last_heartbeat_s = now
    service._last_armed_safety_read_ms = 10.0
    service._next_poll_s = now + 10.0


def _complete_at(service, client, clock, now, response):
    clock[0] = now
    client.complete(response)
    service.advance(now=now, io_ready=True)


def test_slow_tag_exchanges_interleave_real_fc04_without_false_revision_lease_renewal():
    clock = [10.0]
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: clock[0])
    _arm_fc04_service(service, clock[0])
    words = _tag_words(revision=1)
    assert service.queue_action("write_payload_tag", words, token="tag-1")
    service.advance(now=clock[0])

    _complete_at(
        service, client, clock, 10.120,
        _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, 42)),
    )
    assert client.started[-1][2] == 4
    assert service._last_heartbeat_s == 10.0
    _complete_at(service, client, clock, 10.135, _fc04_response())
    assert service._last_heartbeat_s == pytest.approx(10.120)
    effective_words = (words[0], 43, *words[2:])
    assert client.started[-1][2] == 16

    _complete_at(
        service,
        client,
        clock,
        10.255,
        _fc16_echo(PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT),
    )
    # A validated tag echo is not a watchdog renewal. The next request is a
    # real full-map FC04 poll, and the old lease reference is still in force.
    assert client.started[-1][2] == 4
    assert service._last_heartbeat_s == pytest.approx(10.120)
    _complete_at(service, client, clock, 10.270, _fc04_response())
    assert service._last_heartbeat_s == pytest.approx(10.255)
    assert client.started[-1][2] == 3
    assert client.started[-1][1] == struct.pack(">BHH", 3, PAYLOAD_TAG_BASE_HR, 12)

    _complete_at(service, client, clock, 10.390, _fc03_response(effective_words))

    assert [item[2] for item in client.started] == [3, 4, 16, 4, 3, 4]
    assert service._last_heartbeat_s == pytest.approx(10.255)
    assert any(
        name == "action_finished" and payload[0] == "tag-1" and payload[1] is True
        for name, payload in service.drain_events()
    )


def test_slow_tag_fc04_keepalive_timeout_fails_closed_before_tag_write():
    clock = [10.0]
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: clock[0])
    _arm_fc04_service(service, clock[0])
    assert service.queue_action("write_payload_tag", _tag_words(), token="tag-1")
    service.advance(now=clock[0])

    _complete_at(
        service,
        client,
        clock,
        10.200,
        _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, 6)),
    )
    assert client.started[-1][2] == 4
    assert client.started[-1][3] <= (
        PLC_WATCHDOG_TIMEOUT_MS / 1000.0 - 0.200
    )
    assert service._last_heartbeat_s == pytest.approx(10.0)
    # Let the normal FC04 poll miss its remaining lease. The service must fail
    # closed without treating the successful tag capability read as renewal.
    service.advance(now=10.500)

    assert not client.connected
    assert service._last_heartbeat_s is None
    assert [item[2] for item in client.started] == [3, 4]
    assert any(
        name == "action_finished" and payload[0] == "tag-1" and payload[1] is False
        for name, payload in service.drain_events()
    )


def test_stop_preemption_does_not_let_tag_fc16_echo_renew_the_watchdog():
    clock = [10.0]
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: clock[0])
    _arm_fc04_service(service, clock[0])
    snapshot_words = [0] * DIRECT_ARMED_SAFETY_WORDS
    snapshot_words[80] = 7
    snapshot_words[96] = 40
    snapshot_words[97] = MOTION_IDLE
    service.snapshot = DirectPsocSnapshot(tuple(snapshot_words), (0, 0, 0, 0), clock[0])
    service._sequence_seeded = True
    service._sequence = 40
    assert service.queue_action("write_payload_tag", _tag_words(), token="tag-1")
    service.advance(now=clock[0])

    _complete_at(
        service,
        client,
        clock,
        10.010,
        _fc03_response((PAYLOAD_TAG_SCHEMA_VERSION, 6)),
    )
    assert client.started[-1][2] == 16
    assert service.queue_action("stop", token="stop-1")
    _complete_at(
        service,
        client,
        clock,
        10.020,
        _fc16_echo(PAYLOAD_TAG_BASE_HR, PAYLOAD_TAG_WORD_COUNT),
    )

    assert service._last_heartbeat_s == pytest.approx(10.0)
    assert client.started[-1][2] == 16
    assert struct.unpack(">BHH", client.started[-1][1][:5]) == (
        16,
        MOTION_BASE_HR,
        16,
    )
    assert any(
        name == "action_finished"
        and payload[0] == "tag-1"
        and payload[1] is False
        and "stop" in payload[2].lower()
        for name, payload in service.drain_events()
    )


def test_stop_cancels_queued_tag_action_with_existing_priority():
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: 10.0)
    service._next_poll_s = 100.0

    assert service.queue_action("write_payload_tag", _tag_words(), token="tag-1")
    assert service.queue_action("stop", token="stop-1")

    assert tuple(action[0] for action in service._actions) == ("stop",)
    events = service.drain_events()
    assert any(
        name == "action_finished"
        and payload[0] == "tag-1"
        and payload[1] is False
        and "stop" in payload[2].lower()
        for name, payload in events
    )
    assert client.started == []


