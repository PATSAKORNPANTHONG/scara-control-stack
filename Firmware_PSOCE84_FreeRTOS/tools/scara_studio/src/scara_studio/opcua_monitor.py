"""Read-only OPC UA access to the SCARA Studio telemetry frame.

The asyncua dependency is loaded by the worker only after an operator connects.
This module validates the small public OPC UA contract and decodes the embedded
control, runtime, and legacy telemetry windows with the existing codecs.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import math
import time
from collections import deque
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from .legacy_telemetry import (
    ChannelQuality,
    LegacyTelemetryError,
    LegacyTelemetrySnapshot,
    decode_legacy_telemetry,
)
from .live_monitor import LiveStatus, ReadOnlyLiveMonitor
from .protocol import ControlResult, RuntimeSnapshot, join_u32, words_to_bytes

INTERFACE_SIGNATURE = "SCARA_STUDIO_OPCUA_MONITOR_V1"
GVL_BROWSE_NAME = "GVL_SCARA_OPCUA"
SIGNATURE_BROWSE_NAME = "InterfaceSignature"
FRAME_BROWSE_NAME = "MonitorFrame"
MONITOR_FRAME_WORDS = 218
MONITOR_FRAME_MAGIC = 0x534F
MONITOR_FRAME_VERSION = 1
SIGNATURE_DATA_TYPE_ID = 12  # OPC UA String
FRAME_DATA_TYPE_ID = 5  # OPC UA UInt16 (IEC WORD)
MAX_OBJECT_BROWSE_NODES = 10_000
MAX_OBJECT_BROWSE_DEPTH = 10
MAX_MEMBER_BROWSE_NODES = 256
MAX_MEMBER_BROWSE_DEPTH = 4
MAX_DATA_TYPE_DEPTH = 32
OPCUA_OPERATION_TIMEOUT_S = 5.0
OPCUA_BROWSE_TIMEOUT_S = 10.0
_LOGGER = logging.getLogger("scara_studio.opcua_monitor")


class OpcUaMonitorError(RuntimeError):
    """The OPC UA monitor could not read a bounded, trusted status frame."""


class OpcUaSchemaError(OpcUaMonitorError):
    """The OPC UA endpoint does not match the read-only monitor contract."""


@dataclass(frozen=True)
class OpcUaMonitorFrame:
    """One decoded PLC frame and the time its outer generation last changed."""

    generation: int
    control: ControlResult
    runtime: RuntimeSnapshot
    telemetry: LegacyTelemetrySnapshot
    outer_changed_monotonic_s: float
    words: tuple[int, ...]


def validate_anonymous_loopback_endpoint(endpoint: str) -> str:
    """Validate an anonymous SecurityNone endpoint restricted to loopback."""
    if not isinstance(endpoint, str):
        raise TypeError("Enter a complete loopback opc.tcp endpoint.")
    value = endpoint.strip()
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Enter a complete loopback opc.tcp endpoint.") from exc
    if (
        parsed.scheme.lower() != "opc.tcp"
        or not hostname
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Enter a complete loopback opc.tcp endpoint without credentials.")

    host = hostname.strip("[]").lower()
    is_loopback = host == "localhost"
    if not is_loopback:
        try:
            is_loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
    if not is_loopback:
        raise ValueError("Anonymous OPC UA SecurityNone is limited to localhost endpoints.")
    return value


def decode_monitor_frame(
    source, *, received_monotonic_s: float | None = None
) -> OpcUaMonitorFrame:
    """Validate and decode one 218-WORD OPC UA monitor frame."""
    words = tuple(source)
    if len(words) != MONITOR_FRAME_WORDS:
        raise OpcUaSchemaError(
            f"MonitorFrame must contain exactly {MONITOR_FRAME_WORDS} WORDs."
        )
    try:
        words_to_bytes(words)
    except (TypeError, ValueError) as exc:
        raise OpcUaSchemaError(f"MonitorFrame contains an invalid WORD: {exc}") from exc
    if words[0:2] != (MONITOR_FRAME_MAGIC, MONITOR_FRAME_VERSION):
        raise OpcUaSchemaError("MonitorFrame magic/version mismatch.")
    start_generation = join_u32(words[2], words[3])
    end_generation = join_u32(words[216], words[217])
    if start_generation != end_generation:
        raise OpcUaSchemaError("MonitorFrame outer generation markers mismatch.")
    if not 2 <= start_generation <= 0xFFFF_FFFE or start_generation & 1:
        raise OpcUaSchemaError("MonitorFrame outer generation is zero, odd, or invalid.")

    try:
        control = ControlResult.from_words(words[4:40])
    except (TypeError, ValueError) as exc:
        raise OpcUaSchemaError(f"MonitorFrame control window is invalid: {exc}") from exc
    try:
        runtime = RuntimeSnapshot.from_words(words[40:104])
    except (TypeError, ValueError) as exc:
        raise OpcUaSchemaError(f"MonitorFrame runtime window is invalid: {exc}") from exc
    observed_at = time.monotonic() if received_monotonic_s is None else received_monotonic_s
    if not math.isfinite(observed_at) or observed_at < 0:
        raise OpcUaSchemaError("MonitorFrame observation time is invalid.")
    try:
        telemetry = decode_legacy_telemetry(
            words[104:216], received_monotonic_s=observed_at
        )
    except (LegacyTelemetryError, TypeError, ValueError) as exc:
        raise OpcUaSchemaError(f"MonitorFrame legacy telemetry window is invalid: {exc}") from exc
    return OpcUaMonitorFrame(
        start_generation,
        control,
        runtime,
        telemetry,
        observed_at,
        words,
    )


class OuterFrameTracker:
    """Track outer publication time and reject same-generation frame changes."""

    def __init__(self, *, clock=time.monotonic) -> None:
        self.clock = clock
        self._generation: int | None = None
        self._words: tuple[int, ...] | None = None
        self._changed_at: float | None = None

    def observe(self, source, *, observed_monotonic_s: float | None = None) -> float:
        frame = decode_monitor_frame(source, received_monotonic_s=observed_monotonic_s)
        now = self.clock() if observed_monotonic_s is None else observed_monotonic_s
        if not math.isfinite(now) or now < 0:
            raise OpcUaSchemaError("MonitorFrame observation time is invalid.")
        if self._generation is not None:
            assert self._words is not None and self._changed_at is not None
            if frame.generation == self._generation:
                if frame.words != self._words:
                    raise OpcUaSchemaError(
                        "MonitorFrame changed without an outer generation advance."
                    )
                return self._changed_at
            delta = (frame.generation - self._generation) & 0xFFFF_FFFF
            if delta & 1 or not 0 < delta < 0x8000_0000:
                raise OpcUaSchemaError("MonitorFrame outer generation moved backwards.")
        self._generation = frame.generation
        self._words = frame.words
        self._changed_at = now
        return now

    def reset(self) -> None:
        self._generation = None
        self._words = None
        self._changed_at = None


def _age_quality(quality: ChannelQuality, elapsed_ms: int) -> ChannelQuality:
    age = quality.sample_age_ms
    if age is None or age >= 0xFFFF:
        return quality
    return replace(quality, sample_age_ms=min(0xFFFF, age + elapsed_ms))


def age_legacy_telemetry(
    snapshot: LegacyTelemetrySnapshot, *, now_monotonic_s: float
) -> LegacyTelemetrySnapshot:
    """Age PLC-reported sensor ages by time since the frame last changed."""
    if not math.isfinite(now_monotonic_s) or now_monotonic_s < snapshot.received_monotonic_s:
        raise ValueError("Legacy telemetry age clock is invalid.")
    elapsed_ms = max(
        0,
        int((now_monotonic_s - snapshot.received_monotonic_s) * 1000.0),
    )
    if not elapsed_ms:
        return snapshot
    ai_quality = tuple(_age_quality(item, elapsed_ms) for item in snapshot.ai_quality)
    ao_quality = tuple(_age_quality(item, elapsed_ms) for item in snapshot.ao_quality)
    ina = tuple(
        replace(item, quality=_age_quality(item.quality, elapsed_ms))
        for item in snapshot.ina
    )
    return replace(
        snapshot,
        ai_quality=ai_quality,
        ao_quality=ao_quality,
        ina=ina,
        snapshot_atomic=False,
    )


async def _bounded(awaitable, *, label: str, timeout_s: float = OPCUA_OPERATION_TIMEOUT_S):
    try:
        return await asyncio.wait_for(awaitable, timeout=timeout_s)
    except asyncio.TimeoutError as exc:
        raise OpcUaMonitorError(f"OPC UA {label} timed out.") from exc


def _node_id_key(node_id):
    namespace = getattr(node_id, "NamespaceIndex", None)
    identifier = getattr(node_id, "Identifier", None)
    if type(namespace) is not int or namespace < 0:
        raise OpcUaSchemaError("DataType NodeId has an invalid namespace index.")
    try:
        hash(identifier)
        value = (type(identifier), identifier)
    except TypeError:
        value = (type(identifier), repr(identifier))
    return namespace, value


def _is_builtin_type(node_id, builtin_id: int) -> bool:
    return (
        getattr(node_id, "NamespaceIndex", None) == 0
        and type(getattr(node_id, "Identifier", None)) is int
        and node_id.Identifier == builtin_id
    )


async def _resolve_builtin_type(client, declared_id, builtin_id: int, ua, name: str) -> None:
    current = declared_id
    visited = set()
    for depth in range(MAX_DATA_TYPE_DEPTH + 1):
        if _is_builtin_type(current, builtin_id):
            return
        key = _node_id_key(current)
        if key in visited:
            raise OpcUaSchemaError(f"{name} DataType hierarchy contains a cycle.")
        visited.add(key)
        if depth == MAX_DATA_TYPE_DEPTH:
            raise OpcUaSchemaError(f"{name} DataType hierarchy exceeds its depth limit.")
        try:
            parents = await _bounded(
                client.get_node(current).get_references(
                    refs=ua.ObjectIds.HasSubtype,
                    direction=ua.BrowseDirection.Inverse,
                    nodeclassmask=ua.NodeClass.DataType,
                    includesubtypes=False,
                ),
                label=f"{name} DataType browse",
            )
        except OpcUaMonitorError:
            raise
        except Exception as exc:
            raise OpcUaSchemaError(
                f"{name} DataType hierarchy browse failed ({type(exc).__name__})."
            ) from exc
        if len(parents) != 1:
            raise OpcUaSchemaError(
                f"{name} DataType hierarchy has no unique inverse HasSubtype parent."
            )
        parent = parents[0]
        if getattr(parent, "NodeClass", None) != ua.NodeClass.DataType:
            raise OpcUaSchemaError(f"{name} DataType parent is not a DataType node.")
        current = parent.NodeId
    raise OpcUaSchemaError(f"{name} DataType hierarchy is unsupported.")


def _browse_name(reference) -> str:
    browse_name = getattr(reference, "BrowseName", None)
    name = getattr(browse_name, "Name", None)
    if not isinstance(name, str):
        raise OpcUaSchemaError("OPC UA browse result has no valid BrowseName.")
    return name


def _is_server_object(reference, ua) -> bool:
    browse_name = getattr(reference, "BrowseName", None)
    node_id = getattr(reference, "NodeId", None)
    return (
        getattr(reference, "NodeClass", None) == ua.NodeClass.Object
        and getattr(browse_name, "NamespaceIndex", None) == 0
        and getattr(browse_name, "Name", None) == "Server"
        and getattr(node_id, "NamespaceIndex", None) == 0
    )


async def _resolve_gvl(client, ua):
    queue = deque([(client.nodes.objects, 0)])
    visited = set()
    matches = []
    node_count = 1
    depth_truncated = False
    while queue:
        node, depth = queue.popleft()
        key = str(node.nodeid)
        if key in visited:
            continue
        visited.add(key)
        try:
            references = await _bounded(
                node.get_children_descriptions(), label="object browse"
            )
        except OpcUaMonitorError:
            raise
        except Exception as exc:
            raise OpcUaSchemaError(
                f"OPC UA object browse failed ({type(exc).__name__})."
            ) from exc
        for reference in references:
            node_count += 1
            if node_count > MAX_OBJECT_BROWSE_NODES:
                raise OpcUaSchemaError("OPC UA object browse exceeded its node limit.")
            if _browse_name(reference) == GVL_BROWSE_NAME:
                matches.append((client.get_node(reference.NodeId), reference.NodeClass))
            if reference.NodeClass != ua.NodeClass.Object or _is_server_object(reference, ua):
                continue
            if depth >= MAX_OBJECT_BROWSE_DEPTH:
                depth_truncated = True
                continue
            queue.append((client.get_node(reference.NodeId), depth + 1))
    if depth_truncated:
        raise OpcUaSchemaError("OPC UA browse reached its depth limit before proving the GVL unique.")
    if len(matches) != 1:
        raise OpcUaSchemaError(
            f"Expected one unique {GVL_BROWSE_NAME} object; found {len(matches)}."
        )
    gvl, node_class = matches[0]
    if node_class != ua.NodeClass.Object:
        raise OpcUaSchemaError(f"{GVL_BROWSE_NAME} is not an OPC UA Object node.")
    return gvl


async def _resolve_symbols(client, gvl, ua):
    expected_names = {SIGNATURE_BROWSE_NAME, FRAME_BROWSE_NAME}
    matches = {name: [] for name in expected_names}
    queue = deque([(gvl, 0)])
    visited = set()
    node_count = 0
    depth_truncated = False
    while queue:
        node, depth = queue.popleft()
        key = str(node.nodeid)
        if key in visited:
            continue
        visited.add(key)
        try:
            references = await _bounded(
                node.get_children_descriptions(), label="GVL member browse"
            )
        except OpcUaMonitorError:
            raise
        except Exception as exc:
            raise OpcUaSchemaError(
                f"{GVL_BROWSE_NAME} member browse failed ({type(exc).__name__})."
            ) from exc
        for reference in references:
            node_count += 1
            if node_count > MAX_MEMBER_BROWSE_NODES:
                raise OpcUaSchemaError(f"{GVL_BROWSE_NAME} browse exceeded its node limit.")
            if reference.NodeClass == ua.NodeClass.Variable:
                name = _browse_name(reference)
                if name not in matches:
                    raise OpcUaSchemaError(
                        f"Unexpected read/write symbol under {GVL_BROWSE_NAME}: {name}."
                    )
                matches[name].append(client.get_node(reference.NodeId))
            elif reference.NodeClass == ua.NodeClass.Object:
                if depth >= MAX_MEMBER_BROWSE_DEPTH:
                    depth_truncated = True
                else:
                    queue.append((client.get_node(reference.NodeId), depth + 1))
            else:
                raise OpcUaSchemaError(
                    f"Unsupported OPC UA node under {GVL_BROWSE_NAME}."
                )
    if depth_truncated:
        raise OpcUaSchemaError(f"{GVL_BROWSE_NAME} browse reached its depth limit.")
    for name, entries in matches.items():
        if len(entries) != 1:
            raise OpcUaSchemaError(f"Expected one {name} variable; found {len(entries)}.")
    return {name: entries[0] for name, entries in matches.items()}


async def _read_attribute(node, attribute_id, name: str, *, optional_scalar_dimensions=False):
    try:
        data_value = await _bounded(
            node.read_attribute(attribute_id), label=f"{name} attribute read"
        )
    except OpcUaMonitorError:
        raise
    except Exception as exc:
        # OPC UA permits ArrayDimensions to be omitted for a scalar (ValueRank=-1).
        if optional_scalar_dimensions and getattr(exc, "code", None) == 0x80350000:
            return None  # BadAttributeIdInvalid only; other read failures remain fatal.
        raise OpcUaSchemaError(
            f"Could not read {name} attribute ({type(exc).__name__})."
        ) from exc
    status = getattr(data_value, "StatusCode", None)
    if optional_scalar_dimensions and getattr(status, "value", None) == 0x80350000:
        return None
    if status is None or not _good_status(status, name):
        raise OpcUaSchemaError(f"{name} attribute StatusCode is not Good.")
    variant = getattr(data_value, "Value", None)
    if variant is None:
        raise OpcUaSchemaError(f"{name} attribute value is missing.")
    return variant.Value


def _good_status(status, name: str) -> bool:
    try:
        return bool(status.is_good())
    except Exception as exc:
        raise OpcUaSchemaError(f"{name} has an unrecognized OPC UA StatusCode.") from exc


def _variant_name(variant, name: str) -> str:
    variant_type = getattr(variant, "VariantType", None)
    variant_name = getattr(variant_type, "name", None)
    if not isinstance(variant_name, str):
        raise OpcUaSchemaError(f"{name} value has no recognizable VariantType.")
    return variant_name


async def _read_value(node, name: str, expected_variant: str):
    try:
        data_value = await _bounded(node.read_data_value(), label=f"{name} value read")
    except OpcUaMonitorError:
        raise
    except Exception as exc:
        raise OpcUaSchemaError(f"Could not read {name} ({type(exc).__name__}).") from exc
    status = getattr(data_value, "StatusCode", None)
    if status is None or not _good_status(status, name):
        raise OpcUaSchemaError(f"{name} value StatusCode is not Good.")
    variant = getattr(data_value, "Value", None)
    if variant is None:
        raise OpcUaSchemaError(f"{name} value is missing.")
    actual = _variant_name(variant, name)
    if actual != expected_variant:
        raise OpcUaSchemaError(f"{name} value type is {actual}; expected {expected_variant}.")
    return variant.Value


async def _validate_node(client, node, name: str, builtin_id: int, ua, *, scalar: bool) -> None:
    try:
        declared_type = await _bounded(node.read_data_type(), label=f"{name} DataType read")
    except OpcUaMonitorError:
        raise
    except Exception as exc:
        raise OpcUaSchemaError(
            f"Could not read {name} DataType ({type(exc).__name__})."
        ) from exc
    if not _is_builtin_type(declared_type, builtin_id):
        await _resolve_builtin_type(client, declared_type, builtin_id, ua, name)
    access = await _read_attribute(node, ua.AttributeIds.UserAccessLevel, f"{name} UserAccessLevel")
    if type(access) is not int or not access & 0x01 or access & 0x02:
        raise OpcUaSchemaError(f"{name} is not read-only for this client.")
    value_rank = await _read_attribute(node, ua.AttributeIds.ValueRank, f"{name} ValueRank")
    if type(value_rank) is not int or value_rank != (-1 if scalar else 1):
        raise OpcUaSchemaError(
            f"{name} ValueRank is {value_rank}; expected {'Scalar' if scalar else 'OneDimension'}."
        )
    dimensions = await _read_attribute(
        node, ua.AttributeIds.ArrayDimensions, f"{name} ArrayDimensions",
        optional_scalar_dimensions=scalar,
    )
    if scalar:
        if dimensions not in (None, (), []):
            raise OpcUaSchemaError(f"{name} ArrayDimensions is not scalar.")
    elif (
        not isinstance(dimensions, (list, tuple))
        or len(dimensions) != 1
        or type(dimensions[0]) is not int
        or dimensions[0] != MONITOR_FRAME_WORDS
    ):
        raise OpcUaSchemaError(
            f"{name} ArrayDimensions must be exactly [{MONITOR_FRAME_WORDS}]."
        )


class OpcUaReadOnlySession:
    """One bounded anonymous OPC UA session exposing only telemetry reads."""

    def __init__(self, client, ua, *, clock=time.monotonic) -> None:
        self._client = client
        self._ua = ua
        self._clock = clock
        self._nodes = None
        self._connected = False
        self._connect_attempted = False
        self._closed = False
        self._tracker = OuterFrameTracker(clock=clock)

    @property
    def connected(self) -> bool:
        return self._connected and not self._closed

    async def connect(self) -> OpcUaMonitorFrame:
        if self._connected or self._closed:
            raise OpcUaMonitorError("OPC UA session is already connected or closed.")
        try:
            self._connect_attempted = True
            await _bounded(self._client.connect(), label="connect")
            self._connected = True
            gvl = await _bounded(
                _resolve_gvl(self._client, self._ua),
                label="GVL discovery",
                timeout_s=OPCUA_BROWSE_TIMEOUT_S,
            )
            self._nodes = await _bounded(
                _resolve_symbols(self._client, gvl, self._ua),
                label="GVL symbol discovery",
                timeout_s=OPCUA_BROWSE_TIMEOUT_S,
            )
            await _validate_node(
                self._client,
                self._nodes[SIGNATURE_BROWSE_NAME],
                SIGNATURE_BROWSE_NAME,
                SIGNATURE_DATA_TYPE_ID,
                self._ua,
                scalar=True,
            )
            await _validate_node(
                self._client,
                self._nodes[FRAME_BROWSE_NAME],
                FRAME_BROWSE_NAME,
                FRAME_DATA_TYPE_ID,
                self._ua,
                scalar=False,
            )
            frame = await self.read_frame()
            _LOGGER.info("Validated read-only OPC UA monitor interface signature and frame schema")
            return frame
        except BaseException:
            await self.close()
            raise

    async def read_frame(self) -> OpcUaMonitorFrame:
        if not self.connected or self._nodes is None:
            raise OpcUaMonitorError("OPC UA monitor is disconnected.")
        signature = await _read_value(
            self._nodes[SIGNATURE_BROWSE_NAME], SIGNATURE_BROWSE_NAME, "String"
        )
        if signature != INTERFACE_SIGNATURE:
            raise OpcUaSchemaError("OPC UA interface signature changed while connected.")
        words = await _read_value(self._nodes[FRAME_BROWSE_NAME], FRAME_BROWSE_NAME, "UInt16")
        if not isinstance(words, (list, tuple)) or len(words) != MONITOR_FRAME_WORDS:
            raise OpcUaSchemaError(
                f"MonitorFrame must be a one-dimensional {MONITOR_FRAME_WORDS}-WORD array."
            )
        now = self._clock()
        decoded = decode_monitor_frame(words, received_monotonic_s=now)
        changed_at = self._tracker.observe(words, observed_monotonic_s=now)
        telemetry = replace(
            decoded.telemetry,
            received_monotonic_s=changed_at,
            snapshot_atomic=False,
        )
        return replace(
            decoded,
            telemetry=telemetry,
            outer_changed_monotonic_s=changed_at,
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        disconnect_needed = self._connect_attempted
        self._connect_attempted = False
        self._connected = False
        self._nodes = None
        self._tracker.reset()
        if disconnect_needed:
            try:
                await _bounded(
                    self._client.disconnect(),
                    label="disconnect",
                    timeout_s=2.0,
                )
            except Exception as exc:  # noqa: BLE001 - cleanup must preserve the original connect failure
                _LOGGER.warning(
                    "OPC UA session disconnect failed (%s)", type(exc).__name__
                )


class _CachedFrameTransport:
    """Synchronous adapter for existing ReadOnlyLiveMonitor validation."""

    def __init__(self, frame: OpcUaMonitorFrame) -> None:
        self.frame = frame
        self.connected = False

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.connected = False

    def read_extension_snapshot(self) -> tuple[ControlResult, RuntimeSnapshot]:
        if not self.connected:
            raise OpcUaMonitorError("Cached OPC UA frame transport is disconnected.")
        return self.frame.control, self.frame.runtime

    def read_event_journal_header(self):
        # This frame contract does not include the optional event journal.
        return None


class OpcUaLiveStatusAdapter:
    """Feed decoded OPC UA windows through the existing live freshness rules."""

    def __init__(self, frame: OpcUaMonitorFrame, *, clock=time.monotonic) -> None:
        self._transport = _CachedFrameTransport(frame)
        self._monitor = ReadOnlyLiveMonitor(self._transport, clock=clock)
        self._connected = False

    def connect(self, frame: OpcUaMonitorFrame) -> LiveStatus:
        self._transport.frame = frame
        status = self._monitor.connect()
        self._connected = True
        return status

    def poll(self, frame: OpcUaMonitorFrame) -> LiveStatus:
        if not self._connected:
            raise OpcUaMonitorError("Live status adapter is disconnected.")
        self._transport.frame = frame
        return self._monitor.poll()

    def close(self) -> None:
        self._monitor.close()
        self._connected = False

