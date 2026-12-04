"""Validated, loopback-only OPC UA control for the SCARA Studio count panel.

The PLC remains the physical command owner.  This module implements only the
frozen ``GVL_SCARA_OPCUA_CONTROL`` mailbox and its correlated status frame; it
does not expose arbitrary PLC symbols or a Modbus fallback.
"""

from __future__ import annotations

import logging
import math
import secrets
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from .hardware_status import DEFAULT_DAMAGED_DO_CHANNELS, normalize_damaged_do_channels
from .opcua_monitor import validate_anonymous_loopback_endpoint
from .payload_inference import (
    PAYLOAD_INFERENCE_RESULT_WORDS,
    PAYLOAD_OFFSET_MAX_MG,
    PAYLOAD_OFFSET_MIN_MG,
    decode_payload_inference_words,
)
from .payload_tag import PAYLOAD_TAG_INFERENCE_FLAG, validate_payload_tag_words
from .psoc_direct import (
    CMD_DISABLE,
    CMD_ENABLE,
    CMD_HOME_OFFSET,
    CMD_MOVE_J,
    CMD_READ_HOME_CONFIG,
    CMD_RESET_FAULT,
    CMD_STOP,
    DEFAULT_DIRECT_CALIBRATION,
    DIRECT_SUPPORTED_MAP_VERSIONS,
    DO_GROUP_MASKED_WRITE_CAPABILITY,
    DO_RELAY_SYNC_READY,
    FEEDBACK_MAX_AGE_MS,
    HOME_CONFIG_MAX_AGE_MS,
    HOME_OFFSET_TIMEOUT_MS,
    MOTION_DONE,
    MOTION_FAULT,
    MOTION_IDLE,
    DirectPsocBusyError,
    DirectPsocMotionIdentity,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
    plan_coordinated_speeds,
)

_LOGGER = logging.getLogger(__name__)


def _log_cleanup_failure(action: str, error: Exception) -> None:
    detail = str(error).replace("\r", " ").replace("\n", " ")[:160]
    _LOGGER.debug("OPC UA %s cleanup failed (%s): %s", action, type(error).__name__, detail)


INTERFACE_SIGNATURE = "SCARA_STUDIO_OPCUA_CONTROL_V1"
GVL_BROWSE_NAME = "GVL_SCARA_OPCUA_CONTROL"
SIGNATURE_BROWSE_NAME = "InterfaceSignature"
REQUEST_BROWSE_NAME = "Request"
COMMIT_BROWSE_NAME = "CommitId"
HEARTBEAT_BROWSE_NAME = "Heartbeat"
STOP_BROWSE_NAME = "StopId"
FRAME_BROWSE_NAME = "Frame"
PAYLOAD_FRAME_BROWSE_NAME = "PayloadFrame"
PAYLOAD_WEIGHT_GVL = "GVL_SCARA_PAYLOAD_WEIGHT"
PAYLOAD_OFFSET_BROWSE_NAME = "PayloadOffsetMg"
_PAYLOAD_WEIGHT_OUTPUTS = ("PayloadRawWeightG", "PayloadAdjustedWeightG", "PayloadWeightValid")
DASHBOARD_ZERO_COUNTS_BROWSE_NAME = "DashboardZeroCounts"

REQUEST_WORDS = 32
FRAME_WORDS = 160
REQUEST_MAGIC = 0x5343
FRAME_MAGIC = 0x5344
INTERFACE_VERSION = 1
REQUEST_CRC_WORD_OFFSET = 28

OP_ACQUIRE = 1
OP_RELEASE = 2
OP_ARM = 3
OP_DISARM = 4
OP_ENABLE = 5
OP_DISABLE = 6
OP_STOP = 7
OP_RESET_FAULT = 8
OP_JOG = 9
OP_HOME = 10
OP_HOME_OFFSET = 11
OP_READ_HOME_CONFIG = 12
OP_MOVE_J = 13
OP_DO = 14
OP_AO = 15
OP_DO_GROUP = 16
OP_HOME_OFFSET_CYCLE = 17
OP_PAYLOAD_TAG = 18

RESULT_IDLE = 0
RESULT_ACCEPTED = 1
RESULT_SUCCEEDED = 2
RESULT_REJECTED = 3
RESULT_FAILED = 4

REASON_TEXT = {
    0: "no error",
    1: "malformed request",
    2: "control session mismatch",
    3: "feedback is stale or unavailable",
    4: "controller is busy or another owner is active",
    5: "controls are disarmed",
    6: "the motion controller rejected the command",
    7: "the command deadline expired",
    8: "the motion controller reported a fault",
    9: "the requested operation is unsupported",
    10: "the command parameters exceed configured limits",
    11: "the control owner lease expired",
    12: "request CRC mismatch",
    13: "request was replayed or arrived out of order",
}

FW_COMMAND_BY_OPERATION = {
    OP_ENABLE: CMD_ENABLE,
    OP_DISABLE: CMD_DISABLE,
    OP_STOP: CMD_STOP,
    OP_RESET_FAULT: CMD_RESET_FAULT,
    OP_JOG: CMD_MOVE_J,
    OP_HOME: 6,  # Firmware HOME. CMD_HOME_OFFSET is a separate operation.
    OP_HOME_OFFSET: CMD_HOME_OFFSET,
    OP_HOME_OFFSET_CYCLE: CMD_ENABLE,
    OP_READ_HOME_CONFIG: CMD_READ_HOME_CONFIG,
    OP_MOVE_J: CMD_MOVE_J,
}

_READ_WRITE = frozenset((REQUEST_BROWSE_NAME, COMMIT_BROWSE_NAME, HEARTBEAT_BROWSE_NAME, STOP_BROWSE_NAME))
_EXPECTED_SYMBOLS = frozenset(
    (
        SIGNATURE_BROWSE_NAME,
        REQUEST_BROWSE_NAME,
        COMMIT_BROWSE_NAME,
        HEARTBEAT_BROWSE_NAME,
        STOP_BROWSE_NAME,
        FRAME_BROWSE_NAME,
    )
)
_SYMBOL_SCHEMA = {
    SIGNATURE_BROWSE_NAME: (12, -1, None),  # String
    REQUEST_BROWSE_NAME: (5, 1, REQUEST_WORDS),  # UInt16[]
    COMMIT_BROWSE_NAME: (7, -1, None),  # UInt32
    HEARTBEAT_BROWSE_NAME: (5, 1, 4),
    STOP_BROWSE_NAME: (7, -1, None),
    FRAME_BROWSE_NAME: (5, 1, FRAME_WORDS),
}

_MAX_OBJECT_BROWSE_NODES = 10_000
_MAX_OBJECT_BROWSE_DEPTH = 10
_MAX_MEMBER_BROWSE_NODES = 256
_MAX_MEMBER_BROWSE_DEPTH = 4
_MAX_DATATYPE_DEPTH = 32
_UA_OPERATION_TIMEOUT_S = 0.20
_SYNC_WRAPPER_TIMEOUT_S = 0.30
_OWNER_LEASE_S = 1.0
_HEARTBEAT_INTERVAL_S = 0.100
_POLL_INTERVAL_S = 0.050
_DEFAULT_ACK_TIMEOUT_S = 5.0
# The PLC defaults zero-timeout I/O requests to 5000 ms and expires them with
# a strict greater-than check. Leave one bounded second for PLC/UA publication
# so the host can receive that correlated terminal result before declaring an
# unknown outcome.
_DEFAULT_IO_TIMEOUT_S = 6.0
_STOP_WAIT_TIMEOUT_S = 2.0
_UINT32_MAX = 0xFFFF_FFFF
_UINT16_MAX = 0xFFFF
_CONNECTION_GENERATION_LOCK = threading.Lock()
_CONNECTION_GENERATION = 0
_SESSION_ID_LOCK = threading.Lock()
_ISSUED_SESSION_IDS: set[int] = set()


class OpcUaControlError(RuntimeError):
    """Control transport, ownership, or correlated command failure."""


class OpcUaControlRejectedError(OpcUaControlError):
    """A correlated PLC terminal rejection, with its exact command ticket."""

    def __init__(
        self,
        message: str,
        *,
        session_id: int,
        request_id: int,
        operation: int,
        axis_mask: int,
        expected_firmware_command: int,
        firmware_sequence: int,
        result: int,
        reason: int,
    ) -> None:
        super().__init__(message)
        self.session_id = session_id
        self.request_id = request_id
        self.operation = operation
        self.axis_mask = axis_mask
        self.expected_firmware_command = expected_firmware_command
        self.firmware_sequence = firmware_sequence
        self.result = result
        self.reason = reason


class OpcUaControlSchemaError(OpcUaControlError):
    """The endpoint does not match the frozen writable control schema."""


class OpcUaControlFrameBusyError(OpcUaControlSchemaError):
    """A read overlapped PLC publication; no frame has been accepted."""


class OpcUaControlUncertainError(OpcUaControlError):
    """A write may have reached the PLC; the session must not issue work again."""


class OpcUaControlInterruptedError(OpcUaControlError):
    """A bounded synchronous wait yielded so a queued priority action can run."""


def _u32(words: Sequence[int], offset: int) -> int:
    return (words[offset] << 16) | words[offset + 1]


def _put_u32(words: list[int], offset: int, value: int) -> None:
    if type(value) is not int or not 0 <= value <= _UINT32_MAX:
        raise ValueError("Unsigned 32-bit value is out of range")
    words[offset] = (value >> 16) & _UINT16_MAX
    words[offset + 1] = value & _UINT16_MAX


def _generation_is_newer(candidate: int, baseline: int) -> bool:
    delta = (candidate - baseline) & _UINT32_MAX
    return 0 < delta < 0x8000_0000 and not (delta & 1)


def _put_i32(words: list[int], offset: int, value: int) -> None:
    if type(value) is not int or not -(1 << 31) <= value <= (1 << 31) - 1:
        raise ValueError("Signed encoder count must fit a 32-bit DINT")
    _put_u32(words, offset, value & _UINT32_MAX)


def _i32(words: Sequence[int], offset: int) -> int:
    value = _u32(words, offset)
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def _crc32_words(words: Sequence[int]) -> int:
    if len(words) < 28:
        raise ValueError("CRC input needs request words 0..27")
    raw = bytearray()
    for word in words[:28]:
        if type(word) is not int or not 0 <= word <= _UINT16_MAX:
            raise ValueError("CRC input contains an invalid WORD")
        raw.extend(((word >> 8) & 0xFF, word & 0xFF))
    return zlib.crc32(raw) & _UINT32_MAX


def encode_request(
    *,
    session_id: int,
    request_id: int,
    operation: int,
    axis_mask: int = 0,
    targets: Sequence[int] = (0, 0, 0),
    rpm: Sequence[int] = (0, 0, 0),
    acceleration: int = 0,
    timeout_ms: int = 0,
    channel: int = 0,
    value: int = 0,
    do_group_mask: int = 0,
    home_config_axis: int = 0,
    payload_tag: Sequence[int] | None = None,
) -> tuple[int, ...]:
    """Encode one complete 32-WORD request with CRC32 and zero reserved words."""
    if type(session_id) is not int or not 1 <= session_id <= _UINT32_MAX:
        raise ValueError("Control session ID must be a nonzero UDINT")
    if type(request_id) is not int or not 1 <= request_id <= _UINT32_MAX:
        raise ValueError("Request ID must be a nonzero UDINT")
    if type(operation) is not int or not 1 <= operation <= OP_PAYLOAD_TAG:
        raise ValueError(f"Control operation must be 1..{OP_PAYLOAD_TAG}")
    if type(axis_mask) is not int or not 0 <= axis_mask <= 0x0007:
        raise ValueError("Axis mask must be 0..7")
    target_values = tuple(targets)
    speed_values = tuple(rpm)
    if len(target_values) != 3 or len(speed_values) != 3:
        raise ValueError("Request needs three target counts and three RPM values")
    if any(type(speed) is not int or not 0 <= speed <= _UINT16_MAX for speed in speed_values):
        raise ValueError("RPM values must be unsigned WORDs")
    for label, number in (("acceleration", acceleration), ("channel", channel), ("value", value),
                          ("DO group mask", do_group_mask), ("Home Config axis", home_config_axis)):
        if type(number) is not int or not 0 <= number <= _UINT16_MAX:
            raise ValueError(f"{label} must be an unsigned WORD")
    if type(timeout_ms) is not int or not 0 <= timeout_ms <= _UINT32_MAX:
        raise ValueError("Timeout must be an unsigned 32-bit millisecond value")

    words = [0] * REQUEST_WORDS
    words[0] = REQUEST_MAGIC
    words[1] = INTERFACE_VERSION
    _put_u32(words, 2, session_id)
    _put_u32(words, 4, request_id)
    words[6] = operation
    words[7] = axis_mask
    for axis, target in enumerate(target_values):
        _put_i32(words, 8 + 2 * axis, target)
    words[14:17] = speed_values
    words[17] = acceleration
    _put_u32(words, 18, timeout_ms)
    words[20] = channel
    words[21] = value
    words[22] = do_group_mask
    words[23] = home_config_axis
    if operation == OP_PAYLOAD_TAG:
        if payload_tag is None or any(words[7:24]):
            raise ValueError("Payload tag must be the only operation argument")
        words[8:20] = validate_payload_tag_words(tuple(payload_tag))
    elif payload_tag is not None:
        raise ValueError("Only the payload tag operation accepts tag words")
    checksum = _crc32_words(words)
    _put_u32(words, REQUEST_CRC_WORD_OFFSET, checksum)
    return tuple(words)


@dataclass(frozen=True)
class OpcUaControlFrame:
    """Validated stable PLC control frame and locally preserved sample times."""

    words: tuple[int, ...]
    generation: int
    outer_changed_monotonic_s: float
    raw_received_monotonic_s: float | None

    @property
    def owner_session(self) -> int:
        return _u32(self.words, 4)

    @property
    def acknowledged_request_id(self) -> int:
        return _u32(self.words, 6)

    @property
    def result(self) -> int:
        return self.words[8]

    @property
    def reason(self) -> int:
        return self.words[9]

    @property
    def acknowledged_operation(self) -> int:
        return self.words[10]

    @property
    def enabled_mask(self) -> int:
        return self.words[11]

    @property
    def enable_known_mask(self) -> int:
        return self.words[12]

    @property
    def referenced_axis_mask(self) -> int:
        return self.words[13]

    @property
    def armed(self) -> bool:
        return bool(self.words[14])

    @property
    def gateway_age_ms(self) -> int | None:
        value = self.words[15]
        return None if value == _UINT16_MAX else value

    @property
    def raw_words(self) -> tuple[int, ...]:
        return self.words[16:141]

    @property
    def ao_commands(self) -> tuple[int, int, int, int]:
        return self.words[141:145]  # type: ignore[return-value]

    @property
    def home_config_masks(self) -> tuple[int, int, int, int]:
        return self.words[145:149]  # type: ignore[return-value]

    @property
    def home_config_axis(self) -> int | None:
        value = self.words[149]
        return None if value == _UINT16_MAX else value

    @property
    def home_config_sequence(self) -> int:
        return self.words[150]

    @property
    def firmware_command_sequence(self) -> int:
        return self.words[151]

    @property
    def teach_hold_required(self) -> bool:
        return bool(self.words[152])

    @property
    def acknowledged_axis_mask(self) -> int:
        return self.words[153]

    @property
    def acknowledged_firmware_command(self) -> int:
        return self.words[154]

    @property
    def acknowledged_final_sequence(self) -> int:
        return self.words[155]


def decode_control_frame(source: Iterable[int]) -> tuple[int, ...]:
    """Validate the frame's fixed width, metadata, seqlock, masks and reserves."""
    try:
        words = tuple(source)
    except TypeError as exc:
        raise OpcUaControlSchemaError("Frame must be a 160-WORD array") from exc
    if len(words) != FRAME_WORDS:
        raise OpcUaControlSchemaError(f"Frame must contain exactly {FRAME_WORDS} WORDs")
    if any(type(word) is not int or not 0 <= word <= _UINT16_MAX for word in words):
        raise OpcUaControlSchemaError("Frame contains a non-WORD value")
    if words[0:2] != (FRAME_MAGIC, INTERFACE_VERSION):
        raise OpcUaControlSchemaError("Control frame magic/version mismatch")
    generation = _u32(words, 2)
    if generation == 0 or generation & 1 or generation != _u32(words, 158):
        raise OpcUaControlFrameBusyError(
            "Control frame generation is zero, odd, or inconsistent "
            f"(begin={generation}, end={_u32(words, 158)})"
        )
    if words[8] not in (RESULT_IDLE, RESULT_ACCEPTED, RESULT_SUCCEEDED, RESULT_REJECTED, RESULT_FAILED):
        raise OpcUaControlSchemaError("Control frame result code is unsupported")
    if words[9] not in REASON_TEXT:
        raise OpcUaControlSchemaError("Control frame reason code is unsupported")
    if words[10] > OP_PAYLOAD_TAG:
        raise OpcUaControlSchemaError("Control frame acknowledged operation is unsupported")
    for offset, label in ((11, "enabled"), (12, "known-enable"), (13, "referenced"), (153, "acknowledged-axis")):
        if words[offset] & ~0x0007:
            raise OpcUaControlSchemaError(f"Control frame {label} mask selects unknown axes")
    if words[14] not in (0, 1) or words[152] not in (0, 1):
        raise OpcUaControlSchemaError("Control frame Boolean word is not 0 or 1")
    if words[149] != _UINT16_MAX and words[149] > 2:
        raise OpcUaControlSchemaError("Control frame Home Config axis is out of range")
    if words[156:158] != (0, 0):
        raise OpcUaControlSchemaError("Control frame reserved words are nonzero")
    return words


class ControlFrameTracker:
    """Reject torn/replayed frames and preserve first-observed generation times."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._generation: int | None = None
        self._words: tuple[int, ...] | None = None
        self._changed_at: float | None = None
        self._raw_received_at: float | None = None

    def observe(
        self, source: Iterable[int], *, observed_monotonic_s: float | None = None
    ) -> OpcUaControlFrame:
        words = decode_control_frame(source)
        now = self._clock() if observed_monotonic_s is None else observed_monotonic_s
        if type(now) not in (int, float) or not math.isfinite(now):
            raise OpcUaControlSchemaError("Control frame observation time is invalid")
        generation = _u32(words, 2)
        if self._generation is not None:
            assert self._words is not None and self._changed_at is not None
            if generation == self._generation:
                if words != self._words:
                    raise OpcUaControlSchemaError(
                        "Control frame changed without advancing its generation"
                    )
                return OpcUaControlFrame(
                    words, generation, self._changed_at, self._raw_received_at
                )
            delta = (generation - self._generation) & _UINT32_MAX
            if not 0 < delta < 0x8000_0000 or delta & 1:
                raise OpcUaControlSchemaError("Control frame generation moved backwards")
        self._generation = generation
        self._words = words
        self._changed_at = float(now)
        gateway_age_ms = None if words[15] == _UINT16_MAX else words[15]
        self._raw_received_at = None
        if gateway_age_ms is not None:
            received_at = self._changed_at - gateway_age_ms / 1000.0
            # Preserve exactly representable timestamps. Round older only if
            # float subtraction would make the gateway sample look younger.
            if (self._changed_at - received_at) * 1000.0 < gateway_age_ms:
                received_at = math.nextafter(received_at, -math.inf)
            self._raw_received_at = received_at
        return OpcUaControlFrame(
            words, generation, self._changed_at, self._raw_received_at
        )

    def reset(self) -> None:
        self._generation = None
        self._words = None
        self._changed_at = None
        self._raw_received_at = None


def _browse_name(reference) -> str:
    browse_name = getattr(reference, "BrowseName", None)
    name = getattr(browse_name, "Name", None)
    if not isinstance(name, str):
        raise OpcUaControlSchemaError("OPC UA reference has no valid BrowseName")
    return name


def _node_class_is(node_class, candidate) -> bool:
    return node_class == candidate


def _resolve_control_gvl(client, ua, *, gvl_name=GVL_BROWSE_NAME, allow_missing=False):
    queue = deque(((client.get_objects_node(), 0),))
    visited = set()
    matches = []
    node_count = 1
    truncated = False
    while queue:
        node, depth = queue.popleft()
        node_key = str(getattr(node, "nodeid", id(node)))
        if node_key in visited:
            continue
        visited.add(node_key)
        try:
            references = node.get_children_descriptions()
        except Exception as exc:
            raise OpcUaControlSchemaError(
                f"OPC UA object browse failed ({type(exc).__name__})"
            ) from exc
        for reference in references:
            node_count += 1
            if node_count > _MAX_OBJECT_BROWSE_NODES:
                raise OpcUaControlSchemaError("OPC UA object browse exceeded its node limit")
            if _browse_name(reference) == gvl_name:
                matches.append((client.get_node(reference.NodeId), reference.NodeClass))
            if not _node_class_is(reference.NodeClass, ua.NodeClass.Object):
                continue
            if depth >= _MAX_OBJECT_BROWSE_DEPTH:
                truncated = True
            else:
                queue.append((client.get_node(reference.NodeId), depth + 1))
    if truncated:
        raise OpcUaControlSchemaError(
            "OPC UA browse reached its depth limit before proving the control GVL unique"
        )
    if not matches and allow_missing:
        return None
    if len(matches) != 1:
        raise OpcUaControlSchemaError(
            f"Expected one unique {gvl_name}; found {len(matches)}"
        )
    if not _node_class_is(matches[0][1], ua.NodeClass.Object):
        raise OpcUaControlSchemaError(f"{gvl_name} is not an OPC UA Object")
    return matches[0][0]


def _resolve_control_symbols(client, gvl, ua, *, gvl_name=GVL_BROWSE_NAME, expected_symbols=_EXPECTED_SYMBOLS, optional_symbols=()):
    matches = {name: [] for name in (*expected_symbols, *optional_symbols)}
    queue = deque(((gvl, 0),))
    visited = set()
    count = 0
    truncated = False
    while queue:
        node, depth = queue.popleft()
        node_key = str(getattr(node, "nodeid", id(node)))
        if node_key in visited:
            continue
        visited.add(node_key)
        try:
            references = node.get_children_descriptions()
        except Exception as exc:
            raise OpcUaControlSchemaError(
                f"{gvl_name} member browse failed ({type(exc).__name__})"
            ) from exc
        for reference in references:
            count += 1
            if count > _MAX_MEMBER_BROWSE_NODES:
                raise OpcUaControlSchemaError(f"{gvl_name} browse exceeded its node limit")
            if _node_class_is(reference.NodeClass, ua.NodeClass.Variable):
                name = _browse_name(reference)
                if name not in matches:
                    raise OpcUaControlSchemaError(
                        f"Unexpected variable under {gvl_name}: {name}"
                    )
                matches[name].append(client.get_node(reference.NodeId))
            elif _node_class_is(reference.NodeClass, ua.NodeClass.Object):
                if depth >= _MAX_MEMBER_BROWSE_DEPTH:
                    truncated = True
                else:
                    queue.append((client.get_node(reference.NodeId), depth + 1))
            else:
                raise OpcUaControlSchemaError(f"Unsupported OPC UA node under {gvl_name}")
    if truncated:
        raise OpcUaControlSchemaError(f"{gvl_name} browse reached its depth limit")
    for name, entries in matches.items():
        if name in optional_symbols and not entries:
            continue
        if len(entries) != 1:
            raise OpcUaControlSchemaError(f"Expected one {name}; found {len(entries)}")
    return {name: entries[0] for name, entries in matches.items() if entries}


def _node_id_builtin(node_id, builtin_id: int) -> bool:
    return (
        getattr(node_id, "NamespaceIndex", None) == 0
        and type(getattr(node_id, "Identifier", None)) is int
        and node_id.Identifier == builtin_id
    )


def _node_id_key(node_id):
    namespace = getattr(node_id, "NamespaceIndex", None)
    identifier = getattr(node_id, "Identifier", None)
    if type(namespace) is not int or namespace < 0:
        raise OpcUaControlSchemaError("OPC UA DataType NodeId has an invalid namespace index")
    try:
        hash(identifier)
        ident = (type(identifier), identifier)
    except TypeError:
        ident = (type(identifier), repr(identifier))
    return namespace, ident


def _read_attribute(node, attribute_id, name: str, *, optional_scalar_dimensions: bool = False):
    try:
        data_value = node.read_attribute(attribute_id)
    except Exception as exc:
        if optional_scalar_dimensions and getattr(exc, "code", None) == 0x80350000:
            return None
        raise OpcUaControlSchemaError(
            f"Could not read {name} attribute ({type(exc).__name__})"
        ) from exc
    status = getattr(data_value, "StatusCode", None)
    if optional_scalar_dimensions and getattr(status, "value", None) == 0x80350000:
        return None
    try:
        good = bool(status is not None and status.is_good())
    except Exception as exc:
        raise OpcUaControlSchemaError(f"{name} has an unrecognized OPC UA StatusCode") from exc
    if not good or getattr(data_value, "Value", None) is None:
        raise OpcUaControlSchemaError(f"{name} attribute StatusCode/value is invalid")
    return data_value.Value.Value


def _resolve_declared_builtin(client, declared_id, builtin_id: int, ua, name: str) -> None:
    current = declared_id
    visited = set()
    for depth in range(_MAX_DATATYPE_DEPTH + 1):
        if _node_id_builtin(current, builtin_id):
            return
        key = _node_id_key(current)
        if key in visited:
            raise OpcUaControlSchemaError(f"{name} DataType hierarchy contains a cycle")
        visited.add(key)
        if depth == _MAX_DATATYPE_DEPTH:
            raise OpcUaControlSchemaError(f"{name} DataType hierarchy exceeds its depth limit")
        try:
            parents = client.get_node(current).get_references(
                refs=ua.ObjectIds.HasSubtype,
                direction=ua.BrowseDirection.Inverse,
                nodeclassmask=ua.NodeClass.DataType,
                includesubtypes=False,
            )
        except Exception as exc:
            raise OpcUaControlSchemaError(
                f"{name} DataType browse failed ({type(exc).__name__})"
            ) from exc
        if len(parents) != 1 or not _node_class_is(parents[0].NodeClass, ua.NodeClass.DataType):
            raise OpcUaControlSchemaError(f"{name} DataType has no unique subtype parent")
        current = parents[0].NodeId
    raise OpcUaControlSchemaError(f"{name} DataType hierarchy is unsupported")


def _validate_symbol_schema(client, nodes, ua, *, symbol_schema=_SYMBOL_SCHEMA, read_write=_READ_WRITE) -> None:
    for name, node in nodes.items():
        builtin_id, expected_rank, dimension = symbol_schema[name]
        try:
            declared_type = node.read_data_type()
        except Exception as exc:
            raise OpcUaControlSchemaError(
                f"Could not read {name} DataType ({type(exc).__name__})"
            ) from exc
        if not _node_id_builtin(declared_type, builtin_id):
            _resolve_declared_builtin(client, declared_type, builtin_id, ua, name)
        access = _read_attribute(node, ua.AttributeIds.UserAccessLevel, f"{name} UserAccessLevel")
        if type(access) is not int or not access & 0x01:
            raise OpcUaControlSchemaError(f"{name} is not readable by this client")
        expects_write = name in read_write
        if expects_write != bool(access & 0x02):
            raise OpcUaControlSchemaError(
                f"{name} UserAccessLevel does not match the read/write contract"
            )
        rank = _read_attribute(node, ua.AttributeIds.ValueRank, f"{name} ValueRank")
        if type(rank) is not int or rank != expected_rank:
            shape = "one-dimensional array" if expected_rank == 1 else "scalar"
            raise OpcUaControlSchemaError(f"{name} ValueRank must describe a {shape}")
        dimensions = _read_attribute(
            node,
            ua.AttributeIds.ArrayDimensions,
            f"{name} ArrayDimensions",
            optional_scalar_dimensions=expected_rank == -1,
        )
        if dimension is None:
            if dimensions not in (None, (), []):
                raise OpcUaControlSchemaError(f"{name} ArrayDimensions must be scalar")
        elif (
            not isinstance(dimensions, (tuple, list))
            or len(dimensions) != 1
            or type(dimensions[0]) is not int
            or dimensions[0] != dimension
        ):
            raise OpcUaControlSchemaError(f"{name} ArrayDimensions must be exactly [{dimension}]")


def _status_good(status, name: str) -> None:
    try:
        good = bool(status is not None and status.is_good())
    except Exception as exc:
        raise OpcUaControlError(f"{name} has an unrecognized OPC UA StatusCode") from exc
    if not good:
        raise OpcUaControlError(f"{name} OPC UA StatusCode is not Good")


class OpcUaControlClient:
    """One validated anonymous OPC UA client limited to the frozen control GVL."""

    def __init__(
        self,
        endpoint: str,
        *,
        client_factory: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.endpoint = validate_anonymous_loopback_endpoint(endpoint)
        self._client_factory = client_factory
        self._clock = clock
        self._client = None
        self._ua = None
        self._nodes = None
        self._connected = False
        self._connect_attempted = False
        self._closed = False
        self._uncertain = False
        self._stop_write_attempted = False
        self._last_stop_id = 0
        self._tracker = ControlFrameTracker(clock=clock)
        self._connection_generation: int | None = None
        self._had_connection_generation = False
        self.payload_offset_expected = False

    @property
    def connected(self) -> bool:
        return self._connected and not self._closed

    @property
    def connection_generation(self) -> int | None:
        return self._connection_generation

    @property
    def uncertain(self) -> bool:
        return self._uncertain

    @property
    def payload_inference_available(self) -> bool:
        return self.connected and PAYLOAD_FRAME_BROWSE_NAME in (self._nodes or {})

    def connect(self) -> OpcUaControlFrame:
        if self._connected or self._closed:
            raise OpcUaControlError("OPC UA control client is already connected or closed")
        self._connect_attempted = True
        try:
            if self._client_factory is None:
                from asyncua import ua
                from asyncua.sync import Client

                factory = Client
            else:
                factory = self._client_factory
                ua = getattr(factory, "ua_module", None)
                if ua is None:
                    try:
                        from asyncua import ua as _ua
                    except ImportError as exc:
                        raise OpcUaControlError(
                            "asyncua is required to validate the OPC UA control schema"
                        ) from exc
                    ua = _ua
            self._ua = ua
            try:
                self._client = factory(
                    self.endpoint,
                    timeout=_UA_OPERATION_TIMEOUT_S,
                    sync_wrapper_timeout=_SYNC_WRAPPER_TIMEOUT_S,
                    watchdog_intervall=0.5,
                )
            except TypeError:
                # Small offline fake clients may accept only an endpoint.
                self._client = factory(self.endpoint)
            self._client.connect()
            self._connected = True
            gvl = _resolve_control_gvl(self._client, ua)
            schema = dict(_SYMBOL_SCHEMA)
            optional_schema = {
                PAYLOAD_FRAME_BROWSE_NAME: (5, 1, PAYLOAD_INFERENCE_RESULT_WORDS),
                DASHBOARD_ZERO_COUNTS_BROWSE_NAME: (6, 1, 3),
            }
            nodes = _resolve_control_symbols(self._client, gvl, ua, optional_symbols=optional_schema)
            schema.update(optional_schema)
            _validate_symbol_schema(self._client, nodes, ua, symbol_schema=schema)
            if PAYLOAD_FRAME_BROWSE_NAME in nodes:
                nodes.update(self._resolve_payload_offset())
            self._nodes = nodes
            signature = self.read_value(SIGNATURE_BROWSE_NAME, "String")
            if signature != INTERFACE_SIGNATURE:
                raise OpcUaControlSchemaError("OPC UA control interface signature mismatch")
            frame = self.read_frame()
            global _CONNECTION_GENERATION
            with _CONNECTION_GENERATION_LOCK:
                if _CONNECTION_GENERATION >= _UINT32_MAX:
                    raise OpcUaControlError("Local OPC UA connection generation is exhausted")
                _CONNECTION_GENERATION += 1
                self._connection_generation = _CONNECTION_GENERATION
                self._had_connection_generation = True
            return frame
        except BaseException:
            self.close()
            raise

    def _resolve_payload_offset(self) -> dict:
        try:
            gvl = _resolve_control_gvl(
                self._client, self._ua, gvl_name=PAYLOAD_WEIGHT_GVL, allow_missing=True
            )
            if gvl is None:
                return {}
            self.payload_offset_expected = True
            variables = _resolve_control_symbols(
                self._client, gvl, self._ua, gvl_name=PAYLOAD_WEIGHT_GVL,
                expected_symbols=(PAYLOAD_OFFSET_BROWSE_NAME,), optional_symbols=_PAYLOAD_WEIGHT_OUTPUTS,
            )
            offset = {PAYLOAD_OFFSET_BROWSE_NAME: variables[PAYLOAD_OFFSET_BROWSE_NAME]}
            _validate_symbol_schema(
                self._client, offset, self._ua,
                symbol_schema={PAYLOAD_OFFSET_BROWSE_NAME: (6, -1, None)},
                read_write={PAYLOAD_OFFSET_BROWSE_NAME},
            )
        except OpcUaControlSchemaError as exc:
            _log_cleanup_failure("optional payload offset schema", exc)
            return {}
        return offset

    def _require_connected(self) -> None:
        if not self.connected or self._nodes is None or self._ua is None:
            raise OpcUaControlError("OPC UA control client is disconnected")

    def read_value(self, name: str, expected_variant: str):
        self._require_connected()
        if name not in self._nodes:
            raise OpcUaControlSchemaError("Read is restricted to the control GVL symbols")
        try:
            data_value = self._nodes[name].read_data_value()
        except Exception as exc:
            raise OpcUaControlError(f"OPC UA read of {name} failed ({type(exc).__name__})") from exc
        return self._decode_data_value(name, expected_variant, data_value)

    @staticmethod
    def _decode_data_value(name: str, expected_variant: str, data_value):
        _status_good(getattr(data_value, "StatusCode", None), name)
        variant = getattr(data_value, "Value", None)
        variant_type = getattr(getattr(variant, "VariantType", None), "name", None)
        if variant is None or variant_type != expected_variant:
            raise OpcUaControlSchemaError(
                f"{name} value type is {variant_type}; expected {expected_variant}"
            )
        value = variant.Value
        if name in (REQUEST_BROWSE_NAME, HEARTBEAT_BROWSE_NAME, FRAME_BROWSE_NAME, PAYLOAD_FRAME_BROWSE_NAME):
            expected_len = {REQUEST_BROWSE_NAME: REQUEST_WORDS,
                            HEARTBEAT_BROWSE_NAME: 4, FRAME_BROWSE_NAME: FRAME_WORDS,
                            PAYLOAD_FRAME_BROWSE_NAME: PAYLOAD_INFERENCE_RESULT_WORDS}[name]
            if not isinstance(value, (list, tuple)) or len(value) != expected_len:
                raise OpcUaControlSchemaError(f"{name} must contain exactly {expected_len} WORDs")
            if any(type(word) is not int or not 0 <= word <= _UINT16_MAX for word in value):
                raise OpcUaControlSchemaError(f"{name} contains a non-WORD value")
        elif name in (COMMIT_BROWSE_NAME, STOP_BROWSE_NAME):
            if type(value) is not int or not 0 <= value <= _UINT32_MAX:
                raise OpcUaControlSchemaError(f"{name} must be a UDINT")
        elif name == SIGNATURE_BROWSE_NAME and not isinstance(value, str):
            raise OpcUaControlSchemaError("InterfaceSignature must be a String")
        return value

    def read_payload_observation(self) -> tuple[Sequence[int], int | None]:
        """Read the raw inference and optional offset in one server request."""
        self._require_connected()
        offset_node = self._nodes.get(PAYLOAD_OFFSET_BROWSE_NAME)
        if offset_node is None:
            return self.read_value(PAYLOAD_FRAME_BROWSE_NAME, "UInt16"), None
        try:
            frame_data, offset_data = self._client.read_attributes(
                [self._nodes[PAYLOAD_FRAME_BROWSE_NAME], offset_node]
            )
        except Exception as exc:
            raise OpcUaControlError("OPC UA payload observation read failed") from exc
        words = self._decode_data_value(PAYLOAD_FRAME_BROWSE_NAME, "UInt16", frame_data)
        try:
            offset_mg = self._decode_data_value(PAYLOAD_OFFSET_BROWSE_NAME, "Int32", offset_data)
        except OpcUaControlError as exc:
            _log_cleanup_failure("optional payload offset read", exc)
            offset_mg = None
        if type(offset_mg) is not int or not PAYLOAD_OFFSET_MIN_MG <= offset_mg <= PAYLOAD_OFFSET_MAX_MG:
            offset_mg = None
        return words, offset_mg

    def write_payload_offset(self, offset_mg: int) -> None:
        self._require_connected()
        if PAYLOAD_OFFSET_BROWSE_NAME not in self._nodes:
            raise OpcUaControlError("This PLC project does not expose the payload offset")
        if type(offset_mg) is not int or not PAYLOAD_OFFSET_MIN_MG <= offset_mg <= PAYLOAD_OFFSET_MAX_MG:
            raise ValueError("Payload offset must be between -2147483.648 and 2147483.647 g")
        self._write_value(PAYLOAD_OFFSET_BROWSE_NAME, offset_mg, "Int32")
        if self.read_value(PAYLOAD_OFFSET_BROWSE_NAME, "Int32") != offset_mg:
            raise OpcUaControlError("PLC payload offset readback did not match")

    def read_frame(self) -> OpcUaControlFrame:
        self._require_connected()
        request_started_s = self._clock()
        signature = self.read_value(SIGNATURE_BROWSE_NAME, "String")
        if signature != INTERFACE_SIGNATURE:
            raise OpcUaControlSchemaError("OPC UA control interface signature changed")
        # The server may sample at any point in this RPC; its age must not
        # become younger by the time spent waiting for the response.
        retry_started_s = self._clock()
        for attempt in range(3):
            read_started_s = self._clock()
            raw = self.read_value(FRAME_BROWSE_NAME, "UInt16")
            try:
                frame = self._tracker.observe(raw, observed_monotonic_s=read_started_s)
                try:
                    total_ms = (self._clock() - request_started_s) * 1000
                    if total_ms >= 100:
                        _LOGGER.warning(
                            "OPC UA slow control read generation=%s total_ms=%.1f frame_read_ms=%.1f gateway_age_ms=%s retries=%d",
                            frame.generation, total_ms, (self._clock() - read_started_s) * 1000,
                            frame.gateway_age_ms, attempt,
                        )
                except Exception:
                    pass  # Diagnostics must not change control behavior.
                return frame
            except OpcUaControlFrameBusyError:
                # Read-only seqlock retry; never replay a mailbox write or
                # stamp an invalid frame as fresh. Leave time for heartbeat.
                if attempt == 2 or self._clock() - retry_started_s >= 0.100:
                    raise
        raise AssertionError("Frame read retry must return or raise")

    def read_commit_id(self) -> int:
        """Read the current commit edge without exposing arbitrary PLC symbols."""
        value = self.read_value(COMMIT_BROWSE_NAME, "UInt32")
        if type(value) is not int or not 0 <= value <= _UINT32_MAX:
            raise OpcUaControlSchemaError("CommitId must be a UDINT")
        return value

    def write_request(self, words: Sequence[int], commit_id: int) -> None:
        self._require_connected()
        if self._uncertain:
            raise OpcUaControlUncertainError(
                "A previous UA write has an uncertain outcome; reconnect before sending work"
            )
        if type(commit_id) is not int or not 1 <= commit_id <= _UINT32_MAX:
            raise ValueError("CommitId must be a nonzero UDINT")
        request = tuple(words)
        if len(request) != REQUEST_WORDS or request[4:6] != (
            (commit_id >> 16) & 0xFFFF, commit_id & 0xFFFF
        ):
            raise ValueError("CommitId must equal the request ID in the complete Request array")
        if decode_control_request(request) is False:
            raise ValueError("Request is not a valid frozen control frame")
        if self._nodes is not None and COMMIT_BROWSE_NAME in self._nodes and self.read_commit_id() == commit_id:
            raise ValueError("CommitId must change numerically to create a new PLC edge")
        try:
            self._write_value(REQUEST_BROWSE_NAME, request, "UInt16")
            self._write_value(COMMIT_BROWSE_NAME, commit_id, "UInt32")
        except Exception:
            self._uncertain = True
            raise

    def write_heartbeat(self, words: Sequence[int]) -> None:
        self._require_connected()
        if self._uncertain:
            raise OpcUaControlUncertainError("Control session is uncertain; heartbeat stopped")
        values = tuple(words)
        if len(values) != 4 or any(type(word) is not int or not 0 <= word <= _UINT16_MAX for word in values):
            raise ValueError("Heartbeat must contain exactly four WORDs")
        try:
            self._write_value(HEARTBEAT_BROWSE_NAME, values, "UInt16")
        except Exception:
            self._uncertain = True
            raise

    def write_stop_id(self, stop_id: int) -> None:
        """Send one changed nonzero best-effort STOP pulse without a mailbox commit."""
        self._require_connected()
        if self._stop_write_attempted:
            raise OpcUaControlUncertainError("Best-effort StopId pulse was already attempted once")
        if type(stop_id) is not int or not 1 <= stop_id <= _UINT32_MAX or stop_id == self._last_stop_id:
            raise ValueError("Priority StopId must be a changed nonzero UDINT")
        self._stop_write_attempted = True
        try:
            self._write_value(STOP_BROWSE_NAME, stop_id, "UInt32")
        except Exception:
            self._uncertain = True
            raise
        self._last_stop_id = stop_id

    def pulse_best_effort_stop(self) -> int:
        """Read the exposed ID, then make one changed StopId pulse with no result claim."""
        self._require_connected()
        if self._stop_write_attempted:
            raise OpcUaControlUncertainError("Best-effort StopId pulse was already attempted once")
        current = self.read_value(STOP_BROWSE_NAME, "UInt32")
        stop_id = (current + 1) & _UINT32_MAX
        if stop_id == 0:
            stop_id = 1
        self.write_stop_id(stop_id)
        return stop_id

    def _write_value(self, name: str, value, variant_name: str) -> None:
        self._require_connected()
        if name not in _READ_WRITE and name != PAYLOAD_OFFSET_BROWSE_NAME:
            raise OpcUaControlSchemaError("Write is restricted to configured control GVL inputs")
        variant_type = getattr(self._ua.VariantType, variant_name)
        variant = self._ua.Variant(list(value) if isinstance(value, tuple) else value, variant_type)
        status = self._nodes[name].write_value(variant)
        if status is not None:
            _status_good(status, name)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        was_attempted = self._connect_attempted
        self._connect_attempted = False
        self._connected = False
        self._nodes = None
        self._tracker.reset()
        if was_attempted and self._client is not None:
            try:
                self._client.disconnect()
            except (OSError, RuntimeError) as exc:
                _log_cleanup_failure("client disconnect", exc)
        if self._had_connection_generation:
            global _CONNECTION_GENERATION
            with _CONNECTION_GENERATION_LOCK:
                if _CONNECTION_GENERATION < _UINT32_MAX:
                    _CONNECTION_GENERATION += 1
                    self._connection_generation = _CONNECTION_GENERATION
            self._had_connection_generation = False


def decode_control_request(source: Sequence[int]) -> bool:
    """Return whether a serialized request obeys framing, CRC and reserved rules."""
    if len(source) != REQUEST_WORDS:
        return False
    if any(type(word) is not int or not 0 <= word <= _UINT16_MAX for word in source):
        return False
    if source[0:2] != (REQUEST_MAGIC, INTERFACE_VERSION):
        return False
    if source[24:28] != (0, 0, 0, 0) or source[30:32] != (0, 0):
        return False
    if _u32(source, 2) == 0 or _u32(source, 4) == 0:
        return False
    if source[6] not in range(1, OP_PAYLOAD_TAG + 1) or source[7] & ~0x0007:
        return False
    if source[6] == OP_PAYLOAD_TAG:
        if source[7] or any(source[20:24]):
            return False
        try:
            validate_payload_tag_words(tuple(source[8:20]))
        except ValueError:
            return False
    return _u32(source, 28) == _crc32_words(source)


@dataclass
class _PendingRequest:
    session_id: int
    request_id: int
    operation: int
    axis_mask: int
    firmware_command: int
    deadline_s: float
    wait_terminal: bool
    purpose: str
    submitted_generation: int
    preceding_firmware_sequence: int | None = None
    submitted_monotonic_s: float | None = None
    firmware_sequence: int | None = None
    acknowledged_axis_mask: int | None = None
    acknowledged: bool = False
    ack_logged: bool = False


@dataclass(frozen=True)
class _HomeConfigEntry:
    masks: tuple[int, int, int, int]
    axis: int
    sequence: int
    session: int
    received_s: float


class OpcUaControlService:
    """Synchronous service surface matching the Direct panel worker contract."""

    def __init__(
        self,
        client: OpcUaControlClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        session_id_factory: Callable[[], int] | None = None,
    ) -> None:
        self.client = client
        self._clock = clock
        self._sleep = sleeper
        self._session_id_factory = session_id_factory or (lambda: secrets.randbelow(_UINT32_MAX) + 1)
        self._client_generation = client.connection_generation
        self._session_id: int | None = None
        self._request_id = 0
        self._heartbeat_counter = 0
        self._last_heartbeat_s: float | None = None
        self._armed = False
        self._owns_session = False
        self._busy = False
        self._command_status = "idle"
        self._pipeline_health = "unknown"
        self._preserve_cycle_terminal_masks = False
        self._pending: _PendingRequest | None = None
        self._last_motion_identity: DirectPsocMotionIdentity | None = None
        self._identity_ticket: tuple[int, int, int, int, int, int] | None = None
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._teach_hold_required = False
        self._damaged_do_channels = DEFAULT_DAMAGED_DO_CHANNELS
        self._home_config_by_axis: dict[int, _HomeConfigEntry] = {}
        self._last_home_config: _HomeConfigEntry | None = None
        self._snapshot: DirectPsocSnapshot | None = None
        self._last_frame: OpcUaControlFrame | None = None
        self._payload_boot: int | None = None
        self._payload_tag_identity: tuple[int, int, int] | None = None
        self._payload_motion_sequence: int | None = None
        self._payload_baseline_generation: int | None = None
        self._payload_last_observed_generation: int | None = None
        self._stop_id = 0
        self._interrupt_check: Callable[[], bool] | None = None
        self._wait_frame_observer: Callable[
            [DirectPsocSnapshot, OpcUaControlFrame], None
        ] | None = None
        self._wait_frame_observer_generation: int | None = None
        self.calibration_compatible = False
        self.calibration = DEFAULT_DIRECT_CALIBRATION

    @property
    def enabled(self) -> bool:
        self._sync_client_generation()
        return self._armed and self._owns_session and self.client.connected

    @property
    def owns_control_session(self) -> bool:
        """Return whether this live UA generation still reports the exact owner."""
        self._sync_client_generation()
        generation = self.client.connection_generation
        session_id = self._session_id
        frame = self._last_frame
        return (
            self.client.connected
            and generation is not None
            and self._client_generation == generation
            and self._owns_session
            and type(session_id) is int
            and 1 <= session_id <= _UINT32_MAX
            and frame is not None
            and frame.owner_session == session_id
        )

    @property
    def owned_control_session_id(self) -> int | None:
        """Return the exact PLC owner id only while this connection still owns it."""
        if not self.owns_control_session:
            return None
        return self._session_id

    @property
    def busy(self) -> bool:
        self._sync_client_generation()
        return self._busy

    @property
    def command_status(self) -> str:
        self._sync_client_generation()
        return self._command_status

    @property
    def active_motion_identity(self) -> DirectPsocMotionIdentity | None:
        self._sync_client_generation()
        return self._last_motion_identity

    @property
    def enabled_mask(self) -> int:
        self._sync_client_generation()
        return self._enabled_mask

    @property
    def enable_known_mask(self) -> int:
        self._sync_client_generation()
        return self._enable_known_mask

    @property
    def referenced_axis_mask(self) -> int:
        self._sync_client_generation()
        return self._referenced_axis_mask

    @property
    def teach_hold_required(self) -> bool:
        self._sync_client_generation()
        return self._teach_hold_required

    @property
    def snapshot(self) -> DirectPsocSnapshot | None:
        self._sync_client_generation()
        return self._snapshot

    @property
    def control_frame(self) -> OpcUaControlFrame | None:
        """Immutable source frame; read only by the owning communication worker."""
        self._sync_client_generation()
        return self._last_frame

    @property
    def home_config_masks(self) -> tuple[int, int, int, int] | None:
        entry = self._current_home_config()
        return None if entry is None else entry.masks

    @property
    def home_config_axis(self) -> int | None:
        entry = self._current_home_config()
        return None if entry is None else entry.axis

    @property
    def home_config_sequence(self) -> int | None:
        entry = self._current_home_config()
        return None if entry is None else entry.sequence

    @property
    def home_config_session(self) -> int | None:
        entry = self._current_home_config()
        return None if entry is None else entry.session

    def home_config_for_axis(self, axis: int):
        if type(axis) is not int or not 0 <= axis < 3:
            return None
        entry = self._home_config_by_axis.get(axis)
        if entry is None or not self.client.connected:
            return None
        age_ms = (self._clock() - entry.received_s) * 1000.0
        if not math.isfinite(age_ms) or age_ms < 0 or age_ms >= HOME_CONFIG_MAX_AGE_MS - 1000:
            self._home_config_by_axis.pop(axis, None)
            return None
        if entry.session != self.client.connection_generation:
            return None
        return entry.masks, entry.axis, entry.sequence, entry.session

    def _current_home_config(self):
        entry = self._last_home_config
        if entry is None or not self.client.connected:
            return None
        age_ms = (self._clock() - entry.received_s) * 1000.0
        if not math.isfinite(age_ms) or age_ms < 0 or age_ms >= HOME_CONFIG_MAX_AGE_MS:
            return None
        return entry

    def restore_teach_hold_required(self, required: bool) -> None:
        if type(required) is not bool:
            raise ValueError("teach_hold_required must be bool")
        if required:
            self._teach_hold_required = True

    def set_interrupt_check(self, callback: Callable[[], bool] | None) -> None:
        """Install a nonblocking check for queued STOP/disconnect work."""
        if callback is not None and not callable(callback):
            raise TypeError("interrupt check must be callable or None")
        self._interrupt_check = callback

    def set_wait_frame_observer(
        self,
        callback: Callable[[DirectPsocSnapshot, OpcUaControlFrame], None] | None,
    ) -> None:
        """Observe new frames accepted inside synchronous waits.

        Periodic ``poll()`` snapshots remain the worker's responsibility. The
        observer exists so the UI can receive the same newly accepted frames
        while this service is waiting for an OPC UA acknowledgement or result.
        Repeated control-frame generations are not re-stamped or re-published.
        """
        if callback is not None and not callable(callback):
            raise TypeError("wait frame observer must be callable or None")
        self._wait_frame_observer = callback
        self._wait_frame_observer_generation = (
            self._last_frame.generation if self._last_frame is not None else None
        )

    def _notify_wait_frame_observer(self, frame: OpcUaControlFrame) -> None:
        observer = self._wait_frame_observer
        if observer is None or frame.generation == self._wait_frame_observer_generation:
            return
        snapshot = self._snapshot
        if (
            snapshot is None
            or self._last_frame is not frame
            or tuple(snapshot.words) != frame.raw_words
            or snapshot.received_monotonic_s
            != (
                frame.raw_received_monotonic_s
                if frame.raw_received_monotonic_s is not None
                else frame.outer_changed_monotonic_s
            )
        ):
            return
        self._wait_frame_observer_generation = frame.generation
        observer(snapshot, frame)

    def _check_interrupted(self) -> None:
        callback = self._interrupt_check
        if callback is not None and callback():
            raise OpcUaControlInterruptedError(
                "Control wait yielded to queued STOP or disconnect work"
            )

    def set_damaged_do_channels(self, channels: Iterable[int]) -> None:
        if self._armed or self._busy or self._owns_session:
            raise DirectPsocSafetyError(
                "Disarm and finish pending OPC UA control work before changing damaged DO channels"
            )
        self._damaged_do_channels = normalize_damaged_do_channels(channels)

    def poll(self) -> DirectPsocSnapshot:
        self._sync_client_generation()
        self._require_client()
        self._heartbeat_if_due()
        try:
            frame = self.client.read_frame()
        except Exception:
            self._mark_transport_uncertain()
            raise
        self._accept_frame(frame)
        assert self._snapshot is not None
        if self._snapshot.payload_inference_supported:
            # The control-frame RPC may have used the heartbeat interval.
            # Renew the confirmed owner before the optional payload RPC.
            self._heartbeat_if_due()
            offset_mg = None
            try:
                read_observation = getattr(self.client, "read_payload_observation", None)
                if read_observation is None:
                    words = self.client.read_value(PAYLOAD_FRAME_BROWSE_NAME, "UInt16")
                else:
                    words, offset_mg = read_observation()
                result = decode_payload_inference_words(words)
            except OpcUaControlError as exc:
                _log_cleanup_failure("optional payload frame read", exc)
                result = None
            if result is not None and result.producer_boot:
                if self._payload_boot not in (None, result.producer_boot):
                    self._payload_tag_identity = None
                    self._payload_motion_sequence = None
                    self._payload_last_observed_generation = None
                self._payload_boot = result.producer_boot
                previous_generation = self._payload_last_observed_generation
                if result.generation and (
                    previous_generation is None
                    or _generation_is_newer(result.generation, previous_generation)
                ):
                    self._payload_last_observed_generation = result.generation
            if result is not None and (
                self._payload_tag_identity != (result.tag_revision, result.session_id, result.trial_id)
                or self._payload_motion_sequence != result.motion_sequence
                or (
                    self._payload_baseline_generation is not None
                    and not _generation_is_newer(result.generation, self._payload_baseline_generation)
                )
            ):
                result = None
            self._snapshot = replace(self._snapshot, payload_inference=result, payload_offset_mg=offset_mg)
        return self._snapshot

    def write_payload_offset(self, offset_mg: int) -> None:
        self._require_client()
        if self._armed or self._busy or self._pending is not None:
            raise DirectPsocBusyError("Disable Studio controls before changing the payload offset")
        self._heartbeat_if_due()
        self.client.write_payload_offset(offset_mg)

    def close(self) -> None:
        """Stop/release through the correlated mailbox before closing the UA link."""
        self.set_interrupt_check(None)
        self.set_wait_frame_observer(None)
        if not self.client.connected:
            self.client.close()
            self._clear_session("disconnected")
            return
        try:
            if self._owns_session and self._session_id is not None:
                if self._busy or self._pending is not None:
                    stop = self._send_request(
                        OP_STOP,
                        axis_mask=0x0007,
                        rpm=(0, 0, 0),
                        acceleration=0,
                        timeout_ms=int(_STOP_WAIT_TIMEOUT_S * 1000),
                        wait_terminal=True,
                        purpose="shutdown STOP",
                        action_timeout_s=_STOP_WAIT_TIMEOUT_S,
                    )
                    self._wait_for_terminal(stop, timeout_s=_STOP_WAIT_TIMEOUT_S)
                self.disarm()
        except (OpcUaControlError, OSError, RuntimeError, ValueError) as exc:
            _log_cleanup_failure("service close", exc)
            self._best_effort_stop_unknown()
        finally:
            self.client.close()
            self._clear_session("disconnected")

    def arm(self) -> None:
        self._require_client()
        if self._armed:
            raise DirectPsocSafetyError("OPC UA control session is already armed")
        if self._busy or self._pending is not None:
            raise DirectPsocBusyError("Wait for the current OPC UA control command before arming")
        if self._owns_session:
            if not self.owns_control_session:
                self._owns_session = False
                self._armed = False
                self._command_status = "uncertain"
                raise DirectPsocSafetyError("Cannot arm after the OPC UA control-session owner was lost")
            snapshot = self._require_idle_snapshot(owner_session=self._session_id)
            if not self.owns_control_session:
                raise DirectPsocSafetyError("Cannot arm without a fresh exact OPC UA control-session owner")
        elif self._session_id is not None:
            raise DirectPsocSafetyError("Cannot arm after the OPC UA control-session owner was lost")
        else:
            snapshot = self._require_idle_snapshot()
            self._acquire_session(snapshot=snapshot)
        if self._last_frame is not None and self._last_frame.armed:
            raise DirectPsocSafetyError("PLC already reports armed controls; refusing another Arm request")
        arm = self._send_request(OP_ARM, axis_mask=0)
        frame = self._wait_for_terminal(arm, timeout_s=_DEFAULT_ACK_TIMEOUT_S)
        if not frame.armed:
            self._fail_closed("PLC acknowledged arm without reporting armed controls")
        self._armed = True
        self._command_status = "armed"

    def disarm(self) -> None:
        if not self.client.connected:
            self._clear_session("disconnected")
            return
        if not self._owns_session or self._session_id is None:
            self._armed = False
            return
        if self._pending is not None or self._busy:
            stop = self._send_request(
                OP_STOP,
                axis_mask=0x0007,
                rpm=(0, 0, 0),
                acceleration=0,
                timeout_ms=int(_STOP_WAIT_TIMEOUT_S * 1000),
                wait_terminal=True,
                purpose="disarm STOP",
                action_timeout_s=_STOP_WAIT_TIMEOUT_S,
            )
            self._wait_for_terminal(stop, timeout_s=_STOP_WAIT_TIMEOUT_S)
        if self._armed:
            disarm = self._send_request(OP_DISARM)
            frame = self._wait_for_terminal(disarm, timeout_s=_DEFAULT_ACK_TIMEOUT_S)
            if frame.armed:
                self._fail_closed("PLC acknowledged disarm but still reports armed controls")
        release = self._send_request(OP_RELEASE)
        self._wait_for_terminal(release, timeout_s=_DEFAULT_ACK_TIMEOUT_S, release=True)
        self._clear_session("disarmed")

    def submit(
        self,
        command: str,
        axis: int = 0,
        step_counts: int = 100,
        speed_rpm: int = 10,
        acceleration: int = 10,
        timeout_ms: int | None = None,
        *,
        axis_mask: int | None = None,
    ) -> int:
        normalized = command.strip().lower() if isinstance(command, str) else ""
        if normalized == "stop":
            if self.client.uncertain or not self.owns_control_session:
                self._best_effort_stop_unknown()
                raise OpcUaControlUncertainError(
                    "Best-effort STOP pulse sent; outcome is unknown because correlated control is unavailable"
                )
            if self._session_id is None:
                raise DirectPsocSafetyError("Current OPC UA control session is unavailable")
            return self._submit_motion(
                OP_STOP, 0x0007, rpm=(0, 0, 0), acceleration=0,
                timeout_ms=int(_STOP_WAIT_TIMEOUT_S * 1000),
                wait_terminal=True,
                require_armed=False,
            )
        if normalized == "read_home_config":
            axis = self._validate_axis(axis)
            if self._armed:
                self._require_armed()
            else:
                self._require_client()
                if self._busy or self._pending is not None:
                    raise DirectPsocBusyError("Wait for the current OPC UA control command before reading Home Config")
                if self._owns_session:
                    if not self.owns_control_session:
                        raise DirectPsocSafetyError(
                            "Home Config requires the current exact OPC UA control-session owner"
                        )
                    self._require_idle_snapshot(owner_session=self._session_id)
                elif self._session_id is not None:
                    raise DirectPsocSafetyError(
                        "Home Config cannot continue after the OPC UA control-session owner was lost"
                    )
                else:
                    snapshot = self._require_idle_snapshot()
                    self._require_motion_ready(1 << axis)
                    self._acquire_session(snapshot=snapshot)
            self._require_motion_ready(1 << axis)
            self._home_config_by_axis.pop(axis, None)
            self._last_home_config = None
            return self._submit_motion(
                OP_READ_HOME_CONFIG, 1 << axis, rpm=max(1, speed_rpm),
                acceleration=0, wait_terminal=False, require_armed=False,
                timeout_ms=int(timeout_ms or _DEFAULT_ACK_TIMEOUT_S * 1000),
                home_config_axis=axis,
            )
        self._require_armed()
        if normalized == "enable":
            mask = axis_mask if axis_mask is not None else 1 << self._validate_axis(axis)
            self._validate_axis_mask(mask)
            self._require_motion_ready(mask)
            return self._submit_motion(OP_ENABLE, mask, rpm=speed_rpm, acceleration=acceleration)
        if normalized == "disable":
            mask = axis_mask if axis_mask is not None else 1 << self._validate_axis(axis)
            self._validate_axis_mask(mask)
            self._require_motion_ready(mask, require_stopped=True)
            self._teach_hold_required = True
            return self._submit_motion(OP_DISABLE, mask, rpm=speed_rpm, acceleration=acceleration)
        if normalized in ("jog_plus", "jog_minus"):
            axis = self._validate_axis(axis)
            self._validate_motion_parameters(speed_rpm, acceleration)
            if type(step_counts) is not int or step_counts <= 0:
                raise ValueError("Jog step must be a positive signed encoder-count distance")
            max_step = 1000 if not self._referenced_axis_mask & (1 << axis) else (1 << 31) - 1
            if step_counts > max_step:
                raise ValueError(f"Jog step must be 1..{max_step} encoder counts")
            if self._teach_hold_required:
                raise DirectPsocSafetyError("Jog is blocked while the Teach hold is required")
            # V1 does not expose the PLC's retained J1/J2 coupling setting, so
            # preflight both axes before any J1 jog that may be widened by PLC.
            readiness_mask = 0x0003 if axis == 0 else 1 << axis
            self._require_motion_ready(readiness_mask, require_enabled=True)
            delta = step_counts if normalized == "jog_plus" else -step_counts
            return self._submit_motion(
                OP_JOG, 1 << axis, targets=(delta, 0, 0), rpm=speed_rpm,
                acceleration=acceleration, timeout_ms=timeout_ms or 8000,
            )
        if normalized == "home":
            axis = self._validate_axis(axis)
            self._require_motion_ready(1 << axis)
            return self._submit_motion(
                OP_HOME, 1 << axis, rpm=speed_rpm, acceleration=acceleration,
                timeout_ms=timeout_ms or HOME_OFFSET_TIMEOUT_MS,
            )
        if normalized == "home_offset":
            axis = self._validate_axis(axis)
            if self._teach_hold_required:
                raise DirectPsocSafetyError("Home is blocked while the Teach hold is required")
            self._require_home_config(axis)
            if type(step_counts) is not int:
                raise ValueError("Home offset target must be an absolute signed encoder count")
            if not -(1 << 31) <= step_counts <= (1 << 31) - 1:
                raise ValueError("Home offset target must fit a signed 32-bit count")
            self._validate_motion_parameters(speed_rpm, acceleration)
            targets = [0, 0, 0]
            targets[axis] = step_counts
            return self._submit_motion(
                OP_HOME_OFFSET, 1 << axis, targets=tuple(targets), rpm=speed_rpm,
                acceleration=acceleration, timeout_ms=timeout_ms or HOME_OFFSET_TIMEOUT_MS,
            )
        raise ValueError(
            "Command must be enable, disable, jog_plus, jog_minus, stop, home, "
            "read_home_config, or home_offset"
        )

    def move_counts(
        self,
        axis_mask: int,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int,
    ) -> int:
        self._require_armed()
        axis_mask, targets = DirectPsocService._validate_move_counts_request(
            axis_mask, targets3, rpm, accel, timeout_ms
        )
        snapshot = self._require_motion_ready(axis_mask, require_enabled=True)
        axis_rpm = (rpm, rpm, rpm)
        if axis_mask.bit_count() >= 2:
            # Match Direct's nominal time planner; retain the selected mask and
            # make no synchronized-arrival claim about PLC/drive execution.
            axis_rpm, _moving_mask, _estimates = plan_coordinated_speeds(
                snapshot.actual_counts,
                targets,
                axis_mask,
                rpm,
                self.calibration.motor_counts_rev,
            )
        sequence = self._submit_motion(
            OP_MOVE_J, axis_mask, targets=targets, rpm=axis_rpm,
            acceleration=accel, timeout_ms=timeout_ms,
        )
        if axis_mask == 4 and self._payload_tag_identity is not None and self._payload_motion_sequence is None:
            self._payload_motion_sequence = sequence
        return sequence

    def home_offset_all(
        self,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int = HOME_OFFSET_TIMEOUT_MS,
    ) -> int:
        self._require_armed()
        axis_mask, targets = DirectPsocService._validate_move_counts_request(
            0x0007, targets3, rpm, accel, timeout_ms
        )
        if self._teach_hold_required:
            raise DirectPsocSafetyError("Home is blocked while the Teach hold is required")
        self._require_motion_ready(axis_mask)
        for axis in range(3):
            self._require_home_config(axis)
        return self._submit_motion(
            OP_HOME_OFFSET, axis_mask, targets=targets, rpm=(rpm, rpm, rpm),
            acceleration=accel, timeout_ms=timeout_ms,
        )

    def home_offset_cycle(
        self,
        axis_mask: int,
        targets3: Sequence[int],
        rpm: int,
        accel: int,
        timeout_ms: int = HOME_OFFSET_TIMEOUT_MS,
    ) -> int:
        """Run one PLC-owned Home + Offset + selected-axis HOLD cycle.

        timeout_ms bounds each PLC stage: pre-HOLD, each selected-axis config
        read, Home/Offset and post-HOLD. The bounded outer wait includes all
        stages plus publication time, up to ten minutes.

        The PLC owns home-config validation, homing limits, feedback ages and
        the pre/post HOLD sequence. The client only requires a recent
        supported-map receipt and the exact armed lease before submitting the
        single OP_HOME_OFFSET_CYCLE request.
        """
        self._require_armed()
        if self._busy or self._pending is not None:
            raise DirectPsocBusyError(
                "Wait for the current OPC UA control command before starting Home + Offset"
            )
        frame = self._last_frame
        if (
            frame is None
            or self._session_id is None
            or frame.owner_session != self._session_id
            or not frame.armed
            or not self.owns_control_session
        ):
            raise DirectPsocSafetyError(
                "Home + Offset Cycle requires the exact current armed OPC UA control owner"
            )
        self._require_current_control_frame()
        axis_mask, targets = DirectPsocService._validate_move_counts_request(
            axis_mask, targets3, rpm, accel, timeout_ms
        )
        return self._submit_motion(
            OP_HOME_OFFSET_CYCLE,
            axis_mask,
            targets=targets,
            rpm=(rpm, rpm, rpm),
            acceleration=accel,
            timeout_ms=timeout_ms,
            wait_terminal=True,
        )

    def write_do(self, channel: int, value: bool | int) -> None:
        if type(channel) is not int or not 0 <= channel < 4 or not (
            type(value) is bool or type(value) is int and value in (0, 1)
        ):
            raise ValueError("DO requires a physical channel offset 0..3 and a bool or 0/1 value")
        if channel + 1 in self._damaged_do_channels:
            raise DirectPsocSafetyError(f"DO{channel + 1} is disabled because the channel is marked damaged")
        self._require_armed_io()
        self._require_do_relay_sync()
        frame = self._submit_io(OP_DO, channel=channel, value=int(bool(value)))
        bit = 1 << channel
        expected = bool(frame.raw_words[5] & bit)
        if expected != bool(value):
            raise OpcUaControlError("DO terminal result did not match its raw output mirror")

    def write_do_group(self, channels: Sequence[int], value: bool | int) -> None:
        channel_tuple, enabled = DirectPsocService._validate_do_group(
            channels, value, damaged_do_channels=self._damaged_do_channels
        )
        self._require_armed_io()
        snapshot = self._require_do_relay_sync()
        assert self._snapshot is not None
        if not snapshot.input_word_fresh(81, self._clock()):
            raise DirectPsocSafetyError("Masked DO capability must be fresh before a group write")
        if not snapshot.gateway_status & DO_GROUP_MASKED_WRITE_CAPABILITY:
            raise DirectPsocSafetyError("PSoC does not advertise the masked DO group capability")
        mask = sum(1 << channel for channel in channel_tuple)
        frame = self._submit_io(OP_DO_GROUP, do_group_mask=mask, value=int(enabled))
        output_bits = frame.raw_words[5]
        if (output_bits & mask) != (mask if enabled else 0):
            raise OpcUaControlError("DO group terminal result did not match its raw output mirror")

    def write_ao(self, channel: int, value: int) -> None:
        if type(channel) is not int or not 0 <= channel < 4 or type(value) is not int:
            raise ValueError("AO requires channel 0..3 and an integer output value")
        low, high = (0, 10_000) if channel < 2 else (4_000, 20_000)
        if not low <= value <= high:
            raise ValueError(f"AO{channel} output must be {low}..{high}")
        self._require_armed_io()
        frame = self._submit_io(OP_AO, channel=channel, value=value)
        if frame.ao_commands[channel] != value:
            raise OpcUaControlError("AO terminal result did not match the command mirror")

    def reset_fault(self) -> int:
        self._require_client()
        if self._armed:
            raise DirectPsocSafetyError("Disarm the OPC UA control service before resetting a fault")
        if self._busy:
            raise DirectPsocBusyError("Wait for the current control command before resetting a fault")
        snapshot = self._require_fresh_snapshot()
        if snapshot.motion_state != MOTION_FAULT or snapshot.motion_fault == 0:
            raise DirectPsocSafetyError("Reset fault requires motion state FAULT with nonzero fault bits")
        if not self._owns_session:
            # Reset is a session-owned PLC action even though it does not arm motion.
            self._acquire_session()
        return self._submit_motion(
            OP_RESET_FAULT, 0x0007, rpm=(1, 1, 1), acceleration=0,
            wait_terminal=False, require_armed=False,
        )

    def _acquire_session(self, *, snapshot: DirectPsocSnapshot | None = None) -> None:
        if self._owns_session:
            return
        self._require_client()
        try:
            frame = self._last_frame if snapshot is not None else self.client.read_frame()
        except Exception:
            self._mark_transport_uncertain()
            raise
        if frame is None:
            raise DirectPsocSafetyError("Acquire requires a fresh validated OPC UA control frame")
        if frame.owner_session != 0:
            raise DirectPsocBusyError("Another OPC UA control session already owns the PLC")
        if snapshot is None and not self._snapshot_from_frame(frame).required_motion_data_fresh(self._clock()):
            raise DirectPsocSafetyError("Acquire requires fresh supported-map feedback")
        try:
            commit_before = self.client.read_commit_id()
        except Exception:
            self._mark_transport_uncertain()
            raise
        baseline_generation = frame.generation
        deadline = self._clock() + _DEFAULT_ACK_TIMEOUT_S
        while self._clock() < deadline:
            self._check_interrupted()
            try:
                fresh = self.client.read_frame()
            except Exception:
                self._mark_transport_uncertain()
                raise
            if fresh.generation != baseline_generation:
                if fresh.owner_session != 0:
                    raise DirectPsocBusyError("Another OPC UA control session acquired the PLC")
                try:
                    commit_after = self.client.read_commit_id()
                except Exception:
                    self._mark_transport_uncertain()
                    raise
                if commit_after != commit_before:
                    raise DirectPsocBusyError("CommitId changed while checking the PLC acquisition edge")
                frame = fresh
                break
            self._sleep(_POLL_INTERVAL_S)
        else:
            raise OpcUaControlError("Timed out waiting for a new PLC frame before acquire")
        if self._snapshot_from_frame(frame).required_motion_data_fresh(self._clock()) is False:
            raise DirectPsocSafetyError("Acquire requires fresh supported-map feedback")
        self._accept_frame(frame)
        self._notify_wait_frame_observer(frame)
        self._session_id = self._new_session_id()
        # CommitId is an edge detector across sessions as well as within one.
        # Start at the first nonzero numeric value that differs from its current value.
        first_request_id = (commit_before + 1) & _UINT32_MAX
        if first_request_id == 0:
            first_request_id = 1
        self._request_id = first_request_id - 1
        self._heartbeat_counter = 0
        acquire = self._send_request(OP_ACQUIRE, session_id=self._session_id)
        self._wait_for_terminal(acquire, timeout_s=_DEFAULT_ACK_TIMEOUT_S, release=True)
        self._owns_session = True
        self._heartbeat(force=True)

    def _submit_io(self, operation: int, **fields) -> OpcUaControlFrame:
        self._require_armed()
        pending = self._send_request(
            operation,
            wait_terminal=True,
            action_timeout_s=_DEFAULT_IO_TIMEOUT_S,
            **fields,
        )
        frame = self._wait_for_terminal(pending, timeout_s=_DEFAULT_IO_TIMEOUT_S)
        return frame

    def write_payload_tag(self, words: Sequence[int]) -> int:
        """Submit one tag and wait for the PLC to confirm the PSoC readback."""
        snapshot = self._snapshot
        if (
            snapshot is None
            or not snapshot.payload_inference_supported
            or not snapshot.input_word_fresh(81, self._clock())
        ):
            raise DirectPsocSafetyError("The CODESYS payload estimate contract is unavailable")
        tag = validate_payload_tag_words(tuple(words))
        inference = bool(tag[7] & PAYLOAD_TAG_INFERENCE_FLAG)
        if inference:
            self._payload_tag_identity = None
            self._payload_motion_sequence = None
            self._heartbeat_if_due()
            baseline = decode_payload_inference_words(
                self.client.read_value(PAYLOAD_FRAME_BROWSE_NAME, "UInt16")
            )
            if baseline is None or baseline.producer_boot == 0:
                raise DirectPsocSafetyError("CODESYS payload result baseline is unavailable")
            if self._payload_boot != baseline.producer_boot:
                self._payload_last_observed_generation = None
            self._payload_boot = baseline.producer_boot
            previous_generation = self._payload_last_observed_generation
            # The gateway publishes zero for an idle/cleared payload image.
            # With no prior observation, there is no counter to compare yet.
            self._payload_baseline_generation = (
                previous_generation
                if previous_generation is not None and (
                    not baseline.generation
                    or not _generation_is_newer(baseline.generation, previous_generation)
                )
                else (baseline.generation or None)
            )
        frame = self._submit_io(OP_PAYLOAD_TAG, payload_tag=tag)
        revision = frame.acknowledged_firmware_command
        self._payload_motion_sequence = None
        if inference:
            self._payload_tag_identity = (revision, _u32(tag, 2), _u32(tag, 4))
        else:
            self._payload_tag_identity = None
        return revision

    def _submit_motion(
        self,
        operation: int,
        axis_mask: int,
        *,
        targets: Sequence[int] = (0, 0, 0),
        rpm: int | Sequence[int] = (0, 0, 0),
        acceleration: int = 0,
        timeout_ms: int = 8000,
        wait_terminal: bool = False,
        require_armed: bool = True,
        home_config_axis: int = 0,
    ) -> int:
        if require_armed:
            self._require_armed()
        else:
            self._require_client()
        self._validate_axis_mask(axis_mask)
        if type(rpm) is int:
            rpm_values = (rpm, rpm, rpm)
        else:
            rpm_values = tuple(rpm)
        if len(rpm_values) != 3:
            raise ValueError("Motion requires three RPM values")
        if any(type(value) is not int or not 0 <= value <= 3000 for value in rpm_values):
            raise ValueError("Motion RPM values must be 0..3000")
        if type(acceleration) is not int or not 0 <= acceleration <= 255:
            raise ValueError("Motion acceleration must be 0..255")
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 600_000:
            raise ValueError("Motion timeout must be 1..600000 ms")
        target_values = tuple(targets)
        if len(target_values) != 3:
            raise ValueError("Motion requires three target count values")
        outer_timeout_ms = timeout_ms
        if operation == OP_HOME_OFFSET_CYCLE:
            outer_timeout_ms = min(
                600_000, (axis_mask.bit_count() + 3) * timeout_ms + 1_000,
            )
        expected_timeout = max(_DEFAULT_ACK_TIMEOUT_S, outer_timeout_ms / 1000.0 + 2.0)
        pending = self._send_request(
            operation,
            axis_mask=axis_mask,
            targets=target_values,
            rpm=rpm_values,
            acceleration=acceleration,
            timeout_ms=timeout_ms,
            home_config_axis=home_config_axis,
            wait_terminal=wait_terminal,
            action_timeout_s=expected_timeout,
        )
        if wait_terminal:
            self._wait_for_terminal(pending, timeout_s=expected_timeout)
        else:
            self._wait_for_ack(pending, timeout_s=expected_timeout)
        if pending.firmware_command and pending.firmware_sequence is None:
            raise OpcUaControlError("PLC acknowledged the request before assigning its final firmware sequence")
        return pending.firmware_sequence or 0

    def _send_request(
        self,
        operation: int,
        *,
        session_id: int | None = None,
        axis_mask: int = 0,
        targets: Sequence[int] = (0, 0, 0),
        rpm: Sequence[int] = (0, 0, 0),
        acceleration: int = 0,
        timeout_ms: int = 0,
        channel: int = 0,
        value: int = 0,
        do_group_mask: int = 0,
        home_config_axis: int = 0,
        payload_tag: Sequence[int] | None = None,
        wait_terminal: bool = False,
        purpose: str | None = None,
        action_timeout_s: float = _DEFAULT_ACK_TIMEOUT_S,
    ) -> _PendingRequest:
        self._require_client()
        if self.client.uncertain:
            self._fail_closed("UA session is uncertain after a write failure")
        if operation != OP_ACQUIRE and not self.owns_control_session:
            raise DirectPsocSafetyError("Acquire an OPC UA control session before sending commands")
        if self._busy and operation != OP_STOP:
            raise DirectPsocBusyError("Wait for the correlated OPC UA command result; only STOP can preempt it")
        if self._request_id >= _UINT32_MAX:
            self._fail_closed("OPC UA request ID reached its wrap limit; start a new control session")
        self._request_id += 1
        active_session = session_id if session_id is not None else self._session_id
        if active_session is None:
            raise DirectPsocSafetyError("Control session ID is unavailable")
        words = encode_request(
            session_id=active_session,
            request_id=self._request_id,
            operation=operation,
            axis_mask=axis_mask,
            targets=targets,
            rpm=rpm,
            acceleration=acceleration,
            timeout_ms=timeout_ms,
            channel=channel,
            value=value,
            do_group_mask=do_group_mask,
            home_config_axis=home_config_axis,
            payload_tag=payload_tag,
        )
        previous_sequence = (
            self._snapshot.accepted_sequence if self._snapshot is not None else None
        )
        baseline_frame = self._last_frame
        baseline_generation = (
            baseline_frame.generation if baseline_frame is not None
            else self.client.read_frame().generation
        )
        try:
            self.client.write_request(words, self._request_id)
        except Exception:
            self._mark_write_uncertain()
            self._best_effort_stop_unknown()
            raise
        self._preserve_cycle_terminal_masks = False
        firmware_command = FW_COMMAND_BY_OPERATION.get(operation, 0)
        pending = _PendingRequest(
            active_session,
            self._request_id,
            operation,
            axis_mask,
            firmware_command,
            self._clock() + action_timeout_s,
            wait_terminal,
            purpose or f"operation {operation}",
            submitted_generation=baseline_generation,
            preceding_firmware_sequence=previous_sequence if operation == OP_STOP else None,
            submitted_monotonic_s=self._clock(),
        )
        if operation == OP_STOP:
            self._home_config_by_axis.clear()
            self._last_home_config = None
            self._last_motion_identity = None
            self._identity_ticket = None
            self._payload_tag_identity = None
            self._payload_motion_sequence = None
        self._pending = pending
        self._busy = True
        self._command_status = "pending"
        if operation == OP_HOME_OFFSET_CYCLE:
            try:
                baseline_diagnostics = (
                    self._home_offset_cycle_feedback_diagnostics(
                        baseline_frame,
                        phase="request_baseline",
                        observed_at_s=pending.submitted_monotonic_s,
                    )
                    if baseline_frame is not None
                    else " observed_control_frame[phase=request_baseline unavailable]"
                )
                _LOGGER.info(
                    "OPC UA Home + Offset Cycle submitted session=%d request=%d operation=%d "
                    "mask=0x%04X targets=%s rpm=%s acceleration=%d timeout_ms=%d "
                    "connection_generation=%d%s",
                    pending.session_id,
                    pending.request_id,
                    pending.operation,
                    axis_mask,
                    tuple(targets),
                    tuple(rpm),
                    acceleration,
                    timeout_ms,
                    self.client.connection_generation,
                    baseline_diagnostics,
                )
            except Exception:
                # Diagnostics must never strand a request after the mailbox write.
                pass
        return pending

    def _wait_for_ack(self, pending: _PendingRequest, *, timeout_s: float) -> OpcUaControlFrame:
        deadline = self._clock() + timeout_s
        while self._clock() < deadline:
            self._check_interrupted()
            self._heartbeat_if_due()
            try:
                frame = self.client.read_frame()
            except Exception:
                self._mark_transport_uncertain()
                raise
            self._accept_frame(frame)
            self._notify_wait_frame_observer(frame)
            if pending.acknowledged and (
                pending.firmware_command == 0 or pending.firmware_sequence is not None
            ):
                # PLC mailbox acceptance can assign a sequence before the PSoC
                # accepts it. The count runner requires that downstream identity
                # when consuming this action result. Keep streaming frames and
                # yielding to STOP until it is observed; this is not a DONE wait.
                if pending.operation != OP_MOVE_J or (
                    self._last_motion_identity
                    == DirectPsocMotionIdentity(
                        pending.firmware_sequence,
                        pending.firmware_command,
                        pending.acknowledged_axis_mask,
                        self.client.connection_generation,
                    )
                ):
                    return frame
            self._sleep(_POLL_INTERVAL_S)
        self._timeout_request(pending)
        raise OpcUaControlError(f"Timed out waiting for {pending.purpose} acknowledgement")

    def _wait_for_terminal(
        self,
        pending: _PendingRequest,
        *,
        timeout_s: float,
        release: bool = False,
    ) -> OpcUaControlFrame:
        deadline = self._clock() + timeout_s
        while self._clock() < deadline:
            self._check_interrupted()
            self._heartbeat_if_due()
            try:
                frame = self.client.read_frame()
            except Exception:
                self._mark_transport_uncertain()
                raise
            self._accept_frame(frame, releasing=release and pending.operation == OP_RELEASE)
            self._notify_wait_frame_observer(frame)
            if self._pending is None and pending.acknowledged:
                if self._last_frame is None:
                    raise OpcUaControlError("Terminal control frame disappeared")
                return self._last_frame
            self._sleep(_POLL_INTERVAL_S)
        self._timeout_request(pending)
        raise OpcUaControlError(f"Timed out waiting for terminal {pending.purpose} result")

    def _accept_frame(self, frame: OpcUaControlFrame, *, releasing: bool = False) -> None:
        self._sync_client_generation()
        previous = self._last_frame
        self._last_frame = frame
        self._snapshot = self._snapshot_from_frame(frame)
        if self._owns_session and self._session_id is not None:
            if frame.owner_session != self._session_id and not (releasing and frame.owner_session == 0):
                heartbeat_age_ms = (
                    None if self._last_heartbeat_s is None
                    else round((self._clock() - self._last_heartbeat_s) * 1000)
                )
                _LOGGER.warning(
                    "OPC UA control owner lost expected=%s observed=%s generation=%s "
                    "last_successful_heartbeat_write_age_ms=%s plc_result=%s plc_reason=%s "
                    "gateway_age_ms=%s",
                    self._session_id, frame.owner_session, frame.generation,
                    heartbeat_age_ms, frame.result, frame.reason, frame.gateway_age_ms,
                )
                self._owns_session = False
                self._fail_closed("PLC no longer reports this client as the exact control-session owner")
        elif (
            self._session_id is not None
            and self._pending is not None
            and self._pending.operation == OP_ACQUIRE
            and frame.owner_session not in (0, self._session_id)
        ):
            self._fail_closed("Another OPC UA session owns the PLC control lease")

        self._update_pipeline_health(frame)

        if frame.teach_hold_required:
            self._teach_hold_required = True
        if self._pending is not None:
            pending = self._pending
            is_matching_ack = (
                frame.acknowledged_request_id == pending.request_id
                and frame.acknowledged_operation == pending.operation
            )
            if is_matching_ack:
                if not _generation_is_newer(frame.generation, pending.submitted_generation):
                    self._fail_closed("Acknowledgement frame did not advance past the submitted request")
                expected_owner = pending.session_id
                owner_ok = frame.owner_session == expected_owner or (
                    releasing and pending.operation == OP_RELEASE and frame.owner_session == 0
                ) or (
                    # An acquire receipt may precede the PLC arbiter grant.
                    # Zero owner is allowed only while waiting, never at DONE.
                    pending.operation == OP_ACQUIRE
                    and frame.result == RESULT_ACCEPTED
                    and frame.owner_session == 0
                )
                if not owner_ok:
                    self._fail_closed("Acknowledgement owner does not match the request session")
                ack_mask = frame.acknowledged_axis_mask
                jog_coupling_expansion = (
                    pending.operation == OP_JOG
                    and pending.axis_mask == 0x0001
                    and ack_mask == 0x0003
                )
                if jog_coupling_expansion:
                    self._require_effective_j1_jog_axes_ready()
                if ack_mask != pending.axis_mask and not jog_coupling_expansion:
                    self._fail_closed("Acknowledgement axis mask does not match the exact request")
                if pending.acknowledged_axis_mask is not None and ack_mask != pending.acknowledged_axis_mask:
                    self._fail_closed("Acknowledged selected-axis mask changed for one request")
                pending.acknowledged_axis_mask = ack_mask
                unsupported_operation = (
                    pending.operation == OP_HOME_OFFSET_CYCLE and frame.reason == 9
                )
                unsupported_cycle = (
                    unsupported_operation
                    and frame.result == RESULT_REJECTED
                    and frame.acknowledged_firmware_command == 0
                    and frame.acknowledged_final_sequence == 0
                )
                if unsupported_operation and not unsupported_cycle:
                    self._fail_closed(
                        "Unsupported Home + Offset Cycle response did not use the clean v72 rejection shape"
                    )
                payload_revision_ack = (
                    pending.operation == OP_PAYLOAD_TAG
                    and frame.result == RESULT_SUCCEEDED
                    and frame.acknowledged_firmware_command != 0
                )
                if pending.operation == OP_PAYLOAD_TAG and frame.result == RESULT_SUCCEEDED and not payload_revision_ack:
                    self._fail_closed("Payload tag success did not confirm a wire revision")
                if (
                    frame.acknowledged_firmware_command != pending.firmware_command
                    and not unsupported_cycle and not payload_revision_ack
                ):
                    self._fail_closed("Acknowledgement firmware command does not match the exact request")
                sequence = frame.acknowledged_final_sequence
                if sequence:
                    if pending.firmware_command == 0:
                        self._fail_closed("Non-motion request unexpectedly acknowledged a firmware sequence")
                    if pending.firmware_sequence is not None and sequence != pending.firmware_sequence:
                        self._fail_closed("Acknowledged final firmware sequence changed for one request")
                    if pending.operation == OP_STOP and sequence == pending.preceding_firmware_sequence:
                        self._fail_closed("STOP did not receive a newly assigned firmware sequence")
                    pending.firmware_sequence = sequence
                    self._identity_ticket = (
                        pending.session_id,
                        pending.request_id,
                        pending.operation,
                        ack_mask,
                        pending.firmware_command,
                        sequence,
                    )
                    self._last_motion_identity = None
                    self._update_motion_identity(frame)
                pending.acknowledged = frame.result != RESULT_IDLE
                if frame.result in (RESULT_REJECTED, RESULT_FAILED):
                    self._pending = None
                    self._busy = False
                    self._command_status = "fault" if frame.reason == 8 else "rejected"
                    # A terminal frame is current PLC state. In particular, a
                    # timeout may have closed the watchdog lease and invalidated
                    # the command-confirmed drive mask before this rejection.
                    self._armed = frame.armed and self._armed
                    self._enabled_mask = frame.enabled_mask
                    self._enable_known_mask = frame.enable_known_mask
                    if self._pipeline_health != "healthy":
                        self._clear_feedback_state_cache()
                    self._raise_terminal_reason(frame, pending)
                if frame.result == RESULT_SUCCEEDED:
                    if frame.reason != 0:
                        self._fail_closed("Terminal success carried a nonzero reason code")
                    if pending.firmware_command and not pending.firmware_sequence:
                        self._fail_closed("Terminal command has no assigned final firmware sequence")
                    self._complete_pending(pending, frame)
                elif frame.result == RESULT_ACCEPTED:
                    self._command_status = "executing" if pending.firmware_sequence else "accepted"
                    if not pending.ack_logged and (
                        pending.firmware_command == 0 or pending.firmware_sequence is not None
                    ):
                        _LOGGER.info(
                            "OPC UA command accepted session=%d request=%d operation=%d "
                            "mask=0x%04X expected_cmd=%d firmware_seq=%d "
                            "raw_accepted_seq=%d raw_state=%d raw_fault=%d "
                            "raw_active_cmd=%d controller_seq=%d",
                            pending.session_id,
                            pending.request_id,
                            pending.operation,
                            pending.acknowledged_axis_mask or pending.axis_mask,
                            pending.firmware_command,
                            pending.firmware_sequence or 0,
                            frame.raw_words[96],
                            frame.raw_words[97],
                            frame.raw_words[98],
                            frame.raw_words[113],
                            frame.firmware_command_sequence,
                        )
                        pending.ack_logged = True
                    if not pending.wait_terminal and pending.purpose.startswith("submit"):
                        pass
                elif frame.result == RESULT_IDLE and pending.acknowledged:
                    # A previous terminal echo may be followed by idle only after
                    # the caller has consumed it; this request has not matched.
                    pass
        elif previous is not None and frame.owner_session == previous.owner_session:
            pass

        self._update_motion_identity(frame)
        if (
            self._owns_session
            and frame.owner_session == self._session_id
            and self._pending is None
        ):
            # Read state can only be adopted after exact correlated enable/home DONE.
            if self._armed and not frame.armed:
                _LOGGER.warning(
                    "OPC UA control disarmed by PLC owner=%s generation=%s plc_result=%s "
                    "plc_reason=%s gateway_age_ms=%s enabled_mask=0x%04X known_mask=0x%04X",
                    frame.owner_session, frame.generation, frame.result, frame.reason,
                    frame.gateway_age_ms, frame.enabled_mask, frame.enable_known_mask,
                )
            self._armed = frame.armed and self._armed

    def _complete_pending(self, pending: _PendingRequest, frame: OpcUaControlFrame) -> None:
        if pending.firmware_command and pending.firmware_sequence is None:
            self._fail_closed("Correlated terminal frame has no final firmware identity")
        if pending.firmware_command:
            sequence = pending.firmware_sequence
            if (
                sequence is None
                or sequence == 0
                or frame.acknowledged_final_sequence != sequence
                or frame.firmware_command_sequence != sequence
                or frame.raw_words[96] != sequence
            ):
                self._fail_closed("Terminal frame does not match the final firmware sequence")
        snapshot = self._snapshot
        state_granting_operations = {OP_ENABLE, OP_HOME, OP_HOME_OFFSET, OP_JOG, OP_MOVE_J}
        if pending.operation in state_granting_operations:
            actual_mask = pending.acknowledged_axis_mask
            if actual_mask is None:
                actual_mask = pending.axis_mask
            try:
                self._require_motion_ready(actual_mask)
            except DirectPsocSafetyError as exc:
                self._clear_feedback_state_cache()
                self._fail_closed(
                    "Correlated terminal action lacks fresh supported-map selected-axis feedback: "
                    f"{exc}; session={pending.session_id} request={pending.request_id} "
                    f"operation={pending.operation} mask=0x{actual_mask:04X} "
                    f"expected_cmd={pending.firmware_command} "
                    f"firmware_seq={pending.firmware_sequence or 0} "
                    f"map_version={snapshot.map_version if snapshot is not None else 'unknown'}"
                )
        elif pending.operation == OP_READ_HOME_CONFIG:
            try:
                # Home Config only requires a fresh map/register receipt; it
                # does not acquire a new encoder or stopped-axis requirement.
                self._require_fresh_snapshot()
            except DirectPsocSafetyError as exc:
                self._clear_feedback_state_cache()
                self._fail_closed(
                    "Correlated Home Config terminal lacks a fresh supported-map register receipt: "
                    f"{exc}; session={pending.session_id} request={pending.request_id} "
                    f"operation={pending.operation} mask=0x{pending.axis_mask:04X} "
                    f"expected_cmd={pending.firmware_command} "
                    f"firmware_seq={pending.firmware_sequence or 0} "
                    f"map_version={snapshot.map_version if snapshot is not None else 'unknown'}"
                )
        elif pending.operation == OP_HOME_OFFSET_CYCLE:
            try:
                self._require_current_control_frame()
            except DirectPsocSafetyError as exc:
                self._clear_feedback_state_cache()
                self._fail_closed(
                    "Correlated Home + Offset Cycle terminal lacks a fresh current control frame: "
                    f"{exc}; session={pending.session_id} request={pending.request_id} "
                    f"operation={pending.operation} mask=0x{pending.axis_mask:04X} "
                    f"expected_cmd={pending.firmware_command} "
                    f"firmware_seq={pending.firmware_sequence or 0} "
                    f"map_version={snapshot.map_version if snapshot is not None else 'unknown'}"
                )
            actual_mask = pending.acknowledged_axis_mask or pending.axis_mask
            if (
                frame.enabled_mask & actual_mask != actual_mask
                or frame.enable_known_mask & actual_mask != actual_mask
            ):
                self._fail_closed(
                    "Home + Offset Cycle DONE did not confirm the requested post-HOLD axes"
                )
        if pending.operation == OP_STOP:
            now = self._clock()
            if (
                snapshot is None
                or not snapshot.required_motion_data_fresh(now)
                or snapshot.motion_state != MOTION_DONE
                or snapshot.active_command != CMD_STOP
                or snapshot.motion_fault != 0
                or pending.firmware_sequence == pending.preceding_firmware_sequence
                or any(
                    not snapshot.axis_status_fresh(axis, now) or snapshot.axis_status[axis] != 1
                    for axis in range(3)
                )
            ):
                self._fail_closed("STOP terminal lacks fresh correlated firmware and stopped-axis feedback")
            self._enabled_mask = frame.enabled_mask
            self._enable_known_mask = frame.enable_known_mask
        if pending.firmware_command:
            self._referenced_axis_mask = frame.referenced_axis_mask
        if pending.operation == OP_HOME_OFFSET:
            # Home invalidates PLC enable confirmation; only Enable DONE may grant it again.
            self._enabled_mask &= frame.enabled_mask
            self._enable_known_mask &= frame.enable_known_mask
        elif pending.operation == OP_HOME_OFFSET_CYCLE:
            # The PLC's correlated final OP_ENABLE DONE is the only state grant
            # for the compound cycle; intermediate pre-HOLD/config/home states
            # never alter the cached enable/reference state here.
            self._enabled_mask = frame.enabled_mask
            self._enable_known_mask = frame.enable_known_mask
            self._teach_hold_required = frame.teach_hold_required
        actual_mask = pending.acknowledged_axis_mask
        if actual_mask is None:
            actual_mask = pending.axis_mask
        if pending.operation == OP_ENABLE:
            self._enabled_mask |= actual_mask
            self._enable_known_mask |= actual_mask
            if actual_mask == 0x0007:
                self._teach_hold_required = False
        elif pending.operation == OP_DISABLE:
            self._enabled_mask &= ~actual_mask
            self._enable_known_mask |= actual_mask
            self._teach_hold_required = True
        elif pending.operation == OP_RESET_FAULT:
            self._enabled_mask = 0
            self._enable_known_mask = 0
        elif pending.operation == OP_READ_HOME_CONFIG:
            axis = pending.axis_mask.bit_length() - 1
            if frame.home_config_axis != axis or frame.home_config_sequence != pending.firmware_sequence:
                self._fail_closed("Home Config terminal frame does not match its axis and firmware sequence")
            entry = _HomeConfigEntry(
                frame.home_config_masks,
                axis,
                pending.firmware_sequence or 0,
                self.client.connection_generation or 0,
                frame.outer_changed_monotonic_s,
            )
            self._home_config_by_axis[axis] = entry
            self._last_home_config = entry
        elif pending.operation == OP_ARM:
            if not frame.armed:
                self._fail_closed("PLC terminal arm frame is not armed")
            self._armed = True
        elif pending.operation == OP_DISARM:
            if frame.armed:
                self._fail_closed("PLC terminal disarm frame remains armed")
            self._armed = False
        elif pending.operation == OP_RELEASE:
            self._armed = False
            self._owns_session = False
        elif pending.operation == OP_ACQUIRE:
            self._owns_session = True
        if pending.operation == OP_HOME_OFFSET_CYCLE:
            # A current correlated PLC DONE is authoritative even if its
            # telemetry-age words are stale; PLC validation owns that decision.
            self._preserve_cycle_terminal_masks = True
        elif self._pipeline_health != "healthy":
            self._clear_feedback_state_cache()
        self._pending = None
        self._busy = False
        self._command_status = "done"
        if pending.operation == OP_HOME_OFFSET_CYCLE:
            try:
                self._log_home_offset_cycle_terminal(
                    frame, pending, outcome="success",
                )
            except Exception:
                # A terminal diagnostic cannot change a correlated DONE result.
                pass

    def _update_pipeline_health(self, frame: OpcUaControlFrame) -> None:
        snapshot = self._snapshot
        now = self._clock()
        if (
            snapshot is None
            or not snapshot.map_version_sampled
            or snapshot.map_version not in DIRECT_SUPPORTED_MAP_VERSIONS
        ):
            state = "telemetry_unavailable"
        elif (
            frame.gateway_age_ms is not None
            and frame.gateway_age_ms >= FEEDBACK_MAX_AGE_MS
        ):
            # Keep the integer PLC age authoritative at the strict freshness
            # boundary; float subtraction can otherwise round 700 ms down.
            state = "telemetry_stale"
        else:
            state = (
                "healthy"
                if snapshot.required_motion_data_fresh(now)
                else "telemetry_stale"
            )
        changed = self._record_pipeline_health(state, phase="psoc_to_plc", frame=frame)
        if self._pending is not None or self._busy:
            return
        if state in ("telemetry_unavailable", "telemetry_stale"):
            # Keep revoking stale aggregate state while idle even if the health
            # state was first observed during a pending operation.
            if not self._preserve_cycle_terminal_masks:
                self._clear_feedback_state_cache()
            self._command_status = state
        elif changed and self._command_status in ("telemetry_unavailable", "telemetry_stale"):
            # Recovery restores health only. It cannot grant state or complete
            # a command that was not correlated to this healthy sample.
            self._command_status = "idle"

    def _record_pipeline_health(
        self,
        state: str,
        *,
        phase: str,
        frame: OpcUaControlFrame | None = None,
    ) -> bool:
        previous = self._pipeline_health
        if previous == state:
            return False
        self._pipeline_health = state
        raw_map_version = frame.raw_words[80] if frame is not None else None
        gateway_age = frame.gateway_age_ms if frame is not None else None
        pending = self._pending
        ticket = (
            f" session={pending.session_id} request={pending.request_id} "
            f"operation={pending.operation}"
            if pending is not None else ""
        )
        level = logging.INFO if state == "healthy" else logging.WARNING
        _LOGGER.log(
            level,
            "OPC UA pipeline health phase=%s state=%s previous=%s "
            "map_version=%s gateway_age_ms=%s frame_generation=%s%s",
            phase,
            state,
            previous,
            raw_map_version,
            gateway_age,
            frame.generation if frame is not None else None,
            ticket,
        )
        return True

    def _clear_feedback_state_cache(self) -> None:
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._preserve_cycle_terminal_masks = False
        self._home_config_by_axis.clear()
        self._last_home_config = None

    def _update_motion_identity(self, frame: OpcUaControlFrame) -> None:
        ticket = self._identity_ticket
        if ticket is None:
            return
        session, request, operation, axis_mask, command, sequence = ticket
        if (
            frame.owner_session == session
            and frame.acknowledged_request_id == request
            and frame.acknowledged_operation == operation
            and frame.acknowledged_axis_mask == axis_mask
            and frame.acknowledged_firmware_command == command
            and frame.acknowledged_final_sequence == sequence
            and frame.firmware_command_sequence == sequence
            and frame.raw_words[96] == sequence
            and sequence != 0
        ):
            self._last_motion_identity = DirectPsocMotionIdentity(
                sequence, command, axis_mask, self.client.connection_generation
            )

    def _raise_terminal_reason(
        self, frame: OpcUaControlFrame, pending: _PendingRequest,
    ) -> None:
        reason = REASON_TEXT.get(frame.reason, f"unknown reason {frame.reason}")
        if pending.operation == OP_HOME_OFFSET_CYCLE and frame.reason == 9:
            reason = f"{reason}; CODESYS PLC v72 or later is required for Home + Offset Cycle"
        terminal_observed_at_s = None
        cycle_feedback = ""
        if pending.operation == OP_HOME_OFFSET_CYCLE:
            try:
                terminal_observed_at_s = self._clock()
                cycle_feedback = self._home_offset_cycle_feedback_diagnostics(
                    frame,
                    phase="terminal_rejection",
                    observed_at_s=terminal_observed_at_s,
                )
            except Exception:
                # Keep the rejection useful without retrying or logging diagnostics.
                cycle_feedback = (
                    " observed_control_frame[phase=terminal_rejection "
                    "diagnostics=unavailable]"
                )
        else:
            try:
                terminal_observed_at_s = self._clock()
            except Exception:
                pass
        submitted_at = pending.submitted_monotonic_s
        try:
            elapsed_ms = (
                (terminal_observed_at_s - submitted_at) * 1000.0
                if submitted_at is not None
                and terminal_observed_at_s is not None
                and terminal_observed_at_s >= submitted_at else None
            )
            elapsed_text = f"{elapsed_ms:.1f}" if elapsed_ms is not None else "unknown"
        except Exception:
            elapsed_text = "unknown"
        sequence = frame.acknowledged_final_sequence or pending.firmware_sequence or 0
        raw = frame.raw_words
        if pending.operation in (OP_ARM, OP_ENABLE):
            cycle_feedback = (
                f" recovery_frame[map={raw[80]} gateway_age_ms={frame.gateway_age_ms} "
                f"di=0x{raw[4]:04X} di_quality=0x{raw[71]:04X} di_age_ms={raw[90]} "
                f"gateway_flags=0x{raw[81]:04X} online_mask=0x{raw[99]:04X} "
                f"stop_ack=0x{raw[94]:04X} stop_failed=0x{raw[95]:04X}]"
            )
        try:
            _LOGGER.warning(
                "OPC UA command terminal rejection session=%d request=%d operation=%d "
                "mask=0x%04X elapsed_ms=%s expected_cmd=%d firmware_seq=%d result=%d reason=%d "
                "raw_accepted_seq=%d raw_state=%d raw_fault=%d raw_active_cmd=%d "
                "controller_seq=%d enabled_mask=0x%04X enable_known_mask=0x%04X "
                "referenced_mask=0x%04X armed=%s%s",
                pending.session_id,
                pending.request_id,
                pending.operation,
                pending.acknowledged_axis_mask or pending.axis_mask,
                elapsed_text,
                pending.firmware_command,
                sequence,
                frame.result,
                frame.reason,
                raw[96],
                raw[97],
                raw[98],
                raw[113],
                frame.firmware_command_sequence,
                frame.enabled_mask,
                frame.enable_known_mask,
                frame.referenced_axis_mask,
                frame.armed,
                cycle_feedback,
            )
        except Exception:
            # Logging failures must not replace the controller's rejection.
            pass
        raise OpcUaControlRejectedError(
            f"PLC rejected command: {reason} "
            f"[session={pending.session_id} request={pending.request_id} "
            f"operation={pending.operation} mask=0x{pending.acknowledged_axis_mask or pending.axis_mask:04X} "
            f"expected_cmd={pending.firmware_command} firmware_seq={sequence} "
            f"raw_accepted_seq={raw[96]} raw_state={raw[97]} raw_fault={raw[98]} "
            f"raw_active_cmd={raw[113]} controller_seq={frame.firmware_command_sequence} "
            f"enabled_mask=0x{frame.enabled_mask:04X} "
            f"enable_known_mask=0x{frame.enable_known_mask:04X} "
            f"referenced_mask=0x{frame.referenced_axis_mask:04X} armed={frame.armed} "
            f"elapsed_ms={elapsed_text}]"
            f"{cycle_feedback}",
            session_id=pending.session_id,
            request_id=pending.request_id,
            operation=pending.operation,
            axis_mask=pending.acknowledged_axis_mask or pending.axis_mask,
            expected_firmware_command=pending.firmware_command,
            firmware_sequence=sequence,
            result=frame.result,
            reason=frame.reason,
        )

    def _home_offset_cycle_feedback_diagnostics(
        self,
        frame: OpcUaControlFrame,
        *,
        phase: str,
        observed_at_s: float | None = None,
    ) -> str:
        now = self._clock() if observed_at_s is None else observed_at_s
        snapshot = self._snapshot_from_frame(frame)
        host_receipt_age_ms = (
            snapshot.received_elapsed_ms(now) if snapshot is not None else None
        )
        host_age_text = (
            f"{host_receipt_age_ms:.1f}"
            if host_receipt_age_ms is not None and math.isfinite(host_receipt_age_ms)
            else "unknown"
        )
        control_frame_age_ms = now * 1000.0 - frame.outer_changed_monotonic_s * 1000.0
        control_frame_age_text = (
            f"{control_frame_age_ms:.1f}"
            if math.isfinite(control_frame_age_ms) and control_frame_age_ms >= 0.0
            else "unknown"
        )
        raw = frame.raw_words
        status_effective_age_ms = tuple(
            snapshot.effective_source_age_ms(91 + axis, now) for axis in range(3)
        )
        motion_fresh = tuple(snapshot.motion_fresh(axis, now) for axis in range(3))
        status_fresh = tuple(snapshot.axis_status_fresh(axis, now) for axis in range(3))
        def fmt_age(value: int | None) -> str:
            return "unknown" if value is None else str(value)

        def fmt_bool(value: bool) -> str:
            return str(bool(value)).lower()

        return (
            " observed_control_frame["
            f"phase={phase} generation={frame.generation} control_frame_age_ms={control_frame_age_text} "
            f"owner_session={frame.owner_session} ack_request={frame.acknowledged_request_id} "
            f"ack_operation={frame.acknowledged_operation} ack_result={frame.result} ack_reason={frame.reason} "
            f"ack_axis_mask=0x{frame.acknowledged_axis_mask:04X} "
            f"ack_firmware_command={frame.acknowledged_firmware_command} "
            f"ack_final_sequence={frame.acknowledged_final_sequence} "
            f"controller_sequence={frame.firmware_command_sequence} "
            f"raw_accepted_sequence={raw[96]} raw_state={raw[97]} raw_fault={raw[98]} raw_active_command={raw[113]} "
            f"map_version={raw[80]} map_sample_fresh={fmt_bool(snapshot.input_word_fresh(80, now))} "
            f"gateway_age_ms={frame.gateway_age_ms if frame.gateway_age_ms is not None else 'unknown'} "
            f"raw_ir58=0x{raw[58]:04X} "
            f"status_age_ms=({raw[91]},{raw[92]},{raw[93]}) "
            f"status_effective_age_ms=({','.join(fmt_age(age) for age in status_effective_age_ms)}) "
            f"status_values=({raw[106]},{raw[107]},{raw[108]}) "
            f"status_fresh=({','.join(fmt_bool(value) for value in status_fresh)}) "
            f"position_age_ms={raw[120]} position_effective_age_ms={fmt_age(snapshot.effective_source_age_ms(120, now))} "
            f"motion_fresh=({','.join(fmt_bool(value) for value in motion_fresh)}) "
            f"actual_counts=({snapshot.actual_counts[0]},{snapshot.actual_counts[1]},{snapshot.actual_counts[2]}) "
            f"motion_block_fresh={fmt_bool(snapshot.required_motion_data_fresh(now))} "
            f"online_mask=0x{raw[99]:04X} host_receipt_age_ms={host_age_text} "
            "plc_internal_position_feedback_age_ms=unavailable plc_internal_home_phase=unavailable]"
        )

    def _log_home_offset_cycle_terminal(
        self,
        frame: OpcUaControlFrame,
        pending: _PendingRequest,
        *,
        outcome: str,
    ) -> None:
        submitted_at = pending.submitted_monotonic_s
        now = self._clock()
        elapsed_ms = (
            (now - submitted_at) * 1000.0
            if submitted_at is not None and now >= submitted_at else None
        )
        elapsed_text = f"{elapsed_ms:.1f}" if elapsed_ms is not None else "unknown"
        diagnostics = self._home_offset_cycle_feedback_diagnostics(
            frame, phase=f"terminal_{outcome}", observed_at_s=now,
        )
        _LOGGER.log(
            logging.INFO if outcome == "success" else logging.WARNING,
            "OPC UA Home + Offset Cycle terminal outcome=%s elapsed_ms=%s "
            "session=%d request=%d operation=%d mask=0x%04X expected_cmd=%d "
            "firmware_seq=%d connection_generation=%d%s",
            outcome,
            elapsed_text,
            pending.session_id,
            pending.request_id,
            pending.operation,
            pending.acknowledged_axis_mask or pending.axis_mask,
            pending.firmware_command,
            pending.firmware_sequence or 0,
            self.client.connection_generation,
            diagnostics,
        )

    def _timeout_request(self, pending: _PendingRequest) -> None:
        if self._pending is pending:
            self._command_status = "uncertain"
            if (
                pending.operation != OP_STOP
                and self.client.connected
                and not self.client.uncertain
                and self._owns_session
            ):
                try:
                    stop = self._send_request(
                        OP_STOP,
                        axis_mask=0x0007,
                        rpm=(0, 0, 0),
                        acceleration=0,
                        timeout_ms=int(_STOP_WAIT_TIMEOUT_S * 1000),
                        wait_terminal=True,
                        purpose="timeout STOP",
                        action_timeout_s=_STOP_WAIT_TIMEOUT_S,
                    )
                    self._wait_for_terminal(stop, timeout_s=_STOP_WAIT_TIMEOUT_S)
                except OpcUaControlInterruptedError:
                    raise
                except (OpcUaControlError, OSError, RuntimeError, ValueError) as exc:
                    _log_cleanup_failure("timeout STOP", exc)
                    if self.client.uncertain or not self.client.connected:
                        self._best_effort_stop_unknown()
            elif self.client.uncertain or not self.client.connected or not self._owns_session:
                self._best_effort_stop_unknown()

    def _best_effort_stop_unknown(self) -> None:
        if not self.client.connected:
            self._command_status = "uncertain"
            return
        try:
            self._stop_id = self.client.pulse_best_effort_stop()
        except (OpcUaControlError, OSError, RuntimeError, ValueError) as exc:
            _log_cleanup_failure("best-effort STOP pulse", exc)
        self._command_status = "uncertain"
        self._armed = False
        self._owns_session = False
        self._preserve_cycle_terminal_masks = False
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._home_config_by_axis.clear()
        self._last_home_config = None
        # A StopId pulse has no acknowledgement and never clears a pending action.

    def _mark_write_uncertain(self) -> None:
        self._command_status = "uncertain"
        self._armed = False
        self._preserve_cycle_terminal_masks = False
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._home_config_by_axis.clear()
        self._last_home_config = None
        self._last_motion_identity = None
        self._identity_ticket = None
        self._busy = self._pending is not None or self._busy

    def _mark_transport_uncertain(self) -> None:
        self._record_pipeline_health("opcua_transport_uncertain", phase="opcua_transport")
        self._mark_write_uncertain()
        self.client._uncertain = True
        self._best_effort_stop_unknown()

    def _heartbeat_if_due(self, *, force: bool = False) -> None:
        if not self._owns_session or self._session_id is None or not self.client.connected:
            return
        now = self._clock()
        if force or self._last_heartbeat_s is None or now - self._last_heartbeat_s >= _HEARTBEAT_INTERVAL_S:
            self._heartbeat()

    def _heartbeat(self, *, force: bool = False) -> None:
        provisional_acquire_owner = bool(
            not self._owns_session
            and self._pending is not None
            and self._pending.operation == OP_ACQUIRE
            and self._last_frame is not None
            and self._last_frame.owner_session == self._pending.session_id
            and self._last_frame.acknowledged_request_id == self._pending.request_id
            and self._last_frame.acknowledged_operation == OP_ACQUIRE
        )
        if (not self._owns_session and not provisional_acquire_owner) or self._session_id is None:
            return
        if self._last_frame is None or self._last_frame.owner_session != self._session_id:
            self._fail_closed("Heartbeat requires a recently confirmed exact PLC owner session")
        if self._heartbeat_counter >= _UINT32_MAX:
            self._fail_closed("OPC UA heartbeat counter reached its wrap limit; reacquire a session")
        self._heartbeat_counter += 1
        words = [0] * 4
        _put_u32(words, 0, self._session_id)
        _put_u32(words, 2, self._heartbeat_counter)
        try:
            self.client.write_heartbeat(words)
        except Exception:
            self._mark_transport_uncertain()
            raise
        self._last_heartbeat_s = self._clock()

    def _new_session_id(self) -> int:
        for _ in range(64):
            value = self._session_id_factory()
            if type(value) is int and 1 <= value <= _UINT32_MAX and value != self._session_id:
                with _SESSION_ID_LOCK:
                    if value not in _ISSUED_SESSION_IDS:
                        _ISSUED_SESSION_IDS.add(value)
                        return value
        raise OpcUaControlError("Could not allocate a unique nonzero control session ID")

    def _sync_client_generation(self) -> None:
        generation = self.client.connection_generation
        if self._client_generation is None:
            self._client_generation = generation
            return
        if generation != self._client_generation:
            self._client_generation = generation
            self._session_id = None
            self._owns_session = False
            self._armed = False
            self._busy = False
            self._pending = None
            self._last_motion_identity = None
            self._identity_ticket = None
            self._enabled_mask = 0
            self._enable_known_mask = 0
            self._referenced_axis_mask = 0
            self._home_config_by_axis.clear()
            self._last_home_config = None
            self._snapshot = None
            self._last_frame = None
            self._payload_boot = None
            self._payload_tag_identity = None
            self._payload_motion_sequence = None
            self._wait_frame_observer_generation = None
            self._payload_baseline_generation = None
            self._payload_last_observed_generation = None
            self._pipeline_health = "unknown"
            self._command_status = "disconnected"

    def _clear_session(self, state: str) -> None:
        self._session_id = None
        self._owns_session = False
        self._armed = False
        self._busy = False
        self._pending = None
        self._last_heartbeat_s = None
        self._last_motion_identity = None
        self._identity_ticket = None
        self._enabled_mask = 0
        self._enable_known_mask = 0
        self._referenced_axis_mask = 0
        self._preserve_cycle_terminal_masks = False
        self._home_config_by_axis.clear()
        self._last_home_config = None
        self._snapshot = None
        self._last_frame = None
        self._payload_boot = None
        self._payload_tag_identity = None
        self._payload_motion_sequence = None
        self._payload_baseline_generation = None
        self._payload_last_observed_generation = None
        self._wait_frame_observer_generation = None
        self._pipeline_health = "unknown"
        self._command_status = state

    def _fail_closed(self, message: str) -> None:
        self._armed = False
        self._preserve_cycle_terminal_masks = False
        self._command_status = "uncertain"
        self._busy = self._pending is not None or self._busy
        self._referenced_axis_mask = 0
        self._home_config_by_axis.clear()
        self._last_home_config = None
        raise OpcUaControlUncertainError(message)

    def _require_client(self) -> None:
        if not self.client.connected:
            self._command_status = "disconnected"
            raise OpcUaControlError("OPC UA control client is disconnected")
        if self.client.uncertain:
            self._fail_closed("OPC UA write outcome is uncertain; reconnect before new commands")

    def _require_armed(self) -> None:
        self._require_client()
        if not self._owns_session or not self._session_id:
            raise DirectPsocSafetyError("Acquire an OPC UA control session before sending commands")
        if not self._armed:
            raise DirectPsocSafetyError("Arm the OPC UA control service before sending commands")

    def _require_armed_io(self) -> None:
        self._require_armed()
        if self._busy:
            raise DirectPsocBusyError("Output writes are blocked while a command is active")
        self._require_fresh_snapshot()

    def _require_idle_snapshot(self, *, owner_session: int = 0) -> DirectPsocSnapshot:
        snapshot = self.poll()
        frame = self._last_frame
        if frame is None or frame.owner_session != owner_session:
            if owner_session:
                raise DirectPsocSafetyError("Control action requires the exact current OPC UA session owner")
            raise DirectPsocSafetyError("Another OPC UA control session already owns the PLC")
        if not snapshot.required_motion_data_fresh(self._clock()):
            raise DirectPsocSafetyError("Control session requires fresh supported-map motion feedback")
        if snapshot.motion_fault or snapshot.motion_state == MOTION_FAULT:
            raise DirectPsocSafetyError("Arm is blocked by a PSoC motion fault")
        if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
            raise DirectPsocBusyError("Arm requires idle or completed motion state")
        return snapshot

    def _require_fresh_snapshot(self) -> DirectPsocSnapshot:
        snapshot = self._snapshot
        if snapshot is None or not snapshot.required_motion_data_fresh(self._clock()):
            raise DirectPsocSafetyError("Command requires a fresh 125-WORD supported-map snapshot")
        return snapshot

    def _require_current_control_frame(self) -> OpcUaControlFrame:
        """Validate the outer OPC UA receipt without aging PLC sensors locally."""
        frame = self._last_frame
        snapshot = self._snapshot
        session_id = self._session_id
        now = self._clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
            raise DirectPsocSafetyError("Home + Offset Cycle source clock is invalid")
        if (
            frame is None
            or snapshot is None
            or session_id is None
            or not isinstance(frame, OpcUaControlFrame)
            or len(frame.words) != FRAME_WORDS
            or type(frame.generation) is not int
            or frame.generation == 0
            or frame.generation & 1
            or frame.generation != _u32(frame.words, 2)
            or frame.generation != _u32(frame.words, 158)
            or tuple(snapshot.words) != frame.raw_words
        ):
            raise DirectPsocSafetyError(
                "Home + Offset Cycle requires a current consistent OPC UA control frame"
            )
        if snapshot.map_version not in DIRECT_SUPPORTED_MAP_VERSIONS:
            raise DirectPsocSafetyError(
                "Home + Offset Cycle requires a supported motion-map version"
            )
        outer_time = frame.outer_changed_monotonic_s
        if (
            type(outer_time) not in (int, float)
            or not math.isfinite(outer_time)
            or outer_time < 0
            or outer_time > now
        ):
            raise DirectPsocSafetyError("Home + Offset Cycle control-frame clock is invalid")
        outer_age_ms = (now - outer_time) * 1000.0
        if not math.isfinite(outer_age_ms) or outer_age_ms >= FEEDBACK_MAX_AGE_MS:
            raise DirectPsocSafetyError("Home + Offset Cycle requires a fresh OPC UA control frame")

        raw_time = frame.raw_received_monotonic_s
        gateway_age = frame.gateway_age_ms
        if gateway_age is None:
            if raw_time is not None:
                raise DirectPsocSafetyError("Home + Offset Cycle source clock is inconsistent")
        else:
            if (
                type(raw_time) not in (int, float)
                or not math.isfinite(raw_time)
                or raw_time < 0
                or raw_time > outer_time
            ):
                raise DirectPsocSafetyError("Home + Offset Cycle source clock is invalid")
            source_age_ms = (outer_time - raw_time) * 1000.0
            if (
                not math.isfinite(source_age_ms)
                or source_age_ms < 0
                or source_age_ms > 0xFFFE
                or abs(source_age_ms - gateway_age) > 1.0
            ):
                raise DirectPsocSafetyError("Home + Offset Cycle source clock is inconsistent")

        expected_snapshot_time = raw_time if raw_time is not None else outer_time
        if snapshot.received_monotonic_s != expected_snapshot_time:
            raise DirectPsocSafetyError(
                "Home + Offset Cycle control frame and source snapshot do not match"
            )
        if (
            not self._owns_session
            or frame.owner_session != session_id
            or not self.owns_control_session
        ):
            raise DirectPsocSafetyError(
                "Home + Offset Cycle requires the exact current OPC UA control owner"
            )
        if not self._armed or not frame.armed:
            raise DirectPsocSafetyError(
                "Home + Offset Cycle requires the current OPC UA owner to be armed"
            )
        return frame

    def _require_do_relay_sync(self) -> DirectPsocSnapshot:
        snapshot = self._require_fresh_snapshot()
        now = self._clock()
        if not snapshot.input_word_fresh(81, now):
            raise DirectPsocSafetyError(
                "LAN relay synchronization status IR81.7 is stale or unavailable"
            )
        if not snapshot.gateway_status & DO_RELAY_SYNC_READY:
            raise DirectPsocSafetyError(
                "LAN relay is not synchronized (IR81.7); DO command is blocked"
            )
        return snapshot

    def _require_motion_ready(
        self, axis_mask: int, *, require_enabled: bool = False, require_stopped: bool = False
    ) -> DirectPsocSnapshot:
        snapshot = self._require_fresh_snapshot()
        if snapshot.motion_fault or snapshot.motion_state == MOTION_FAULT:
            raise DirectPsocSafetyError("Command is blocked by a PSoC motion fault")
        if snapshot.motion_state not in (MOTION_IDLE, MOTION_DONE):
            raise DirectPsocBusyError("Command requires idle or completed motion state")
        now = self._clock()
        for axis in range(3):
            bit = 1 << axis
            if not axis_mask & bit:
                continue
            if not snapshot.motion_fresh(axis, now) or not snapshot.axis_status_fresh(axis, now):
                raise DirectPsocSafetyError(f"Axis {axis + 1} feedback/status is stale or unavailable")
            if not snapshot.online_mask & bit:
                raise DirectPsocSafetyError(f"Axis {axis + 1} is not reported online")
            if require_stopped and snapshot.axis_status[axis] != 1:
                raise DirectPsocSafetyError(f"Axis {axis + 1} is not stopped")
        if require_enabled and self._enabled_mask & axis_mask != axis_mask:
            raise DirectPsocSafetyError("Command requires correlated enable DONE for every selected axis")
        return snapshot

    def _require_effective_j1_jog_axes_ready(self) -> None:
        snapshot = self._snapshot
        now = self._clock()
        mask = 0x0003
        if (
            snapshot is None
            or not snapshot.required_motion_data_fresh(now)
            or self._enabled_mask & mask != mask
            or self._enable_known_mask & mask != mask
        ):
            self._fail_closed(
                "Effective J1 jog axes lack fresh motion feedback and correlated enable DONE"
            )
        for axis in (0, 1):
            if (
                not snapshot.motion_fresh(axis, now)
                or not snapshot.axis_status_fresh(axis, now)
                or not snapshot.online_mask & (1 << axis)
            ):
                self._fail_closed("Effective J1 jog axes are stale or offline")

    def _require_home_config(self, axis: int) -> None:
        cached = self.home_config_for_axis(axis)
        if cached is None:
            raise DirectPsocSafetyError(
                f"Home offset requires a matching fresh Home Config DONE for axis {axis + 1}"
            )
        masks, _config_axis, _sequence, _session = cached
        axis_bit = 1 << axis
        if not masks[1] & axis_bit:
            raise DirectPsocSafetyError(f"MKS axis {axis + 1} home configuration is not valid")
        if masks[3] & axis_bit:
            raise DirectPsocSafetyError(
                f"MKS axis {axis + 1} is configured for noLimit homing; limit-switch mode is required"
            )

    @staticmethod
    def _validate_axis(axis: int) -> int:
        if type(axis) is not int or not 0 <= axis < 3:
            raise ValueError("Axis must be 0, 1, or 2")
        return axis

    @staticmethod
    def _validate_axis_mask(mask: int) -> int:
        if type(mask) is not int or not 1 <= mask <= 0x0007:
            raise ValueError("Axis mask must select one or more axes in 0b001..0b111")
        return mask

    @staticmethod
    def _validate_motion_parameters(rpm: int, acceleration: int) -> None:
        DirectPsocService._validate_motion_parameters(rpm, acceleration)

    def _snapshot_from_frame(self, frame: OpcUaControlFrame) -> DirectPsocSnapshot:
        raw_time = frame.raw_received_monotonic_s
        input_times = (raw_time,) * 125
        outer_time = frame.outer_changed_monotonic_s
        ao_time = outer_time if frame.gateway_age_ms is not None else None
        return DirectPsocSnapshot(
            words=frame.raw_words,
            ao_commands=frame.ao_commands,
            received_monotonic_s=raw_time if raw_time is not None else outer_time,
            fc04_elapsed_ms=None,
            fc03_elapsed_ms=None,
            ao_commands_fresh=ao_time is not None,
            input_word_received_monotonic_s=input_times,
            ao_commands_received_monotonic_s=ao_time,
            safety_fc04_elapsed_ms=None,
            safety_received_monotonic_s=raw_time,
            payload_inference_transport_available=bool(
                getattr(self.client, "payload_inference_available", False)
            ),
            payload_offset_expected=bool(getattr(self.client, "payload_offset_expected", False)),
        )


__all__ = [
    "FRAME_WORDS",
    "GVL_BROWSE_NAME",
    "INTERFACE_SIGNATURE",
    "OP_ACQUIRE",
    "OP_AO",
    "OP_ARM",
    "OP_DISABLE",
    "OP_DISARM",
    "OP_DO",
    "OP_DO_GROUP",
    "OP_ENABLE",
    "OP_HOME",
    "OP_HOME_OFFSET",
    "OP_HOME_OFFSET_CYCLE",
    "OP_JOG",
    "OP_MOVE_J",
    "OP_PAYLOAD_TAG",
    "OP_READ_HOME_CONFIG",
    "OP_RELEASE",
    "OP_RESET_FAULT",
    "OP_STOP",
    "REQUEST_WORDS",
    "RESULT_ACCEPTED",
    "RESULT_FAILED",
    "RESULT_IDLE",
    "RESULT_REJECTED",
    "RESULT_SUCCEEDED",
    "ControlFrameTracker",
    "OpcUaControlClient",
    "OpcUaControlError",
    "OpcUaControlFrame",
    "OpcUaControlInterruptedError",
    "OpcUaControlRejectedError",
    "OpcUaControlSchemaError",
    "OpcUaControlService",
    "OpcUaControlUncertainError",
    "decode_control_frame",
    "decode_control_request",
    "encode_request",
]
