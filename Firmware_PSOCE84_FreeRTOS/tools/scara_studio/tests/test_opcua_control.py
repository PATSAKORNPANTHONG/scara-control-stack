from __future__ import annotations

import logging
from collections import deque
from itertools import count
from types import SimpleNamespace

import pytest
from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_VERSION,
    OP_ACQUIRE,
    OP_ARM,
    OP_DO,
    OP_ENABLE,
    OP_HOME,
    OP_HOME_OFFSET,
    OP_JOG,
    OP_MOVE_J,
    OP_PAYLOAD_TAG,
    OP_READ_HOME_CONFIG,
    OP_STOP,
    RESULT_ACCEPTED,
    RESULT_FAILED,
    RESULT_IDLE,
    RESULT_SUCCEEDED,
    ControlFrameTracker,
    OpcUaControlClient,
    OpcUaControlFrame,
    OpcUaControlInterruptedError,
    OpcUaControlRejectedError,
    OpcUaControlSchemaError,
    OpcUaControlService,
    OpcUaControlUncertainError,
    _read_attribute,
    decode_control_frame,
    decode_control_request,
    encode_request,
)
from scara_studio.payload_tag import encode_payload_tag
from scara_studio.psoc_direct import (
    CMD_ENABLE,
    CMD_HOME_OFFSET,
    CMD_MOVE_J,
    CMD_READ_HOME_CONFIG,
    CMD_STOP,
    MOTION_DONE,
    MOTION_STOPPING,
    PAYLOAD_INFERENCE_CAPABILITY,
    DirectPsocSafetyError,
)

_TEST_SESSION_IDS = count(0x6F002000)


def test_payload_offset_is_read_with_frame_and_written_only_as_signed_int32():
    from asyncua import ua

    initial = -60_000
    frame = [0] * 32
    offset = SimpleNamespace(value=initial)
    offset.read_data_value = lambda: ua.DataValue(ua.Variant(offset.value, ua.VariantType.Int32))
    frame_node = object()
    reads = []

    def read_attributes(nodes):
        reads.append(nodes)
        return [ua.DataValue(ua.Variant(frame, ua.VariantType.UInt16)), offset.read_data_value()]

    def write_value(variant):
        assert variant.VariantType == ua.VariantType.Int32
        offset.value = variant.Value

    offset.write_value = write_value
    client = OpcUaControlClient("opc.tcp://127.0.0.1:4840")
    client._connected = True
    client._ua = ua
    client._client = SimpleNamespace(read_attributes=read_attributes)
    client._nodes = {"PayloadFrame": frame_node, "PayloadOffsetMg": offset}
    assert client.read_payload_observation() == (frame, initial)
    assert reads == [[frame_node, offset]]
    client.write_payload_offset(-32_125)
    assert client.read_payload_observation() == (frame, -32_125)
    with pytest.raises(ValueError):
        client.write_payload_offset(1 << 31)
    assert offset.value == -32_125
    offset.value = -2_147_483_648
    assert client.read_payload_observation() == (frame, -2_147_483_648)


def test_payload_tag_request_uses_existing_crc_mailbox():
    tag = encode_payload_tag(
        "clear", revision=2, session_id=0, trial_id=0, mass_g=None, mass_known=False
    )
    request = encode_request(
        session_id=7, request_id=8, operation=OP_PAYLOAD_TAG, payload_tag=tag
    )
    assert request[7:24] == (0, *tag, 0, 0, 0, 0)
    assert decode_control_request(request)
    assert not decode_control_request((*request[:9], 3, *request[10:]))
    with pytest.raises(ValueError, match="only operation argument"):
        encode_request(
            session_id=7, request_id=8, operation=OP_PAYLOAD_TAG,
            payload_tag=tag, axis_mask=4,
        )


def _next_test_session_id() -> int:
    return next(_TEST_SESSION_IDS)


def _u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _frame(
    *,
    generation: int,
    owner: int = 0,
    request: int = 0,
    operation: int = 0,
    result: int = RESULT_IDLE,
    reason: int = 0,
    axis_mask: int = 0,
    enabled_mask: int = 0,
    enable_known_mask: int = 0,
    referenced_mask: int = 0,
    firmware_command: int = 0,
    sequence: int = 0,
    raw_words: list[int] | None = None,
    armed: bool = False,
    home_config_masks: tuple[int, int, int, int] = (0, 0, 0, 0),
    home_config_axis: int | None = None,
    home_config_sequence: int = 0,
    observed_s: float = 10.0,
) -> OpcUaControlFrame:
    words = [0] * FRAME_WORDS
    words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    _u32(words, 2, generation)
    _u32(words, 4, owner)
    _u32(words, 6, request)
    words[8:11] = [result, reason, operation]
    words[11:13] = [enabled_mask, enable_known_mask]
    words[13] = referenced_mask
    words[14] = int(armed)
    words[15] = 25
    raw = [0] * 125 if raw_words is None else list(raw_words)
    assert len(raw) == 125
    words[16:141] = raw
    words[145:149] = home_config_masks
    words[149] = 0xFFFF if home_config_axis is None else home_config_axis
    words[150] = home_config_sequence
    words[151] = sequence
    words[153:156] = [axis_mask, firmware_command, sequence]
    _u32(words, 158, generation)
    decoded = decode_control_frame(words)
    return OpcUaControlFrame(decoded, generation, observed_s, observed_s - 0.025)


def _fresh_raw(*, sequence: int = 0, state: int = 0, command: int = 0) -> list[int]:
    raw = [0] * 125
    raw[80] = 7
    raw[91:94] = [0, 0, 0]
    raw[96] = sequence
    raw[97] = state
    raw[99] = 0x0007
    raw[106:109] = [1, 1, 1]
    raw[113] = command
    return raw


@pytest.fixture
def control_warning_caplog(caplog, monkeypatch):
    for name in ("scara_studio", "scara_studio.opcua_control"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "propagate", True)
        monkeypatch.setattr(logger, "disabled", False)
    return caplog


def test_frame_tracker_preserves_real_125_word_ir_and_generation_age():
    now = [100.0]
    tracker = ControlFrameTracker(clock=lambda: now[0])
    raw = [(index * 37 + 11) & 0xFFFF for index in range(125)]
    raw[124] = 0xCAFE
    sample = _frame(generation=2, raw_words=raw, observed_s=100.0)

    observed = tracker.observe(sample.words, observed_monotonic_s=100.0)
    now[0] = 100.5
    repeated = tracker.observe(sample.words, observed_monotonic_s=100.5)

    assert len(observed.raw_words) == 125
    assert observed.raw_words == tuple(raw)
    assert observed.raw_words[124] == 0xCAFE
    assert observed.raw_received_monotonic_s == pytest.approx(99.975)
    assert repeated.outer_changed_monotonic_s == 100.0
    assert repeated.raw_received_monotonic_s == pytest.approx(99.975)

    changed_without_generation = list(sample.words)
    changed_without_generation[16 + 124] ^= 1
    with pytest.raises(OpcUaControlSchemaError, match="without advancing"):
        tracker.observe(changed_without_generation, observed_monotonic_s=100.6)


class _Status:
    def __init__(self, value: int):
        self.value = value

    def is_good(self) -> bool:
        return self.value == 0


class _AttributeData:
    def __init__(self, status: _Status, value=None):
        self.StatusCode = status
        self.Value = type("Variant", (), {"Value": value})()


class _AttributeNode:
    def __init__(self, *, status: int = 0, error: Exception | None = None):
        self.status = status
        self.error = error

    def read_attribute(self, _attribute):
        if self.error is not None:
            raise self.error
        return _AttributeData(_Status(self.status), None)


def test_scalar_array_dimensions_allows_only_bad_attribute_id_invalid_status_or_error():
    status_code = 0x80350000
    assert _read_attribute(
        _AttributeNode(status=status_code), 16, "InterfaceSignature ArrayDimensions",
        optional_scalar_dimensions=True,
    ) is None

    sdk_error = RuntimeError("attribute is omitted by server")
    sdk_error.code = status_code
    assert _read_attribute(
        _AttributeNode(error=sdk_error), 16, "CommitId ArrayDimensions",
        optional_scalar_dimensions=True,
    ) is None

    with pytest.raises(OpcUaControlSchemaError):
        _read_attribute(
            _AttributeNode(status=0x803A0000), 16, "StopId ArrayDimensions",
            optional_scalar_dimensions=True,
        )

    other_error = RuntimeError("other status")
    other_error.code = 0x803A0000
    with pytest.raises(OpcUaControlSchemaError):
        _read_attribute(
            _AttributeNode(error=other_error), 16, "StopId ArrayDimensions",
            optional_scalar_dimensions=True,
        )


class _FakeClient:
    connected = True
    uncertain = False
    connection_generation = 23

    def __init__(self, *, initial_commit: int = 1):
        self.commit_id = initial_commit
        self.requests: list[tuple[tuple[int, ...], int]] = []
        self.heartbeats: list[tuple[int, ...]] = []
        self.stop_pulses: list[int] = []
        self.frames: deque[OpcUaControlFrame] = deque()
        self.last_frame: OpcUaControlFrame | None = None

    def read_commit_id(self) -> int:
        return self.commit_id

    def read_frame(self) -> OpcUaControlFrame:
        if self.frames:
            self.last_frame = self.frames.popleft()
        if self.last_frame is None:
            raise AssertionError("test did not enqueue an OPC UA frame")
        return self.last_frame

    def write_request(self, words, commit_id: int) -> None:
        self.requests.append((tuple(words), commit_id))
        self.commit_id = commit_id
        if words[6] == OP_ACQUIRE:
            session = (words[2] << 16) | words[3]
            request = (words[4] << 16) | words[5]
            generation = (self.last_frame.generation if self.last_frame else 0) + 2
            self.frames.append(_frame(
                generation=generation,
                owner=session,
                request=request,
                operation=OP_ACQUIRE,
                result=RESULT_SUCCEEDED,
                raw_words=_fresh_raw(),
            ))

    def write_heartbeat(self, words) -> None:
        self.heartbeats.append(tuple(words))

    def pulse_best_effort_stop(self) -> int:
        self.stop_pulses.append(1)
        return 1

    def close(self) -> None:
        self.connected = False


def test_codesys_payload_readback_requires_extension_and_matching_motion():
    client = _FakeClient()
    raw = _fresh_raw()
    raw[80] = 8
    raw[81] = PAYLOAD_INFERENCE_CAPABILITY
    client.frames.append(_frame(generation=2, raw_words=raw))
    service = OpcUaControlService(client, clock=lambda: 10.0)
    assert not service.poll().payload_inference_supported

    client.payload_inference_available = True
    payload = [0] * 32
    payload[:8] = [0x504C, 1, 3, 0, 3, 55, 9, 12]
    for offset, value in ((8, 1), (10, 21), (12, 22), (14, 130000), (24, 2)):
        _u32(payload, offset, value)
    client.read_value = lambda name, kind: payload
    assert service.poll().payload_inference is None

    service._payload_tag_identity = (9, 21, 22)
    service._payload_motion_sequence = 13
    assert service.poll().payload_inference is None
    service._payload_motion_sequence = 12
    assert service.poll().payload_inference.mass_g == 130.0

    _u32(payload, 8, 2)
    assert service.poll().payload_inference is None


def test_due_heartbeat_is_written_before_optional_payload_read():
    client = _FakeClient()
    client.payload_inference_available = True
    raw = _fresh_raw()
    raw[80] = 8
    raw[81] = PAYLOAD_INFERENCE_CAPABILITY
    frame = _frame(generation=4, owner=17, raw_words=raw)
    now = 10.0
    service = OpcUaControlService(client, clock=lambda: now)
    service._last_frame = frame
    service._session_id = 17
    service._owns_session = True
    service._last_heartbeat_s = now

    def read_frame():
        nonlocal now
        now += 0.11
        return frame

    def read_payload(name, kind):
        assert len(client.heartbeats) == 1
        return [0] * 32

    client.read_frame = read_frame
    client.read_value = read_payload
    service.poll()


def test_codesys_first_payload_accepts_high_generation_after_idle_baseline(monkeypatch):
    client = _FakeClient()
    client.payload_inference_available = True
    raw = _fresh_raw()
    raw[80] = 8
    raw[81] = PAYLOAD_INFERENCE_CAPABILITY
    client.frames.append(_frame(generation=2, raw_words=raw))
    payload = [0] * 32
    payload[:5] = [0x504C, 1, 0, 0, 3]
    _u32(payload, 8, 1)  # Known producer, with no result generation yet.
    client.read_value = lambda name, kind: payload
    service = OpcUaControlService(client, clock=lambda: 10.0)
    service.poll()
    monkeypatch.setattr(
        service, "_submit_io", lambda operation, **fields: _frame(
            generation=4, operation=operation, result=RESULT_SUCCEEDED, firmware_command=9,
        )
    )
    tag = encode_payload_tag(
        "picking", revision=3, session_id=21, trial_id=22,
        mass_g=None, mass_known=False, capture_move_z=True, payload_inference=True,
    )
    assert service.write_payload_tag(tag) == 9
    payload[:8] = [0x504C, 1, 3, 0, 3, 55, 9, 12]
    for offset, value in ((10, 21), (12, 22), (14, 130000), (24, 3222467048)):
        _u32(payload, offset, value)

    # An unknown generation baseline still requires the exact lift identity.
    service._payload_motion_sequence = 13
    assert service.poll().payload_inference is None
    service._payload_motion_sequence = 12
    result = service.poll().payload_inference
    assert result is not None and result.mass_g == 130.0


def test_codesys_payload_rejects_retained_result_for_reused_tag_and_motion(monkeypatch):
    client = _FakeClient()
    client.payload_inference_available = True
    raw = _fresh_raw()
    raw[80] = 8
    raw[81] = PAYLOAD_INFERENCE_CAPABILITY
    client.frames.append(_frame(generation=2, raw_words=raw))
    payload = [0] * 32
    payload[:8] = [0x504C, 1, 3, 0, 3, 55, 9, 12]
    for offset, value in ((8, 1), (10, 21), (12, 22), (14, 130000), (24, 8)):
        _u32(payload, offset, value)
    client.read_value = lambda name, kind: payload
    service = OpcUaControlService(client, clock=lambda: 10.0)
    service.poll()

    # A clear tag hides the old result on the PSoC. Keep its last known
    # generation when the baseline read now returns an idle result.
    retained = payload.copy()
    payload[2] = 0
    _u32(payload, 24, 0)
    tag = encode_payload_tag(
        "picking", revision=3, session_id=21, trial_id=22,
        mass_g=None, mass_known=False, capture_move_z=True, payload_inference=True,
    )
    monkeypatch.setattr(
        service, "_submit_io", lambda operation, **fields: _frame(
            generation=4, operation=operation, result=RESULT_SUCCEEDED, firmware_command=9,
        )
    )
    _u32(payload, 8, 0)
    with pytest.raises(DirectPsocSafetyError, match="baseline is unavailable"):
        service.write_payload_tag(tag)
    _u32(payload, 8, 1)
    assert service.write_payload_tag(tag) == 9
    service._payload_motion_sequence = 12
    payload[:] = retained
    assert service.poll().payload_inference is None

    _u32(payload, 24, 10)
    assert service.poll().payload_inference.mass_g == 130.0

    clear = encode_payload_tag(
        "clear", revision=10, session_id=0, trial_id=0, mass_g=None, mass_known=False
    )
    service.write_payload_tag(clear)
    assert service.poll().payload_inference is None


class _DelayedIoTimeoutClient(_FakeClient):
    def __init__(self, clock, session_id):
        super().__init__(initial_commit=0)
        self.clock = clock
        self.session_id = session_id
        self.request_identity = None
        self.request_started_s = None

    def write_request(self, words, commit_id):
        super().write_request(words, commit_id)
        if words[6] == OP_DO:
            self.request_started_s = self.clock()
            self.request_identity = (
                (words[4] << 16) | words[5],
                words[6],
            )

    def read_frame(self):
        if (
            self.request_identity is not None
            and self.clock() - self.request_started_s >= 5.1
        ):
            request_id, operation = self.request_identity
            self.last_frame = _frame(
                generation=4,
                owner=self.session_id,
                request=request_id,
                operation=operation,
                result=RESULT_FAILED,
                reason=7,
                raw_words=_fresh_raw(),
                armed=True,
                observed_s=self.clock(),
            )
        if self.last_frame is None:
            raise AssertionError("test did not seed the initial OPC UA frame")
        return self.last_frame


class _DelayedGrantClient(_FakeClient):
    def __init__(self, *, terminal_owner=None):
        super().__init__()
        self.terminal_owner = terminal_owner
        self.service = None
        self.receipt_observations = []

    def write_request(self, words, commit_id):
        super().write_request(words, commit_id)
        if words[6] == OP_ACQUIRE:
            terminal = self.frames.pop()
            session = (words[2] << 16) | words[3]
            request = (words[4] << 16) | words[5]
            self.frames.append(_frame(
                generation=terminal.generation, owner=0, request=request,
                operation=OP_ACQUIRE, result=RESULT_ACCEPTED, raw_words=_fresh_raw(),
            ))
            self.frames.append(_frame(
                generation=terminal.generation + 2,
                owner=session if self.terminal_owner is None else self.terminal_owner,
                request=request, operation=OP_ACQUIRE, result=RESULT_SUCCEEDED,
                raw_words=_fresh_raw(),
            ))

    def read_frame(self):
        frame = super().read_frame()
        if frame.result == RESULT_ACCEPTED:
            self.receipt_observations.append((self.service.owns_control_session, list(self.heartbeats)))
        return frame


def _delayed_grant_service(client):
    client.frames.extend((_frame(generation=2, raw_words=_fresh_raw()),
                          _frame(generation=4, raw_words=_fresh_raw())))
    service = OpcUaControlService(
        client, clock=lambda: 10.0, sleeper=lambda _delay: None,
        session_id_factory=_next_test_session_id,
    )
    client.service = service
    return service


def test_acquire_receipt_with_zero_owner_waits_for_exact_grant_before_heartbeat():
    client = _DelayedGrantClient()
    service = _delayed_grant_service(client)

    service._acquire_session()

    assert client.receipt_observations == [(False, [])]
    assert service.owns_control_session
    assert len(client.requests) == 1
    assert len(client.heartbeats) == 1


@pytest.mark.parametrize("terminal_owner", [0, 0x6F001202])
def test_acquire_receipt_cannot_authorize_zero_or_wrong_terminal_owner(terminal_owner):
    client = _DelayedGrantClient(terminal_owner=terminal_owner)
    service = _delayed_grant_service(client)

    with pytest.raises(OpcUaControlUncertainError):
        service._acquire_session()

    assert not service.owns_control_session
    assert client.heartbeats == []


def test_do_wait_observes_correlated_plc_timeout_after_default_deadline():
    now = [100.0]
    session = 0x12345678
    client = _DelayedIoTimeoutClient(lambda: now[0], session)
    initial = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(),
        armed=True,
        observed_s=now[0],
    )
    client.last_frame = initial
    service = OpcUaControlService(
        client,
        clock=lambda: now[0],
        sleeper=lambda delay: now.__setitem__(0, now[0] + delay),
    )
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._last_frame = initial
    service._snapshot = service._snapshot_from_frame(initial)
    service._last_heartbeat_s = now[0]

    with pytest.raises(OpcUaControlRejectedError) as raised:
        service._submit_io(OP_DO, channel=0, value=1)

    assert now[0] >= 105.1
    assert raised.value.session_id == session
    assert raised.value.operation == OP_DO
    assert raised.value.request_id == client.requests[0][1]
    assert raised.value.result == RESULT_FAILED
    assert raised.value.reason == 7
    assert len(client.requests) == 1
    assert service.command_status == "rejected"
    assert not service.busy


def test_owns_control_session_requires_connected_current_exact_owner():
    client = _FakeClient()
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x12345678
    service._session_id = session
    service._owns_session = True
    service._last_frame = _frame(generation=2, owner=session)

    assert service.owns_control_session

    service._last_frame = _frame(generation=4, owner=0)
    assert not service.owns_control_session

    service._last_frame = _frame(generation=6, owner=session)
    client.connected = False
    assert not service.owns_control_session

    client.connected = True
    client.connection_generation += 1
    assert not service.owns_control_session


def test_owned_control_session_id_is_public_only_for_the_exact_live_owner():
    client = _FakeClient()
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x12345678
    service._session_id = session
    service._owns_session = True
    service._last_frame = _frame(generation=2, owner=session)

    assert service.owned_control_session_id == session

    service._last_frame = _frame(generation=4, owner=0)
    assert service.owned_control_session_id is None

    service._last_frame = _frame(generation=6, owner=session)
    service._owns_session = False
    assert service.owned_control_session_id is None

    service._owns_session = True
    client.connected = False
    assert service.owned_control_session_id is None


@pytest.mark.parametrize("current_commit,expected_request", [(1, 2), (0xFFFF_FFFF, 1)])
def test_acquire_seeds_commit_edge_from_current_global_commit_id(current_commit, expected_request):
    client = _FakeClient(initial_commit=current_commit)
    client.frames.extend(
        (
            _frame(generation=2, raw_words=_fresh_raw()),
            _frame(generation=4, raw_words=_fresh_raw()),
        )
    )
    service = OpcUaControlService(
        client,
        clock=lambda: 10.0,
        sleeper=lambda _delay: None,
        session_id_factory=_next_test_session_id,
    )
    service._acquire_session()

    request_words, commit = client.requests[0]
    assert request_words[6] == OP_ACQUIRE
    assert request_words[4:6] == (expected_request >> 16, expected_request & 0xFFFF)
    assert commit == expected_request
    assert service._owns_session
    assert client.heartbeats == [(request_words[2], request_words[3], 0, 1)]


def test_arm_reuses_owned_disarmed_reset_session_without_second_acquire():
    client = _FakeClient(initial_commit=19)
    session = 0x55667788
    current = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(),
        armed=False,
    )
    arm_result = _frame(
        generation=4,
        owner=session,
        request=20,
        operation=OP_ARM,
        result=RESULT_SUCCEEDED,
        raw_words=_fresh_raw(),
        armed=True,
    )
    client.frames.extend((current, arm_result))
    nonce_calls = []
    service = OpcUaControlService(
        client,
        clock=lambda: 10.0,
        sleeper=lambda _delay: None,
        session_id_factory=lambda: nonce_calls.append(True) or 0x10203040,
    )
    service._session_id = session
    service._request_id = 19
    service._owns_session = True
    service._last_heartbeat_s = 10.0
    service._last_frame = current
    service._snapshot = service._snapshot_from_frame(current)

    service.arm()

    assert service.owns_control_session
    assert service.enabled
    assert nonce_calls == []
    assert len(client.requests) == 1
    request, commit = client.requests[0]
    assert request[6] == OP_ARM
    assert request[2:4] == (session >> 16, session & 0xFFFF)
    assert request[4:6] == (20 >> 16, 20 & 0xFFFF)
    assert commit == 20


def test_unarmed_home_config_acquires_without_arm_then_arm_reuses_session():
    client = _FakeClient(initial_commit=19)
    client.frames.extend((
        _frame(generation=2, raw_words=_fresh_raw()),
        _frame(generation=4, raw_words=_fresh_raw()),
    ))

    def write_request(words, commit_id):
        original_write(words, commit_id)
        request_id = (words[4] << 16) | words[5]
        operation = words[6]
        last_generation = client.last_frame.generation
        if operation == OP_READ_HOME_CONFIG:
            client.frames.append(_frame(
                generation=last_generation + 2,
                owner=0x55667788,
                request=request_id,
                operation=OP_READ_HOME_CONFIG,
                result=RESULT_SUCCEEDED,
                axis_mask=1,
                firmware_command=CMD_READ_HOME_CONFIG,
                sequence=41,
                raw_words=_fresh_raw(sequence=41, state=MOTION_DONE, command=CMD_READ_HOME_CONFIG),
                home_config_masks=(1, 1, 0, 0),
                home_config_axis=0,
                home_config_sequence=41,
            ))
        elif operation == OP_ARM:
            client.frames.append(_frame(
                generation=last_generation + 2,
                owner=0x55667788,
                request=request_id,
                operation=OP_ARM,
                result=RESULT_SUCCEEDED,
                raw_words=_fresh_raw(),
                armed=True,
            ))

    original_write = client.write_request
    client.write_request = write_request
    session = 0x55667788
    service = OpcUaControlService(
        client,
        clock=lambda: 10.0,
        sleeper=lambda _delay: None,
        session_id_factory=lambda: session,
    )

    sequence = service.submit("read_home_config", axis=0)

    assert sequence == 41
    assert not service.enabled
    assert [request[0][6] for request in client.requests] == [
        OP_ACQUIRE,
        OP_READ_HOME_CONFIG,
    ]
    assert service.owns_control_session
    assert service.home_config_for_axis(0) is not None

    service.arm()

    assert service.enabled
    assert [request[0][6] for request in client.requests] == [
        OP_ACQUIRE,
        OP_READ_HOME_CONFIG,
        OP_ARM,
    ]
    assert [request[0][2:4] for request in client.requests] == [
        (session >> 16, session & 0xFFFF),
    ] * 3
    assert [request[1] for request in client.requests] == [20, 21, 22]


def test_arm_rejects_lost_owner_without_reacquiring():
    client = _FakeClient(initial_commit=19)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    service._session_id = 0x55667788
    service._owns_session = False
    service._last_frame = _frame(generation=2, owner=0)

    with pytest.raises(DirectPsocSafetyError, match="owner was lost"):
        service.arm()

    assert client.requests == []


def test_arm_rejects_fresh_plc_armed_state_when_local_flag_is_false():
    client = _FakeClient(initial_commit=19)
    session = 0x55667788
    current = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(),
        armed=True,
    )
    client.frames.append(current)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    service._session_id = session
    service._request_id = 19
    service._owns_session = True
    service._armed = False
    service._last_frame = current
    service._snapshot = service._snapshot_from_frame(current)

    with pytest.raises(DirectPsocSafetyError, match="PLC already reports armed"):
        service.arm()

    assert not service.enabled
    assert client.requests == []


def test_busy_stop_publishes_authoritative_op7_and_old_ticket_cannot_complete_it():
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x10203040
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 0b011
    service._enable_known_mask = 0b111
    service._referenced_axis_mask = 0b111
    service._last_frame = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(sequence=55, state=MOTION_STOPPING, command=CMD_MOVE_J),
        armed=True,
    )
    service._accept_frame(service._last_frame)

    old = service._send_request(
        OP_MOVE_J, axis_mask=1, targets=(100, 0, 0), rpm=(10, 0, 0),
        acceleration=10, timeout_ms=5000, wait_terminal=True,
    )
    stop = service._send_request(
        OP_STOP, axis_mask=7, rpm=(0, 0, 0), acceleration=0,
        timeout_ms=2000, wait_terminal=True,
    )
    assert client.requests[1][0][6] == OP_STOP
    assert service._pending is stop
    assert service._busy
    assert service.enabled_mask == 0b011
    assert service.enable_known_mask == 0b111
    assert service.referenced_axis_mask == 0b111

    service._accept_frame(_frame(
        generation=4, owner=session, request=old.request_id,
        operation=OP_MOVE_J, result=RESULT_SUCCEEDED, axis_mask=1,
        firmware_command=CMD_MOVE_J, sequence=55,
        raw_words=_fresh_raw(sequence=55, state=MOTION_DONE, command=CMD_MOVE_J),
        armed=True,
    ))
    assert service._pending is stop
    assert service.busy

    service._accept_frame(_frame(
        generation=6, owner=session, request=stop.request_id,
        operation=OP_STOP, result=RESULT_ACCEPTED, axis_mask=7,
        enabled_mask=0, enable_known_mask=0b111, referenced_mask=0,
        firmware_command=CMD_STOP, sequence=56,
        raw_words=_fresh_raw(sequence=56, state=MOTION_STOPPING, command=CMD_STOP),
        armed=True,
    ))
    assert service.enabled_mask == 0b011
    assert service.enable_known_mask == 0b111
    assert service.referenced_axis_mask == 0b111

    service._accept_frame(_frame(
        generation=8, owner=session, request=stop.request_id,
        operation=OP_STOP, result=RESULT_SUCCEEDED, axis_mask=7,
        enabled_mask=0, enable_known_mask=0b111, referenced_mask=0,
        firmware_command=CMD_STOP, sequence=56,
        raw_words=_fresh_raw(sequence=56, state=MOTION_DONE, command=CMD_STOP),
        armed=True,
    ))

    assert service._pending is None
    assert service.busy is False
    assert service.command_status == "done"
    assert service.enabled_mask == 0
    assert service.enable_known_mask == 0b111
    assert service.referenced_axis_mask == 0
    assert service.active_motion_identity is not None
    assert service.active_motion_identity.sequence == 56
    assert service.active_motion_identity.command_code == CMD_STOP
    assert client.stop_pulses == []


def test_move_counts_plans_nominal_rpm_from_fresh_counts_and_keeps_selected_stationary_axis():
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x20304050
    raw = _fresh_raw()
    _u32(raw, 100, 1000)
    _u32(raw, 102, 1000)
    frame = _frame(generation=2, owner=session, raw_words=raw, armed=True)
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 0b111
    service._enable_known_mask = 0b111
    service._last_frame = frame
    service._snapshot = service._snapshot_from_frame(frame)
    submitted = {}

    def capture_submission(operation, axis_mask, **kwargs):
        submitted.update(operation=operation, axis_mask=axis_mask, **kwargs)
        return 17

    service._submit_motion = capture_submission

    result = service.move_counts(
        axis_mask=0b111,
        targets3=(4000, 2000, 0),
        rpm=120,
        accel=10,
        timeout_ms=5000,
    )

    assert result == 17
    assert submitted["operation"] == OP_MOVE_J
    assert submitted["axis_mask"] == 0b111
    assert submitted["targets"] == (4000, 2000, 0)
    assert submitted["rpm"] == (120, 40, 120)


@pytest.mark.parametrize("reported_owner", (0, 0xCAFEBABE))
def test_owner_loss_blocks_correlated_stop_and_preserves_pending_action(reported_owner):
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x31415926
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._last_frame = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(sequence=55, state=MOTION_STOPPING, command=CMD_MOVE_J),
        armed=True,
    )
    service._accept_frame(service._last_frame)
    pending = service._send_request(
        OP_MOVE_J,
        axis_mask=1,
        targets=(100, 0, 0),
        rpm=(10, 0, 0),
        acceleration=10,
        timeout_ms=5000,
        wait_terminal=True,
    )

    with pytest.raises(OpcUaControlUncertainError, match="exact control-session owner"):
        service._accept_frame(_frame(generation=4, owner=reported_owner, raw_words=_fresh_raw()))

    assert not service.owns_control_session
    assert service._pending is pending
    assert service.busy
    with pytest.raises(OpcUaControlUncertainError, match="outcome is unknown"):
        service.submit("stop")

    assert len(client.requests) == 1
    assert client.stop_pulses == [1]
    assert service._pending is pending
    assert service.busy
    assert service.command_status == "uncertain"
    assert len(client.requests) == 1


def test_j1_jog_ticket_uses_actual_plc_expanded_axis_mask():
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x33445566
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 0b011
    service._enable_known_mask = 0b011
    service._last_frame = _frame(
        generation=2, owner=session,
        raw_words=_fresh_raw(sequence=10, state=0, command=0), armed=True,
    )
    service._accept_frame(service._last_frame)
    pending = service._send_request(
        OP_JOG, axis_mask=1, targets=(75, 0, 0), rpm=(10, 0, 0),
        acceleration=10, timeout_ms=1000,
    )

    service._accept_frame(_frame(
        generation=4, owner=session, request=pending.request_id,
        operation=OP_JOG, result=RESULT_ACCEPTED, axis_mask=3,
        firmware_command=CMD_MOVE_J, sequence=11,
        raw_words=_fresh_raw(sequence=11, state=MOTION_STOPPING, command=CMD_MOVE_J),
        armed=True,
    ))
    identity = service.active_motion_identity

    assert pending.acknowledged_axis_mask == 3
    assert identity is not None
    assert identity.axis_mask == 3


def test_j1_jog_coupling_expansion_rechecks_j2_freshness_at_acknowledgement():
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x55667788
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 0b011
    service._enable_known_mask = 0b011
    service._last_frame = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(sequence=10, state=0, command=0),
        armed=True,
    )
    pending = service._send_request(
        OP_JOG,
        axis_mask=1,
        targets=(75, 0, 0),
        rpm=(10, 0, 0),
        acceleration=10,
        timeout_ms=1000,
    )
    stale_j2 = _fresh_raw(sequence=11, state=MOTION_STOPPING, command=CMD_MOVE_J)
    stale_j2[92] = 1500

    with pytest.raises(OpcUaControlUncertainError, match="(?i)effective J1 jog axes"):
        service._accept_frame(_frame(
            generation=4,
            owner=session,
            request=pending.request_id,
            operation=OP_JOG,
            result=RESULT_ACCEPTED,
            axis_mask=3,
            firmware_command=CMD_MOVE_J,
            sequence=11,
            raw_words=stale_j2,
            armed=True,
        ))


def test_j1_jog_preflight_requires_both_coupled_axes_confirmed_enabled():
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x778899AA
    frame = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(),
        armed=True,
    )
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 0b001
    service._enable_known_mask = 0b001
    service._last_frame = frame
    service._snapshot = service._snapshot_from_frame(frame)
    service._submit_motion = lambda *args, **kwargs: 123

    with pytest.raises(DirectPsocSafetyError, match="every selected axis"):
        service.submit("jog_plus", axis=0, step_counts=25)


def test_interrupt_check_yields_wait_and_preserves_pending_until_correlated_stop():
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x11223344
    frame = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(sequence=55, state=MOTION_STOPPING, command=CMD_MOVE_J),
        armed=True,
    )
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._last_frame = frame
    service._snapshot = service._snapshot_from_frame(frame)
    old = service._send_request(
        OP_MOVE_J,
        axis_mask=1,
        targets=(100, 0, 0),
        rpm=(10, 0, 0),
        acceleration=10,
        timeout_ms=5000,
        wait_terminal=True,
    )
    service.set_interrupt_check(lambda: True)

    with pytest.raises(OpcUaControlInterruptedError):
        service._wait_for_terminal(old, timeout_s=5.0)

    assert service._pending is old
    assert service.busy
    assert len(client.requests) == 1
    assert client.stop_pulses == []

    service.set_interrupt_check(None)
    stop = service._send_request(
        OP_STOP,
        axis_mask=7,
        rpm=(0, 0, 0),
        acceleration=0,
        timeout_ms=2000,
        wait_terminal=True,
    )

    assert service._pending is stop
    assert service.busy
    assert old.acknowledged is False
    assert len(client.requests) == 2
    assert client.requests[-1][0][6] == OP_STOP


@pytest.mark.parametrize(
    "operation,initial_mask,plc_mask,firmware_command,terminal_enable_mask",
    (
        (OP_HOME, 0b001, 0, 6, 0),
        (OP_HOME_OFFSET, 0b100, 0b001, CMD_HOME_OFFSET, 0),
        (OP_HOME_OFFSET, 0b100, 0b001, CMD_HOME_OFFSET, 0b110),
    ),
)
def test_correlated_home_completion_uses_plc_referenced_mask(
    operation, initial_mask, plc_mask, firmware_command, terminal_enable_mask
):
    client = _FakeClient(initial_commit=0)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    session = 0x66778899
    initial = _frame(
        generation=2,
        owner=session,
        raw_words=_fresh_raw(sequence=20, state=0, command=0),
        armed=True,
    )
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._referenced_axis_mask = initial_mask
    service._enabled_mask = 0b111
    service._enable_known_mask = 0b111
    service._last_frame = initial
    service._snapshot = service._snapshot_from_frame(initial)
    pending = service._send_request(
        operation,
        axis_mask=1,
        rpm=(10, 10, 10),
        acceleration=10,
        timeout_ms=1000,
        home_config_axis=0,
    )
    terminal = _frame(
        generation=4,
        owner=session,
        request=pending.request_id,
        operation=operation,
        result=RESULT_SUCCEEDED,
        axis_mask=1,
        referenced_mask=plc_mask,
        enabled_mask=terminal_enable_mask,
        enable_known_mask=terminal_enable_mask,
        firmware_command=firmware_command,
        sequence=21,
        raw_words=_fresh_raw(sequence=21, state=MOTION_DONE, command=firmware_command),
        armed=True,
    )

    service._accept_frame(terminal)

    assert service.command_status == "done"
    assert service.referenced_axis_mask == plc_mask
    if operation == OP_HOME_OFFSET:
        assert service.enabled_mask == terminal_enable_mask
        assert service.enable_known_mask == terminal_enable_mask
        requests_before = len(client.requests)
        with pytest.raises(DirectPsocSafetyError, match="enable"):
            service.move_counts(1, (1, 2, 3), 10, 10, 1000)
        assert len(client.requests) == requests_before
        hold = service._send_request(OP_ENABLE, axis_mask=1, timeout_ms=8000)
        service._accept_frame(_frame(
            generation=6, owner=session, request=hold.request_id,
            operation=OP_ENABLE, result=RESULT_ACCEPTED, axis_mask=1,
            firmware_command=CMD_ENABLE, sequence=22,
            raw_words=_fresh_raw(sequence=22, state=2, command=CMD_ENABLE), armed=True,
        ))
        assert service.enabled_mask == service.enable_known_mask == terminal_enable_mask
        service._accept_frame(_frame(
            generation=8, owner=session, request=hold.request_id,
            operation=OP_ENABLE, result=RESULT_SUCCEEDED, axis_mask=1,
            enabled_mask=terminal_enable_mask | 1, enable_known_mask=terminal_enable_mask | 1,
            firmware_command=CMD_ENABLE, sequence=22,
            raw_words=_fresh_raw(sequence=22, state=MOTION_DONE, command=CMD_ENABLE), armed=True,
        ))
        assert service.enabled_mask == service.enable_known_mask == terminal_enable_mask | 1


def test_correlated_terminal_rejection_preserves_plc_arm_state_and_logs_ticket(
    control_warning_caplog,
):
    caplog = control_warning_caplog
    client = _FakeClient(initial_commit=9)
    session = 0x12345678
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    initial = _frame(
        generation=2, owner=session, enabled_mask=0b111, enable_known_mask=0b111,
        raw_words=_fresh_raw(sequence=10), armed=True,
    )
    service._session_id = session
    service._owns_session = True
    service._armed = True
    service._enabled_mask = 0b111
    service._enable_known_mask = 0b111
    service._last_frame = initial
    service._snapshot = service._snapshot_from_frame(initial)
    pending = service._send_request(OP_ENABLE, axis_mask=0b111, timeout_ms=8000)

    with caplog.at_level(logging.INFO, logger="scara_studio.opcua_control"):
        service._accept_frame(_frame(
            generation=4, owner=session, request=pending.request_id,
            operation=OP_ENABLE, result=RESULT_ACCEPTED, axis_mask=0b111,
            enabled_mask=0b111, enable_known_mask=0b111,
            firmware_command=CMD_ENABLE, sequence=11,
            raw_words=_fresh_raw(sequence=11, command=CMD_ENABLE), armed=True,
        ))
        with pytest.raises(OpcUaControlRejectedError, match="deadline expired") as rejected:
            service._accept_frame(_frame(
                generation=6, owner=session, request=pending.request_id,
                operation=OP_ENABLE, result=RESULT_FAILED, reason=7, axis_mask=0b111,
                enabled_mask=0, enable_known_mask=0,
                firmware_command=CMD_ENABLE, sequence=11,
                raw_words=_fresh_raw(sequence=11, command=CMD_ENABLE), armed=False,
            ))

    error = rejected.value
    assert (error.session_id, error.request_id, error.operation) == (session, pending.request_id, OP_ENABLE)
    assert (error.axis_mask, error.expected_firmware_command, error.firmware_sequence) == (
        0b111, CMD_ENABLE, 11,
    )
    assert "request=" in str(error) and "raw_accepted_seq=11" in str(error)
    assert "raw_active_cmd=2" in str(error) and "controller_seq=11" in str(error)
    assert "enabled_mask=0x0000 enable_known_mask=0x0000" in str(error)
    assert "referenced_mask=0x0000 armed=False" in str(error)
    assert service._pending is None
    assert not service.busy
    assert service.command_status == "rejected"
    assert not service.enabled
    assert service.enabled_mask == 0
    assert service.enable_known_mask == 0
    assert not client.uncertain
    assert any(
        "session=305419896 request=" in record.message
        and "operation=5" in record.message
        and "mask=0x0007" in record.message
        and "expected_cmd=2" in record.message
        and "firmware_seq=11" in record.message
        and "raw_accepted_seq=11" in record.message
        and "raw_state=0" in record.message
        and "raw_fault=0" in record.message
        and "raw_active_cmd=2" in record.message
        and "controller_seq=11" in record.message
        and "enabled_mask=0x0000 enable_known_mask=0x0000" in record.message
        and "referenced_mask=0x0000 armed=False" in record.message
        for record in caplog.records
    )

