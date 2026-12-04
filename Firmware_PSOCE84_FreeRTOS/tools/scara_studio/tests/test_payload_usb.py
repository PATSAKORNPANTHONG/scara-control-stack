from __future__ import annotations

import struct
import time

import pytest

from scara_studio.payload_usb import DeepcraftStreamReader

DEVICE_ID = 0
FEATURE_COUNT = 68


def _varint(value: int) -> bytes:
    if value < 0:
        value &= 0xFFFF_FFFF_FFFF_FFFF
    encoded = bytearray()
    while value > 0x7F:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _var(field: int, value: int, *, force: bool = False) -> bytes:
    """Match proto3 implicit-presence output, except oneof values when forced."""
    if value == 0 and not force:
        return b""
    return _varint(field << 3) + _varint(value)


def _blob(field: int, value: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(value)) + value


def _string(field: int, value: str) -> bytes:
    return _blob(field, value.encode("utf-8"))


def _float(field: int, value: float) -> bytes:
    return _varint((field << 3) | 5) + struct.pack("<f", value)


def _delimited(value: bytes) -> bytes:
    return _varint(len(value)) + value


def _feature_labels() -> list[str]:
    axis_labels = [
        "current A",
        "drive RPM",
        "encoder counts",
        "target counts",
        "position error counts",
        "command RPM",
        "acceleration setting",
        "requested command code",
        "coordinator command code",
        "motion state",
        "motion fault",
        "command axis selected",
        "current valid",
        "position valid",
        "RPM valid",
        "command valid",
        "INA age ms",
        "position age ms",
        "RPM age ms",
        "status age ms",
    ]
    return [f"J{axis} {label}" for axis in range(1, 4) for label in axis_labels] + [
        "Source sequence low 16",
        "Source sequence high 16",
        "Source timestamp ms low 16",
        "Source timestamp ms high 16",
        "Source boot generation low 16",
        "Source boot generation high 16",
        "Command sequence",
        "Accepted command sequence",
    ]


def _capabilities_response(
    *,
    name: str = "SCARA_LIVE",
    protocol_major: int = 2,
    source_items: tuple[str, ...] = ("Demo", "CM33 shared cache (live)"),
) -> bytes:
    option_oneof = (
        _var(1, 0)
        + _var(2, 0)
        + b"".join(_string(3, item) for item in source_items)
    )
    option = _var(1, 1) + _string(2, "Data source") + _blob(7, option_oneof)
    protocol_version = _var(1, protocol_major) + _var(2, 3)
    device = (
        _var(1, DEVICE_ID)
        + _string(2, name)
        + _var(4, 1)
        + _blob(5, option)
        + _var(7, 0)
    )
    board = _string(2, "PSoC E84") + _blob(4, protocol_version) + _blob(6, device)
    capabilities = _blob(1, board) + _var(2, 0x5343)
    return _delimited(_blob(1, capabilities))


def _stream_config(
    *,
    datatype: int = 7,
    frequency: float = 100.0,
    feature_count: int = FEATURE_COUNT,
    direction: int = 2,
    name: str = "SCARA synchronized telemetry v1",
) -> bytes:
    dimension = _string(1, "Feature") + _var(2, feature_count)
    dimension += b"".join(_string(3, label) for label in _feature_labels()[:feature_count])
    return (
        _string(1, name)
        + _var(2, direction)
        + _var(3, datatype)
        + _blob(4, dimension)
        + _float(5, frequency)
        + _var(6, 4)
        + _string(7, "schema 1; F32; axis-major; CM33 monotonic milliseconds since boot")
    )


def _configuration_response(
    *,
    source: int = 1,
    status: int = 0,
    stream: bytes | None = None,
    device: int = DEVICE_ID,
) -> bytes:
    # OptionValue.oneof_value has explicit oneof presence, even when selecting index 0.
    selected = _var(1, 1) + _var(5, source, force=True)
    config = (
        _var(1, device)
        + _blob(2, selected)
        + _blob(3, _stream_config() if stream is None else stream)
        + _var(4, status)
        + _string(5, "Ready")
        + _var(6, 0x5344)
    )
    return _delimited(_blob(2, config))


def _telemetry_frame(
    sequence: int,
    timestamp_ms: int,
    boot_generation: int = 4,
    command_sequence: int = 23,
    accepted_sequence: int = 23,
) -> tuple[float, ...]:
    values = [float(index) for index in range(FEATURE_COUNT)]
    values[60] = float(sequence & 0xFFFF)
    values[61] = float((sequence >> 16) & 0xFFFF)
    values[62] = float(timestamp_ms & 0xFFFF)
    values[63] = float((timestamp_ms >> 16) & 0xFFFF)
    values[64] = float(boot_generation & 0xFFFF)
    values[65] = float((boot_generation >> 16) & 0xFFFF)
    values[66] = float(command_sequence)
    values[67] = float(accepted_sequence)
    return tuple(values)


def _data_response(
    frames: tuple[tuple[float, ...], ...],
    *,
    frame_number: int = 0,
    device: int = DEVICE_ID,
    stream: int = 0,
) -> bytes:
    payload = struct.pack(f"<{len(frames) * FEATURE_COUNT}f", *(v for row in frames for v in row))
    chunk = (
        _var(1, device)
        + _var(2, stream)
        + _var(3, len(frames))
        + _var(4, frame_number)
        + _blob(5, payload)
    )
    return _delimited(_blob(4, chunk))


class FakeSerial:
    def __init__(
        self,
        *,
        config: bytes | None = None,
        after_start: bytes = b"",
        capabilities: bytes | None = None,
        read_chunk_size: int = 4096,
        read_delay: bool = False,
    ) -> None:
        self.incoming = bytearray(capabilities or _capabilities_response())
        self.config_response = config or _configuration_response()
        self.after_start = after_start
        self.read_chunk_size = read_chunk_size
        self.read_delay = read_delay
        self.timeout = 0.05
        self.timeout_history: list[float] = []
        self.writes: list[bytes] = []
        self.closed = False
        self.disconnected = False

    def write(self, data: bytes) -> int:
        self.writes.append(bytes(data))
        if len(self.writes) == 2:
            self.incoming.extend(self.config_response)
        elif len(self.writes) == 3:
            self.incoming.extend(self.after_start)
        return len(data)

    def read(self, size: int) -> bytes:
        self.timeout_history.append(float(self.timeout))
        if self.disconnected:
            raise OSError("USB disconnected")
        if not self.incoming:
            if self.read_delay and self.timeout:
                time.sleep(self.timeout)
            return b""
        count = min(size, self.read_chunk_size, len(self.incoming))
        result = bytes(self.incoming[:count])
        del self.incoming[:count]
        return result

    def close(self) -> None:
        self.closed = True


def _factory(serial: FakeSerial):
    def create(port: str, **kwargs: object) -> FakeSerial:
        assert port == "COM_FAKE"
        assert float(kwargs["timeout"]) <= 0.2
        return serial

    return create


def _request_kinds(requests: list[bytes]) -> list[int]:
    kinds: list[int] = []
    for wire in requests:
        size = wire[0]
        assert size < 0x80
        assert len(wire) == size + 1
        assert (wire[1] & 0x07) == 2
        kinds.append(wire[1] >> 3)
    return kinds


def _wire_fields(message: bytes) -> list[tuple[int, int | bytes]]:
    fields = []
    offset = 0
    while offset < len(message):
        tag = 0
        shift = 0
        while True:
            byte = message[offset]
            offset += 1
            tag |= (byte & 0x7F) << shift
            if byte < 0x80:
                break
            shift += 7
        number, wire = tag >> 3, tag & 7
        if wire == 0:
            value = 0
            shift = 0
            while True:
                byte = message[offset]
                offset += 1
                value |= (byte & 0x7F) << shift
                if byte < 0x80:
                    break
                shift += 7
        elif wire == 2:
            size = message[offset]
            offset += 1
            if size >= 0x80:
                raise AssertionError("test helper only expects short length prefixes")
            value = bytes(message[offset:offset + size])
            offset += size
        else:
            raise AssertionError(f"unexpected wire type {wire}")
        fields.append((number, value))
    return fields


def _request_body(wire: bytes, field_number: int) -> bytes:
    size = wire[0]
    assert size < 0x80
    assert len(wire) == size + 1
    message = wire[1:]
    tag = _varint((field_number << 3) | 2)
    assert message.startswith(tag)
    offset = len(tag)
    length = message[offset]
    assert length < 0x80
    return message[offset + 1:offset + 1 + length]


def _open_with(serial: FakeSerial) -> DeepcraftStreamReader:
    reader = DeepcraftStreamReader("COM_FAKE", serial_factory=_factory(serial))
    reader.open()
    return reader


def test_open_negotiates_live_schema_and_close_sends_stop_only() -> None:
    serial = FakeSerial(after_start=_data_response((_telemetry_frame(0x12345678, 0x89ABCDEF),)))
    reader = _open_with(serial)

    assert reader.metadata["device"] == "SCARA_LIVE"
    assert reader.metadata["source"] == "CM33 shared cache (live)"
    assert reader.metadata["stream"] == "SCARA synchronized telemetry v1"
    assert reader.metadata["feature_count"] == 68
    assert reader.metadata["frequency_hz"] == pytest.approx(100.0)
    rows = reader.read_frames()
    assert len(rows) == 1
    row = rows[0]
    assert len(row) == 68
    assert (int(row[61]) << 16) | int(row[60]) == 0x12345678
    assert (int(row[63]) << 16) | int(row[62]) == 0x89ABCDEF
    assert (int(row[65]) << 16) | int(row[64]) == 4
    assert row[66:68] == (23.0, 23.0)

    reader.close()
    reader.close()
    assert _request_kinds(serial.writes) == [1, 2, 3, 4]
    assert _wire_fields(_request_body(serial.writes[0], 1)) == [(1, 1), (2, 0x5343)]
    config = _request_body(serial.writes[1], 2)
    config_fields = _wire_fields(config)
    assert config_fields[0] == (1, DEVICE_ID)
    assert config_fields[2] == (3, 0x5344)
    assert _wire_fields(config_fields[1][1]) == [(1, 1), (5, 1)]
    start = _request_body(serial.writes[2], 3)
    assert _wire_fields(start) == [(1, DEVICE_ID)]
    stop = _request_body(serial.writes[3], 4)
    assert _wire_fields(stop) == [(1, DEVICE_ID * 2)]
    assert serial.closed
    assert reader.metadata["frames_received"] == 1
    assert reader.metadata["last_source_timestamp_ms"] == 0x89ABCDEF
    diagnostics = reader.diagnostics
    diagnostics["frames_received"] = 0
    assert reader.metadata["frames_received"] == 1


def test_read_frames_keeps_partial_length_varint_until_complete() -> None:
    response = _data_response((_telemetry_frame(0, 10),))
    serial = FakeSerial(after_start=response, read_chunk_size=1)
    reader = _open_with(serial)

    rows = reader.read_frames()

    assert len(rows) == 1
    assert rows[0][62:64] == (10.0, 0.0)
    reader.close()


def test_read_frames_skips_unknown_protobuf_fields() -> None:
    response = _data_response((_telemetry_frame(0, 10),))
    payload = response[2:]
    with_unknown = _delimited(_blob(99, b"future-field") + payload)
    serial = FakeSerial(after_start=with_unknown)
    reader = _open_with(serial)

    assert len(reader.read_frames()) == 1
    reader.close()


@pytest.mark.parametrize(
    "prefix",
    [b"\x80" * 5, _varint(65537), b"\xff\xff\xff\xff\x1f"],
    ids=["unterminated-varint", "oversize-message", "length-overflow"],
)
def test_read_frames_rejects_malformed_or_oversize_length_prefix(prefix: bytes) -> None:
    serial = FakeSerial(after_start=prefix)
    reader = _open_with(serial)

    with pytest.raises(ValueError):
        reader.read_frames()
    reader.close()


def test_read_frames_rejects_truncated_nested_length_field() -> None:
    # Response.data is present, but its DataChunk length extends past the message.
    malformed = _delimited(_varint((4 << 3) | 2) + _varint(20) + b"\x08\x07")
    reader = _open_with(FakeSerial(after_start=malformed))

    with pytest.raises(ValueError):
        reader.read_frames()
    reader.close()


def test_read_frames_rejects_truncated_protobuf_field_varint() -> None:
    reader = _open_with(FakeSerial(after_start=_delimited(b"\x80")))

    with pytest.raises(ValueError, match="truncated protobuf varint"):
        reader.read_frames()
    reader.close()


@pytest.mark.parametrize(
    "capabilities",
    [
        _capabilities_response(name="OTHER_DEVICE"),
        _capabilities_response(protocol_major=1),
        _capabilities_response(source_items=("Demo",)),
    ],
    ids=["unexpected-device", "wrong-protocol-major", "missing-live-source"],
)
def test_open_rejects_unexpected_capabilities_without_starting(capabilities: bytes) -> None:
    serial = FakeSerial(capabilities=capabilities)
    reader = DeepcraftStreamReader("COM_FAKE", serial_factory=_factory(serial))

    with pytest.raises(ValueError):
        reader.open()

    assert _request_kinds(serial.writes) == [1]
    assert serial.closed


@pytest.mark.parametrize(
    "config",
    [
        _configuration_response(source=0),
        _configuration_response(status=3),
        _configuration_response(stream=_stream_config(datatype=6)),
        _configuration_response(stream=_stream_config(frequency=50.0)),
        _configuration_response(stream=_stream_config(feature_count=67)),
        _configuration_response(stream=_stream_config(direction=1)),
        _configuration_response(device=9),
    ],
    ids=["demo-selected", "error-status", "non-f32", "wrong-rate", "wrong-shape", "input-only", "wrong-device"],
)
def test_open_fails_closed_on_wrong_configuration(config: bytes) -> None:
    serial = FakeSerial(config=config)
    reader = DeepcraftStreamReader("COM_FAKE", serial_factory=_factory(serial))

    with pytest.raises(ValueError):
        reader.open()

    assert _request_kinds(serial.writes) == [1, 2]
    assert serial.closed


@pytest.mark.parametrize(
    "response",
    [
        _data_response((_telemetry_frame(0, 10),), device=9),
        _data_response((_telemetry_frame(0, 10),), stream=1),
    ],
    ids=["unexpected-device", "unexpected-stream"],
)
def test_read_frames_rejects_unexpected_data_origin(response: bytes) -> None:
    reader = _open_with(FakeSerial(after_start=response))

    with pytest.raises(ValueError):
        reader.read_frames()
    reader.close()


def test_read_frames_rejects_source_sequence_gap_and_boot_restart() -> None:
    gap = _data_response((_telemetry_frame(10, 100), _telemetry_frame(12, 120)))
    reader = _open_with(FakeSerial(after_start=gap))
    with pytest.raises(ValueError, match="gap|loss|sequence"):
        reader.read_frames()
    reader.close()

    restart = _data_response((_telemetry_frame(0, 10, boot_generation=4),))
    reader = _open_with(FakeSerial(after_start=restart))
    assert len(reader.read_frames()) == 1
    reader._serial.incoming.extend(
        _data_response((_telemetry_frame(1, 20, boot_generation=5),), frame_number=1)
    )
    with pytest.raises(ValueError, match="boot|restart|loss"):
        reader.read_frames()
    reader.close()


def test_read_frames_rejects_frame_number_gap_between_chunks() -> None:
    first = _data_response((_telemetry_frame(10, 100),), frame_number=0)
    second = _data_response((_telemetry_frame(11, 110),), frame_number=2)
    reader = _open_with(FakeSerial(after_start=first + second))

    with pytest.raises(ValueError, match="gap|loss|frame"):
        reader.read_frames()
    reader.close()


def test_read_frames_rejects_loss_before_first_source_frame() -> None:
    response = _data_response((_telemetry_frame(0, 10),), frame_number=1)
    reader = _open_with(FakeSerial(after_start=response))

    with pytest.raises(ValueError, match="first DataChunk frame number"):
        reader.read_frames()
    reader.close()


def test_read_frames_turns_protocol_error_response_into_oserror() -> None:
    error = _var(2, 9) + _string(1, "device busy")
    response = _delimited(_blob(3, error))
    reader = _open_with(FakeSerial(after_start=response))

    with pytest.raises(OSError, match="device busy"):
        reader.read_frames()
    reader.close()


def test_read_frames_reports_disconnect_as_oserror() -> None:
    serial = FakeSerial()
    reader = _open_with(serial)
    serial.disconnected = True

    with pytest.raises(OSError, match="disconnect"):
        reader.read_frames()
    reader.close()


def test_read_frames_timeout_is_bounded_and_returns_no_rows() -> None:
    serial = FakeSerial(read_delay=True)
    reader = _open_with(serial)
    started = time.monotonic()

    assert reader.read_frames() == []

    assert time.monotonic() - started <= 0.35
    assert serial.timeout_history
    assert max(serial.timeout_history) <= 0.2
    reader.close()

