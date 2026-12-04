"""Read-only host access to the SCARA DeepCraft Protocol V2 USB stream.

The firmware uses nanopb's delimited encoding for every Request and Response.
This module implements only the bounded protobuf fields needed for the
capabilities/configuration handshake and the live F32 DataChunk stream.
"""

from __future__ import annotations

import math
import struct
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from typing import Any

_MAX_MESSAGE_BYTES = 64 * 1024
_MAX_FIELDS = 2048
_MAX_NESTING = 24
_READ_TIMEOUT_SECONDS = 0.2
_SERIAL_READ_SLICE_SECONDS = 0.05
_HANDSHAKE_TIMEOUT_SECONDS = 2.0
_MAX_CHUNK_FRAMES = 4
_FEATURE_COUNT = 68
_FRAME_BYTES = _FEATURE_COUNT * 4
_DEVICE_NAME = "SCARA_LIVE"
_LIVE_SOURCE = "CM33 shared cache (live)"
_STREAM_NAME = "SCARA synchronized telemetry v1"
_STREAM_UNIT = "schema 1; F32; axis-major; CM33 monotonic milliseconds since boot"


def _axis_feature_labels() -> tuple[str, ...]:
    labels = (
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
    )
    return tuple(f"J{axis} {label}" for axis in range(1, 4) for label in labels) + (
        "Source sequence low 16",
        "Source sequence high 16",
        "Source timestamp ms low 16",
        "Source timestamp ms high 16",
        "Source boot generation low 16",
        "Source boot generation high 16",
        "Command sequence",
        "Accepted command sequence",
    )


_FEATURE_LABELS = _axis_feature_labels()


class _NeedMoreData(Exception):
    pass


def _decode_varint(data: bytes | bytearray, offset: int, *, max_bytes: int = 10) -> tuple[int, int]:
    value = 0
    for index in range(max_bytes):
        if offset >= len(data):
            raise _NeedMoreData
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise ValueError("protobuf varint overflows 64 bits")
        value |= (byte & 0x7F) << (index * 7)
        if byte < 0x80:
            return value, offset
    raise ValueError("protobuf varint is too long")


def _complete_varint(data: bytes, offset: int) -> tuple[int, int]:
    try:
        return _decode_varint(data, offset)
    except _NeedMoreData as exc:
        raise ValueError("truncated protobuf varint") from exc


def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= 0xFFFF_FFFF_FFFF_FFFF
    result = bytearray()
    while value > 0x7F:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def _field_varint(field_number: int, value: int) -> bytes:
    return _encode_varint(field_number << 3) + _encode_varint(value)


def _field_bytes(field_number: int, value: bytes) -> bytes:
    return (
        _encode_varint((field_number << 3) | 2)
        + _encode_varint(len(value))
        + value
    )


def _delimit(message: bytes) -> bytes:
    return _encode_varint(len(message)) + message


def _skip_group(data: bytes, offset: int, group_number: int, depth: int) -> int:
    if depth > _MAX_NESTING:
        raise ValueError("protobuf group nesting limit exceeded")
    while offset < len(data):
        tag, offset = _complete_varint(data, offset)
        number, wire_type = tag >> 3, tag & 7
        if number == 0:
            raise ValueError("protobuf field number zero is invalid")
        if wire_type == 4:
            if number != group_number:
                raise ValueError("protobuf end-group field does not match")
            return offset
        if wire_type == 0:
            _, offset = _complete_varint(data, offset)
        elif wire_type == 1:
            offset += 8
        elif wire_type == 2:
            size, offset = _complete_varint(data, offset)
            if size > _MAX_MESSAGE_BYTES:
                raise ValueError("protobuf field exceeds the size limit")
            offset += size
        elif wire_type == 3:
            offset = _skip_group(data, offset, number, depth + 1)
        elif wire_type == 5:
            offset += 4
        else:
            raise ValueError("invalid protobuf wire type")
        if offset > len(data):
            raise ValueError("truncated protobuf field")
    raise ValueError("unterminated protobuf group")


def _parse_fields(data: bytes, *, depth: int = 0) -> list[tuple[int, int, Any]]:
    if depth > _MAX_NESTING:
        raise ValueError("protobuf message nesting limit exceeded")
    if len(data) > _MAX_MESSAGE_BYTES:
        raise ValueError("protobuf message exceeds the size limit")
    fields: list[tuple[int, int, Any]] = []
    offset = 0
    while offset < len(data):
        if len(fields) >= _MAX_FIELDS:
            raise ValueError("protobuf message contains too many fields")
        tag, offset = _complete_varint(data, offset)
        number, wire_type = tag >> 3, tag & 7
        if number == 0 or number > (1 << 29) - 1:
            raise ValueError("protobuf field number is invalid")
        if wire_type == 0:
            value, offset = _complete_varint(data, offset)
        elif wire_type == 1:
            end = offset + 8
            if end > len(data):
                raise ValueError("truncated protobuf fixed64 field")
            value, offset = data[offset:end], end
        elif wire_type == 2:
            size, offset = _complete_varint(data, offset)
            if size > _MAX_MESSAGE_BYTES:
                raise ValueError("protobuf field exceeds the size limit")
            end = offset + size
            if end > len(data):
                raise ValueError("truncated protobuf length-delimited field")
            value, offset = data[offset:end], end
        elif wire_type == 3:
            offset = _skip_group(data, offset, number, depth + 1)
            value = None
        elif wire_type == 4:
            raise ValueError("unexpected protobuf end-group field")
        elif wire_type == 5:
            end = offset + 4
            if end > len(data):
                raise ValueError("truncated protobuf fixed32 field")
            value, offset = data[offset:end], end
        else:
            raise ValueError("invalid protobuf wire type")
        fields.append((number, wire_type, value))
    return fields


def _values(fields: list[tuple[int, int, Any]], number: int, wire: int) -> list[Any]:
    result = []
    for field_number, wire_type, value in fields:
        if field_number == number:
            if wire_type != wire:
                raise ValueError(f"protobuf field {number} has the wrong wire type")
            result.append(value)
    return result


def _one(
    fields: list[tuple[int, int, Any]],
    number: int,
    wire: int,
    *,
    required: bool = False,
    default: Any = None,
) -> Any:
    found = _values(fields, number, wire)
    if len(found) > 1:
        raise ValueError(f"protobuf field {number} is unexpectedly repeated")
    if not found:
        if required:
            raise ValueError(f"required protobuf field {number} is missing")
        return default
    return found[0]


def _only_oneof(
    fields: list[tuple[int, int, Any]],
    choices: dict[int, int],
    label: str,
) -> tuple[int, Any]:
    found = []
    for number, wire_type, value in fields:
        if number in choices:
            if wire_type != choices[number]:
                raise ValueError(f"protobuf {label} has the wrong wire type")
            found.append((number, value))
    if len(found) != 1:
        raise ValueError(f"protobuf {label} must contain exactly one value")
    return found[0]


def _int32(value: int) -> int:
    value &= 0xFFFF_FFFF
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def _sint32(value: int) -> int:
    return (value >> 1) ^ -(value & 1)


def _utf8(value: bytes, field_name: str) -> str:
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"protobuf {field_name} is not valid UTF-8") from exc


def _response_body(message: bytes) -> tuple[int, bytes]:
    fields = _parse_fields(message)
    candidates = [(number, wire, value) for number, wire, value in fields if 1 <= number <= 5]
    if len(candidates) != 1:
        raise ValueError("protobuf Response must contain exactly one response type")
    number, wire_type, body = candidates[0]
    if wire_type != 2:
        raise ValueError("protobuf Response type has the wrong wire type")
    return number, body


def _capabilities_request() -> bytes:
    # BoardCapabilitiesRequest.device is sint32; -1 requests every device.
    request = _field_varint(1, 1) + _field_varint(2, 0x5343)
    return _delimit(_field_bytes(1, request))


def _device_request(kind: int, device_id: int, *, signed: bool = False) -> bytes:
    value = (device_id << 1) ^ (device_id >> 31) if signed else device_id
    return _delimit(_field_bytes(kind, _field_varint(1, value)))


class DeepcraftStreamReader:
    """Negotiate and read only the live 68-float SCARA telemetry stream."""

    def __init__(self, port: str, *, serial_factory: Callable[..., Any] | None = None) -> None:
        if not isinstance(port, str) or not port.strip():
            raise ValueError("port must be a non-empty serial port name")
        self.port = port
        self._serial_factory = serial_factory
        self._metadata_lock = threading.RLock()
        self._serial: Any | None = None
        self._rx = bytearray()
        self._device_id: int | None = None
        self._started = False
        self._failed = False
        self._expected_frame_number: int | None = None
        self._last_source_sequence: int | None = None
        self._source_boot_generation: int | None = None
        self._metadata: dict[str, Any] = {
            "connected": False,
            "last_close_error": None,
            "streaming": False,
            "protocol_version": None,
            "board_name": None,
            "device": None,
            "device_id": None,
            "source": None,
            "stream": None,
            "stream_id": None,
            "datatype": None,
            "feature_count": None,
            "feature_labels": None,
            "frequency_hz": None,
            "max_frame_count": None,
            "frames_received": 0,
            "chunks_received": 0,
            "last_frame_number": None,
            "last_source_sequence": None,
            "last_source_timestamp_ms": None,
            "source_boot_generation": None,
            "command_sequence": None,
            "accepted_command_sequence": None,
            "last_frame_count": 0,
        }

    @property
    def metadata(self) -> dict[str, Any]:
        """Return a snapshot of validated stream details and receive counters."""
        with self._metadata_lock:
            return deepcopy(self._metadata)

    @property
    def diagnostics(self) -> dict[str, Any]:
        """Thread-safe diagnostics snapshot for UI and capture consumers."""
        return self.metadata

    def _set_metadata(self, **values: Any) -> None:
        with self._metadata_lock:
            self._metadata.update(values)

    def _make_serial(self) -> Any:
        kwargs = {
            "baudrate": 115200,
            "timeout": _SERIAL_READ_SLICE_SECONDS,
            "write_timeout": _READ_TIMEOUT_SECONDS,
        }
        if self._serial_factory is not None:
            return self._serial_factory(self.port, **kwargs)
        try:
            import serial  # type: ignore[import-not-found]
        except ImportError as exc:
            raise OSError("pyserial is required to open a DeepCraft USB port") from exc
        connection = serial.Serial(port=None, **kwargs)
        try:
            # Set modem lines before open so serial-driver defaults do not
            # momentarily assert control lines that could reset attached gear.
            connection.dtr = False
            connection.rts = False
            connection.port = self.port
            connection.open()
        except Exception:
            connection.close()
            raise
        return connection

    def _read_some(self, deadline: float) -> bytes:
        if self._serial is None:
            raise OSError("USB stream is not open")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return b""
        try:
            self._serial.timeout = min(_SERIAL_READ_SLICE_SECONDS, remaining)
            data = self._serial.read(4096)
        except Exception as exc:
            raise OSError(f"USB serial read failed: {exc}") from exc
        if data is None:
            raise OSError("USB serial read returned no result")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise OSError("USB serial read returned a non-byte result")
        if len(data) > 4096:
            raise OSError("USB serial read exceeded its bounded request")
        return bytes(data)

    def _write(self, message: bytes) -> None:
        if self._serial is None:
            raise OSError("USB stream is not open")
        try:
            written = self._serial.write(message)
        except Exception as exc:
            raise OSError(f"USB serial write failed: {exc}") from exc
        if written != len(message):
            raise OSError("USB serial write was incomplete")

    def _write_request(self, message: bytes) -> None:
        if len(message) > _MAX_MESSAGE_BYTES + 5:
            raise ValueError("outgoing protobuf request exceeds the size limit")
        self._write(message)

    def _pop_message(self) -> bytes | None:
        if not self._rx:
            return None
        length = 0
        prefix_size = 0
        for index, byte in enumerate(self._rx[:5]):
            prefix_size = index + 1
            length |= (byte & 0x7F) << (7 * index)
            if index == 4 and byte > 0x0F:
                raise ValueError("delimited protobuf length overflows 32 bits")
            if byte < 0x80:
                break
        else:
            if len(self._rx) >= 5:
                raise ValueError("delimited protobuf length varint is too long")
            return None
        if self._rx[prefix_size - 1] >= 0x80:
            return None
        if length > _MAX_MESSAGE_BYTES:
            raise ValueError("delimited protobuf message exceeds the size limit")
        total = prefix_size + length
        if len(self._rx) < total:
            return None
        message = bytes(self._rx[prefix_size:total])
        del self._rx[:total]
        return message

    def _read_message(self, timeout: float, *, optional: bool = False) -> bytes | None:
        deadline = time.monotonic() + timeout
        while True:
            message = self._pop_message()
            if message is not None:
                return message
            if time.monotonic() >= deadline:
                if optional:
                    return None
                raise OSError("timed out waiting for a DeepCraft response")
            data = self._read_some(deadline)
            if data:
                self._rx.extend(data)
                if len(self._rx) > _MAX_MESSAGE_BYTES + 4096:
                    raise ValueError("USB receive buffer exceeds the size limit")
            elif time.monotonic() >= deadline and optional:
                return None

    def _read_response(self, timeout: float) -> tuple[int, bytes]:
        message = self._read_message(timeout)
        assert message is not None
        response_type, body = _response_body(message)
        if response_type == 3:
            error_fields = _parse_fields(body)
            text = _one(error_fields, 1, 2, default=b"")
            raise OSError(f"DeepCraft reported an error: {_utf8(text, 'error message')}")
        return response_type, body

    def _capabilities(self) -> tuple[int, dict[str, Any]]:
        self._write_request(_capabilities_request())
        response_type, body = self._read_response(_HANDSHAKE_TIMEOUT_SECONDS)
        if response_type != 1:
            raise ValueError("device did not return board capabilities")
        response = _parse_fields(body)
        tag = _one(response, 2, 0, required=True)
        if _int32(tag) != 0x5343:
            raise ValueError("capability response tag does not match the request")
        board_data = _one(response, 1, 2, required=True)
        board = _parse_fields(board_data)
        board_name = _utf8(_one(board, 2, 2, required=True), "board name")
        version_data = _one(board, 4, 2, required=True)
        version = _parse_fields(version_data)
        major = _one(version, 1, 0, required=True)
        if _int32(major) != 2:
            raise ValueError("device does not implement DeepCraft Protocol V2")

        device_entries = _values(board, 6, 2)
        matches: list[tuple[int, list[tuple[int, int, Any]]]] = []
        for entry in device_entries:
            fields = _parse_fields(entry)
            name = _utf8(_one(fields, 2, 2, required=True), "device name")
            if name == _DEVICE_NAME:
                # proto3 implicit-presence scalar fields may omit their zero value.
                device_id = _int32(_one(fields, 1, 0, default=0))
                matches.append((device_id, fields))
        if len(matches) != 1:
            raise ValueError("capabilities must contain exactly one SCARA_LIVE device")
        device_id, device_fields = matches[0]
        if device_id < 0:
            raise ValueError("SCARA_LIVE has an invalid device id")
        device_type = _one(device_fields, 4, 0, required=True)
        if _int32(device_type) != 1:
            raise ValueError("SCARA_LIVE is not declared as a sensor device")

        source_options = []
        for option_data in _values(device_fields, 5, 2):
            option = _parse_fields(option_data)
            if _int32(_one(option, 1, 0, required=True)) == 1:
                source_options.append(option)
        if len(source_options) != 1:
            raise ValueError("SCARA_LIVE data-source option is missing or duplicated")
        option = source_options[0]
        if _utf8(_one(option, 2, 2, required=True), "option name") != "Data source":
            raise ValueError("SCARA_LIVE option id 1 is not the data-source selector")
        value_tag, value = _only_oneof(option, {number: 2 for number in range(4, 11)}, "option value")
        if value_tag != 7:
            raise ValueError("SCARA_LIVE data source is not a one-of selector")
        oneof = _parse_fields(value)
        items = [_utf8(value, "data-source item") for value in _values(oneof, 3, 2)]
        if items != ["Demo", _LIVE_SOURCE]:
            raise ValueError("SCARA_LIVE source options do not match the live telemetry contract")

        return device_id, {
            "protocol_version": (2, _int32(_one(version, 2, 0, default=0))),
            "board_name": board_name,
            "device": _DEVICE_NAME,
            "device_id": device_id,
            "source": _LIVE_SOURCE,
        }

    def _configure_live(self, device_id: int) -> None:
        option = _field_varint(1, 1) + _field_varint(5, 1)
        config = (
            _field_varint(1, device_id)
            + _field_bytes(2, option)
            + _field_varint(3, 0x5344)
        )
        self._write_request(_delimit(_field_bytes(2, config)))
        response_type, body = self._read_response(_HANDSHAKE_TIMEOUT_SECONDS)
        if response_type != 2:
            raise ValueError("device did not return a configuration response")
        response = _parse_fields(body)
        # Device id 0 and DEVICE_STATUS_READY (0) are commonly absent on wire.
        if _int32(_one(response, 1, 0, default=0)) != device_id:
            raise ValueError("configuration response refers to a different device")
        if _int32(_one(response, 6, 0, required=True)) != 0x5344:
            raise ValueError("configuration response tag does not match the request")
        if _int32(_one(response, 4, 0, default=0)) != 0:
            message = _utf8(_one(response, 5, 2, default=b""), "device status")
            raise ValueError(f"SCARA_LIVE is not ready: {message}")

        source_values = []
        for option_data in _values(response, 2, 2):
            option = _parse_fields(option_data)
            if _int32(_one(option, 1, 0, required=True)) == 1:
                source_values.append(option)
        if len(source_values) != 1:
            raise ValueError("configuration response omitted the data-source selection")
        selected_tag, selected_value = _only_oneof(
            source_values[0], {2: 0, 3: 5, 4: 0, 5: 0, 6: 2, 7: 2, 8: 2}, "option value"
        )
        if selected_tag != 5 or _int32(selected_value) != 1:
            raise ValueError("SCARA_LIVE did not accept the live CM33 data source")

        streams = _values(response, 3, 2)
        if len(streams) != 1:
            raise ValueError("SCARA_LIVE must expose exactly one telemetry stream")
        stream = _parse_fields(streams[0])
        stream_name = _utf8(_one(stream, 1, 2, required=True), "stream name")
        if stream_name != _STREAM_NAME:
            raise ValueError("SCARA_LIVE stream name does not match schema v1")
        if _int32(_one(stream, 2, 0, required=True)) != 2:
            raise ValueError("SCARA_LIVE stream is not board-to-host")
        if _int32(_one(stream, 3, 0, required=True)) != 7:
            raise ValueError("SCARA_LIVE stream datatype is not F32")
        frequency_data = _one(stream, 5, 5, required=True)
        frequency = struct.unpack("<f", frequency_data)[0]
        if not math.isfinite(frequency) or abs(frequency - 100.0) > 0.01:
            raise ValueError("SCARA_LIVE stream frequency is not nominal 100 Hz")
        max_frame_count = _int32(_one(stream, 6, 0, required=True))
        if max_frame_count != _MAX_CHUNK_FRAMES:
            raise ValueError("SCARA_LIVE chunk size does not match the four-frame contract")
        unit = _utf8(_one(stream, 7, 2, required=True), "stream unit")
        if unit != _STREAM_UNIT:
            raise ValueError("SCARA_LIVE stream unit does not identify schema 1")

        dimensions = _values(stream, 4, 2)
        if len(dimensions) != 1:
            raise ValueError("SCARA_LIVE stream must have one Feature dimension")
        dimension = _parse_fields(dimensions[0])
        dimension_name = _utf8(_one(dimension, 1, 2, required=True), "dimension name")
        feature_count = _int32(_one(dimension, 2, 0, required=True))
        labels = [_utf8(value, "feature label") for value in _values(dimension, 3, 2)]
        if dimension_name != "Feature" or feature_count != _FEATURE_COUNT:
            raise ValueError("SCARA_LIVE stream does not contain exactly 68 features")
        if labels != list(_FEATURE_LABELS):
            raise ValueError("SCARA_LIVE feature labels do not match schema v1 order")

        self._set_metadata(
            stream=stream_name,
            stream_id=0,
            datatype="F32",
            feature_count=feature_count,
            frequency_hz=frequency,
            max_frame_count=max_frame_count,
            feature_labels=tuple(labels),
        )

    def open(self) -> DeepcraftStreamReader:
        if self._started:
            return self
        if self._serial is not None:
            self.close()
        self._rx.clear()
        self._failed = False
        self._expected_frame_number = None
        self._last_source_sequence = None
        self._source_boot_generation = None
        self._device_id = None
        self._set_metadata(
            last_close_error=None,
            protocol_version=None,
            board_name=None,
            device=None,
            device_id=None,
            source=None,
            stream=None,
            stream_id=None,
            datatype=None,
            feature_count=None,
            feature_labels=None,
            frequency_hz=None,
            max_frame_count=None,
            frames_received=0,
            chunks_received=0,
            last_frame_number=None,
            last_source_sequence=None,
            last_source_timestamp_ms=None,
            source_boot_generation=None,
            command_sequence=None,
            accepted_command_sequence=None,
            last_frame_count=0,
        )
        start_attempted = False
        try:
            self._serial = self._make_serial()
            self._set_metadata(connected=True)
            device_id, details = self._capabilities()
            self._device_id = device_id
            self._set_metadata(**details)
            self._configure_live(device_id)
            start_attempted = True
            self._write_request(_device_request(3, device_id))
            self._started = True
            self._set_metadata(streaming=True)
            return self
        except Exception:
            self._failed = True
            self._started = False
            self._set_metadata(streaming=False)
            if start_attempted and self._serial is not None and self._device_id is not None:
                try:
                    self._write_request(_device_request(4, self._device_id, signed=True))
                except OSError as exc:
                    self._set_metadata(last_close_error=str(exc))
            self._dispose_serial()
            raise

    def _dispose_serial(self) -> None:
        serial, self._serial = self._serial, None
        self._set_metadata(connected=False)
        if serial is not None:
            try:
                serial.close()
            except OSError as exc:
                self._set_metadata(last_close_error=str(exc))

    def close(self) -> None:
        if self._serial is None:
            self._set_metadata(streaming=False)
            return
        was_started = self._started
        self._started = False
        self._set_metadata(streaming=False)
        try:
            if was_started and self._device_id is not None:
                # StopRequest is the sole control message sent during teardown.
                self._write_request(_device_request(4, self._device_id, signed=True))
        except OSError as exc:
            self._set_metadata(last_close_error=str(exc))
        finally:
            self._dispose_serial()

    def _decode_chunk(self, body: bytes) -> list[tuple[float, ...]]:
        chunk = _parse_fields(body)
        # The first live chunk normally has device=0, stream=0, frame_number=0.
        device_id = _int32(_one(chunk, 1, 0, default=0))
        stream_id = _int32(_one(chunk, 2, 0, default=0))
        frame_count = _int32(_one(chunk, 3, 0, required=True))
        frame_number = _int32(_one(chunk, 4, 0, default=0)) & 0xFFFF_FFFF
        payload = _one(chunk, 5, 2, required=True)
        if device_id != self._device_id:
            raise ValueError("DataChunk came from an unexpected device")
        if stream_id != 0:
            raise ValueError("DataChunk came from an unexpected stream")
        if not 1 <= frame_count <= _MAX_CHUNK_FRAMES:
            raise ValueError("DataChunk frame count is outside the configured bound")
        if len(payload) != frame_count * _FRAME_BYTES:
            raise ValueError("DataChunk F32 payload length does not match its frame count")
        if self._expected_frame_number is None and frame_number != 0:
            raise ValueError("first DataChunk frame number indicates telemetry loss")
        if self._expected_frame_number is not None and frame_number != self._expected_frame_number:
            raise ValueError("DataChunk frame-number gap indicates telemetry loss")

        flat = struct.unpack(f"<{frame_count * _FEATURE_COUNT}f", payload)
        rows = [
            tuple(flat[index * _FEATURE_COUNT:(index + 1) * _FEATURE_COUNT])
            for index in range(frame_count)
        ]
        source_boot_generation = self._source_boot_generation
        last_source_sequence = self._last_source_sequence
        for row in rows:
            parts = row[60:68]
            if any(
                not math.isfinite(value)
                or value < 0
                or value > 65535
                or not value.is_integer()
                for value in parts
            ):
                raise ValueError("DataChunk source or command identity is malformed")
            source_sequence = (int(row[61]) << 16) | int(row[60])
            boot_generation = (int(row[65]) << 16) | int(row[64])
            if source_boot_generation is not None and boot_generation != source_boot_generation:
                raise ValueError("source boot generation changed during capture")
            if last_source_sequence is not None:
                expected_sequence = (last_source_sequence + 1) & 0xFFFF_FFFF
                if source_sequence != expected_sequence:
                    raise ValueError("source sequence gap indicates telemetry loss")
            source_boot_generation = boot_generation
            last_source_sequence = source_sequence
        final_row = rows[-1]
        self._source_boot_generation = source_boot_generation
        self._last_source_sequence = last_source_sequence
        with self._metadata_lock:
            self._metadata.update(
                {
                    "last_source_sequence": last_source_sequence,
                    "last_source_timestamp_ms": (int(final_row[63]) << 16) | int(final_row[62]),
                    "source_boot_generation": source_boot_generation,
                    "command_sequence": int(final_row[66]),
                    "accepted_command_sequence": int(final_row[67]),
                    "chunks_received": self._metadata["chunks_received"] + 1,
                    "frames_received": self._metadata["frames_received"] + frame_count,
                    "last_frame_number": frame_number,
                    "last_frame_count": frame_count,
                }
            )
        self._expected_frame_number = (frame_number + frame_count) & 0xFFFF_FFFF
        return rows

    def _consume_response(self, message: bytes) -> list[tuple[float, ...]]:
        response_type, body = _response_body(message)
        if response_type == 3:
            error = _parse_fields(body)
            message_bytes = _one(error, 1, 2, default=b"")
            text = _utf8(message_bytes, "error message")
            code = _int32(_one(error, 2, 0, default=0))
            raise OSError(f"DeepCraft stream error {code}: {text}")
        if response_type != 4:
            raise ValueError("received an unexpected control response during streaming")
        return self._decode_chunk(body)

    def read_frames(self) -> list[tuple[float, ...]]:
        """Return available raw 68-float frames, blocking no longer than 0.2 s."""
        if self._serial is None or not self._started:
            raise OSError("DeepCraft stream is not open")
        if self._failed:
            raise OSError("DeepCraft stream has failed and must be reopened")
        deadline = time.monotonic() + _READ_TIMEOUT_SECONDS
        rows: list[tuple[float, ...]] = []
        chunks = 0
        try:
            while chunks < 16:
                message = self._pop_message()
                if message is not None:
                    rows.extend(self._consume_response(message))
                    chunks += 1
                    continue
                if rows and not self._rx:
                    return rows
                if time.monotonic() >= deadline:
                    return rows
                data = self._read_some(deadline)
                if data:
                    self._rx.extend(data)
                    if len(self._rx) > _MAX_MESSAGE_BYTES + 4096:
                        raise ValueError("USB receive buffer exceeds the size limit")
                elif time.monotonic() >= deadline:
                    return rows
            return rows
        except (ValueError, OSError):
            self._failed = True
            self._set_metadata(streaming=False)
            raise

