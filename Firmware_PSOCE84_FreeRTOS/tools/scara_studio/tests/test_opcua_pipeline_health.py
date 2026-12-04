from __future__ import annotations

import logging
from collections import deque

import pytest
from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_VERSION,
    OP_DISABLE,
    OP_ENABLE,
    OP_HOME,
    OP_HOME_OFFSET,
    OP_JOG,
    OP_MOVE_J,
    OP_READ_HOME_CONFIG,
    RESULT_ACCEPTED,
    RESULT_FAILED,
    RESULT_IDLE,
    RESULT_REJECTED,
    RESULT_SUCCEEDED,
    ControlFrameTracker,
    OpcUaControlFrame,
    OpcUaControlRejectedError,
    OpcUaControlSchemaError,
    OpcUaControlService,
    OpcUaControlUncertainError,
    decode_control_frame,
)
from scara_studio.psoc_direct import (
    CMD_DISABLE,
    CMD_ENABLE,
    CMD_HOME_OFFSET,
    CMD_MOVE_J,
    CMD_READ_HOME_CONFIG,
    MOTION_DONE,
)


def _u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _raw(*, map_version: int = 7, sequence: int = 0, state: int = 0, command: int = 0) -> list[int]:
    words = [0] * 125
    words[80] = map_version
    words[96] = sequence
    words[97] = state
    words[99] = 0x0007
    words[106:109] = [1, 1, 1]
    words[113] = command
    return words


def _frame(
    *,
    generation: int,
    owner: int = 0,
    request: int = 0,
    operation: int = 0,
    result: int = RESULT_IDLE,
    axis_mask: int = 0,
    enabled_mask: int = 0,
    enable_known_mask: int = 0,
    referenced_mask: int = 0,
    firmware_command: int = 0,
    sequence: int = 0,
    map_version: int = 7,
    gateway_age_ms: int = 25,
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
    words[8:11] = [result, 0, operation]
    words[11:14] = [enabled_mask, enable_known_mask, referenced_mask]
    words[14] = int(armed)
    words[15] = gateway_age_ms
    raw = _raw(map_version=map_version) if raw_words is None else list(raw_words)
    assert len(raw) == 125
    words[16:141] = raw
    words[145:149] = home_config_masks
    words[149] = 0xFFFF if home_config_axis is None else home_config_axis
    words[150] = home_config_sequence
    words[151] = sequence
    words[153:156] = [axis_mask, firmware_command, sequence]
    _u32(words, 158, generation)
    decoded = decode_control_frame(words)
    return OpcUaControlFrame(decoded, generation, observed_s, None if gateway_age_ms == 0xFFFF else observed_s - gateway_age_ms / 1000.0)


class _Client:
    connected = True
    uncertain = False
    connection_generation = 23

    def __init__(self, *frames: OpcUaControlFrame):
        self.frames = deque(frames)
        self.requests: list[tuple[tuple[int, ...], int]] = []
        self.stop_pulses: list[int] = []

    def read_frame(self):
        if not self.frames:
            raise AssertionError("unexpected OPC UA frame read")
        return self.frames.popleft()

    def write_request(self, words, commit_id):
        self.requests.append((tuple(words), commit_id))

    def pulse_best_effort_stop(self):
        self.stop_pulses.append(1)
        return 1

    def close(self):
        self.connected = False


@pytest.fixture
def control_caplog(caplog, monkeypatch):
    logger = logging.getLogger("scara_studio.opcua_control")
    monkeypatch.setattr(logger, "propagate", True)
    monkeypatch.setattr(logger, "disabled", False)
    caplog.set_level(logging.INFO, logger=logger.name)
    return caplog


def _owned_service(*, initial: OpcUaControlFrame | None = None):
    session = 0x12345678
    client = _Client()
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)
    service._session_id = session
    service._owns_session = True
    service._armed = True
    initial = initial or _frame(
        generation=2,
        owner=session,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=_raw(),
        armed=True,
    )
    service._last_frame = initial
    service._snapshot = service._snapshot_from_frame(initial)
    service._enabled_mask = 0b111
    service._enable_known_mask = 0b111
    service._referenced_axis_mask = 0b111
    return service, client, session


@pytest.mark.parametrize("result", [RESULT_REJECTED, RESULT_FAILED])
def test_invalid_rejected_terminal_immediately_revokes_cached_state(result):
    service, client, session = _owned_service()
    service._home_config_by_axis[0] = object()
    service._last_home_config = object()
    pending = service._send_request(OP_ENABLE, axis_mask=1, timeout_ms=8000)
    terminal = _frame(
        generation=4, owner=session, request=pending.request_id,
        operation=OP_ENABLE, result=result, axis_mask=1,
        firmware_command=CMD_ENABLE, sequence=21, map_version=0,
        enabled_mask=7, enable_known_mask=7, referenced_mask=7, armed=True,
    )

    with pytest.raises(OpcUaControlRejectedError):
        service._accept_frame(terminal)

    assert service.enabled_mask == service.enable_known_mask == 0
    assert service.referenced_axis_mask == 0
    assert not service._home_config_by_axis and service._last_home_config is None
    assert service._pending is None and not service.busy
    assert len(client.requests) == 1  # No retry or recovery write.


@pytest.mark.parametrize(
    "invalid_kwargs,expected_status",
    (
        ({"map_version": 0}, "telemetry_unavailable"),
        ({"map_version": 6}, "telemetry_unavailable"),
        ({"gateway_age_ms": 0xFFFF}, "telemetry_unavailable"),
        ({"gateway_age_ms": 700}, "telemetry_stale"),
    ),
)
def test_idle_upstream_health_revoke_and_recover_without_disconnecting(
    invalid_kwargs, expected_status, control_caplog
):
    service, client, session = _owned_service()
    service._accept_frame(_frame(
        generation=2,
        owner=session,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=_raw(),
        armed=True,
    ))
    assert service.command_status == "idle"
    assert service.enabled_mask == service.enable_known_mask == 0b111
    service._home_config_by_axis[0] = None
    service._last_home_config = object()

    invalid_frame = _frame(
        generation=4,
        owner=session,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=_raw(map_version=invalid_kwargs.get("map_version", 7)),
        armed=True,
        **{key: value for key, value in invalid_kwargs.items() if key != "map_version"},
    )
    service._accept_frame(invalid_frame)
    service._accept_frame(_frame(
        generation=6,
        owner=session,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=_raw(map_version=invalid_kwargs.get("map_version", 7)),
        armed=True,
        **{key: value for key, value in invalid_kwargs.items() if key != "map_version"},
    ))

    assert service.command_status == expected_status
    assert service.enabled_mask == service.enable_known_mask == 0
    assert service.referenced_axis_mask == 0
    assert service.home_config_for_axis(0) is None
    assert service._last_home_config is None
    assert service.enabled
    assert service.owns_control_session
    assert client.connected
    assert client.requests == []
    assert client.stop_pulses == []
    assert sum("phase=psoc_to_plc" in record.getMessage() for record in control_caplog.records) == 2

    service._accept_frame(_frame(
        generation=8,
        owner=session,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=_raw(),
        armed=True,
    ))

    assert service.command_status == "idle"
    assert service.enabled_mask == service.enable_known_mask == 0
    assert service.referenced_axis_mask == 0
    assert service._home_config_by_axis == {}
    assert service.enabled
    assert service.owns_control_session
    assert client.connected
    assert client.requests == []
    assert client.stop_pulses == []
    assert sum("phase=psoc_to_plc" in record.getMessage() for record in control_caplog.records) == 3


def test_generation_rollback_is_reported_as_opcua_transport_uncertain(control_caplog):
    session = 0x12345678
    tracker = ControlFrameTracker(clock=lambda: 10.0)
    first = _frame(generation=4, owner=session, raw_words=_raw(), armed=True)
    rollback = _frame(generation=2, owner=session, raw_words=_raw(), armed=True)

    class _TrackedClient(_Client):
        def read_frame(self):
            return tracker.observe(self.frames.popleft().words, observed_monotonic_s=10.0)

    client = _TrackedClient(first, rollback)
    service = OpcUaControlService(client, clock=lambda: 10.0, sleeper=lambda _delay: None)

    service.poll()
    with pytest.raises(OpcUaControlSchemaError, match="generation moved backwards"):
        service.poll()

    assert service.command_status == "uncertain"
    assert not service.enabled
    assert client.connected
    assert client.stop_pulses == [1]
    assert any("phase=opcua_transport" in record.getMessage() for record in control_caplog.records)


def test_unselected_axis_source_age_does_not_mark_upstream_pipeline_unavailable():
    service, client, session = _owned_service()
    raw = _raw()
    raw[93] = 0xFFFF  # J3 source status age is unknown; XY can still be fresh.

    service._accept_frame(_frame(
        generation=4,
        owner=session,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=raw,
        armed=True,
    ))

    assert service._pipeline_health == "healthy"
    assert service.command_status == "idle"
    assert service.enabled_mask == service.enable_known_mask == 0b111
    assert service.referenced_axis_mask == 0b111
    assert service.owns_control_session
    assert client.connected


def test_invalid_health_seen_during_pending_is_revoked_when_service_becomes_idle():
    service, _client, session = _owned_service()
    service._home_config_by_axis[0] = None
    service._last_home_config = object()
    pending = service._send_request(OP_DISABLE, axis_mask=1, timeout_ms=1000)
    service._accept_frame(_frame(
        generation=4,
        owner=session,
        request=pending.request_id,
        operation=OP_DISABLE,
        result=RESULT_ACCEPTED,
        axis_mask=1,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        firmware_command=CMD_DISABLE,
        sequence=21,
        raw_words=_raw(sequence=21, state=2, command=CMD_DISABLE),
        armed=True,
    ))

    service._accept_frame(_frame(
        generation=6,
        owner=session,
        request=pending.request_id,
        operation=OP_DISABLE,
        result=RESULT_SUCCEEDED,
        axis_mask=1,
        enabled_mask=0b110,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        firmware_command=CMD_DISABLE,
        sequence=21,
        map_version=0,
        raw_words=_raw(map_version=0, sequence=21, state=MOTION_DONE, command=CMD_DISABLE),
        armed=True,
    ))

    assert service.command_status == "done"
    assert service.busy is False
    assert service._pending is None
    assert service.enabled_mask == service.enable_known_mask == 0
    assert service.referenced_axis_mask == 0
    assert service._home_config_by_axis == {}

    service._accept_frame(_frame(
        generation=8,
        owner=session,
        enabled_mask=0b110,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        raw_words=_raw(map_version=0),
        armed=True,
    ))

    assert service.command_status == "telemetry_unavailable"
    assert service.enabled_mask == service.enable_known_mask == 0
    assert service.referenced_axis_mask == 0
    assert service._home_config_by_axis == {}
    assert service._last_home_config is None


@pytest.mark.parametrize(
    "operation,mask,firmware_command",
    (
        (OP_ENABLE, 1, CMD_ENABLE),
        (OP_HOME, 1, 6),
        (OP_HOME_OFFSET, 1, CMD_HOME_OFFSET),
        (OP_JOG, 1, CMD_MOVE_J),
        (OP_MOVE_J, 1, CMD_MOVE_J),
        (OP_READ_HOME_CONFIG, 1, CMD_READ_HOME_CONFIG),
    ),
)
def test_invalid_map_terminal_cannot_grant_cached_state(operation, mask, firmware_command):
    service, client, session = _owned_service()
    pending = service._send_request(
        operation,
        axis_mask=mask,
        timeout_ms=1000,
        home_config_axis=0,
    )
    accepted = _frame(
        generation=4,
        owner=session,
        request=pending.request_id,
        operation=operation,
        result=RESULT_ACCEPTED,
        axis_mask=mask,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        firmware_command=firmware_command,
        sequence=21,
        raw_words=_raw(sequence=21, state=2, command=firmware_command),
        armed=True,
    )
    service._accept_frame(accepted)
    terminal = _frame(
        generation=6,
        owner=session,
        request=pending.request_id,
        operation=operation,
        result=RESULT_SUCCEEDED,
        axis_mask=mask,
        enabled_mask=0b111,
        enable_known_mask=0b111,
        referenced_mask=0b111,
        firmware_command=firmware_command,
        sequence=21,
        map_version=0,
        raw_words=_raw(map_version=0, sequence=21, state=MOTION_DONE, command=firmware_command),
        armed=True,
        home_config_masks=(0b111, 0b111, 0, 0),
        home_config_axis=0,
        home_config_sequence=21,
    )

    with pytest.raises(OpcUaControlUncertainError, match="supported-map"):
        service._accept_frame(terminal)

    assert service.command_status == "uncertain"
    assert service.busy
    assert service._pending is pending
    assert service.enabled_mask == service.enable_known_mask == 0
    assert service.referenced_axis_mask == 0
    assert service._home_config_by_axis == {}
    assert service._last_home_config is None
    assert len(client.requests) == 1
    assert client.stop_pulses == []
    assert client.connected


def test_fresh_map7_enable_done_still_grants_only_correlated_selected_axis():
    service, client, session = _owned_service()
    pending = service._send_request(OP_ENABLE, axis_mask=1, timeout_ms=1000)
    service._accept_frame(_frame(
        generation=4,
        owner=session,
        request=pending.request_id,
        operation=OP_ENABLE,
        result=RESULT_ACCEPTED,
        axis_mask=1,
        firmware_command=CMD_ENABLE,
        sequence=21,
        raw_words=_raw(sequence=21, state=2, command=CMD_ENABLE),
        armed=True,
    ))
    assert service.enabled_mask == service.enable_known_mask == 0b111

    service._accept_frame(_frame(
        generation=6,
        owner=session,
        request=pending.request_id,
        operation=OP_ENABLE,
        result=RESULT_SUCCEEDED,
        axis_mask=1,
        enabled_mask=1,
        enable_known_mask=1,
        firmware_command=CMD_ENABLE,
        sequence=21,
        raw_words=_raw(sequence=21, state=MOTION_DONE, command=CMD_ENABLE),
        armed=True,
    ))

    assert service.command_status == "done"
    assert service.enabled_mask == service.enable_known_mask == 0b111
    assert service.busy is False
    assert client.connected

