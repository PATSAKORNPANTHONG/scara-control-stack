"""Whitelisted OPC UA transport for PLC-owned SFC; no automatic ownership/run.

Connect and close are read-only. A supervisor explicitly drives requests and
heartbeats; uncertain writes cannot be retried through this client instance.
"""

from __future__ import annotations

import threading
import time

from ..opcua_control import (
    OpcUaControlError, OpcUaControlSchemaError,
    _resolve_control_gvl, _resolve_control_symbols, _validate_symbol_schema,
    _status_good,
)
from ..opcua_monitor import validate_anonymous_loopback_endpoint
from .plc_protocol import (
    INTERFACE_SIGNATURE, REQUEST_WORDS, FRAME_WORDS, SfcPlcRequest,
    FLAG_COMMISSIONED, FLAG_PIPELINE_COHERENT, encode_request, decode_frame,
)

GVL_NAME = "GVL_SCARA_OPCUA_SFC"
_WRITABLE = frozenset(("Request", "CommitId", "Heartbeat", "StopId"))
_SCHEMA = {
    "InterfaceSignature": (12, -1, None), "Request": (5, 1, REQUEST_WORDS),
    "CommitId": (7, -1, None), "Heartbeat": (5, 1, 4),
    "StopId": (7, -1, None), "Frame": (5, 1, FRAME_WORDS),
}


class SfcTransportUncertain(OpcUaControlError):
    pass


def _next(value: int) -> int:
    return ((value + 1) & 0xFFFFFFFF) or 1


class SfcOpcUaClient:
    def __init__(self, endpoint: str, *, client_factory=None, clock=time.monotonic):
        self.endpoint = validate_anonymous_loopback_endpoint(endpoint)
        self._factory, self._clock = client_factory, clock
        self._client = self._ua = self._nodes = None
        self._lock = threading.RLock()
        self._closed = self._uncertain = self._stop_attempted_uncertain = False
        self._frame = None
        self._frame_at = None
        self._boot = None
        self._heartbeat_token = 0

    @property
    def connected(self):
        return self._nodes is not None and not self._closed

    @property
    def uncertain(self):
        return self._uncertain

    def connect(self):
        with self._lock:
            if self._client is not None or self._closed:
                raise OpcUaControlError("Use a new SFC client for each connection")
            try:
                if self._factory is None:
                    from asyncua import ua
                    from asyncua.sync import Client
                    factory = Client
                else:
                    factory = self._factory
                    ua = getattr(factory, "ua_module", None)
                    if ua is None:
                        from asyncua import ua
                self._ua = ua
                self._client = factory(self.endpoint, timeout=0.20,
                    sync_wrapper_timeout=0.30, watchdog_intervall=0.5)
                self._client.connect()
                gvl = _resolve_control_gvl(self._client, ua, gvl_name=GVL_NAME)
                nodes = _resolve_control_symbols(self._client, gvl, ua,
                    gvl_name=GVL_NAME, expected_symbols=frozenset(_SCHEMA))
                _validate_symbol_schema(self._client, nodes, ua,
                    symbol_schema=_SCHEMA, read_write=_WRITABLE)
                self._nodes = nodes
                frame = self.read_frame()
                heartbeat = self._read("Heartbeat")
                self._heartbeat_token = (heartbeat[2] << 16) | heartbeat[3]
                return frame
            except BaseException:
                self.close()
                raise

    def _require(self):
        if not self.connected:
            raise OpcUaControlError("SFC OPC UA client is disconnected")

    def _read(self, name):
        self._require()
        if name not in _SCHEMA:
            raise OpcUaControlSchemaError("SFC read is outside the validated GVL")
        dv = self._nodes[name].read_data_value()
        _status_good(getattr(dv, "StatusCode", None), name)
        variant = getattr(dv, "Value", None)
        expected = "String" if name == "InterfaceSignature" else (
            "UInt32" if name in ("CommitId", "StopId") else "UInt16")
        if getattr(getattr(variant, "VariantType", None), "name", None) != expected:
            raise OpcUaControlSchemaError(f"{name} value type changed")
        value = variant.Value
        length = _SCHEMA[name][2]
        if length is not None:
            if (type(value) not in (list, tuple) or len(value) != length or
                    any(type(w) is not int or not 0 <= w <= 65535 for w in value)):
                raise OpcUaControlSchemaError(f"{name} is not the exact WORD array")
            return tuple(value)
        if name == "InterfaceSignature":
            if type(value) is not str or value != INTERFACE_SIGNATURE:
                raise OpcUaControlSchemaError("SFC interface signature mismatch")
        elif type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
            raise OpcUaControlSchemaError(f"{name} is not UDINT")
        return value

    def read_frame(self):
        with self._lock:
            try:
                self._read("InterfaceSignature")
                started = self._clock()
                frame = decode_frame(self._read("Frame"), expected_boot_id=self._boot)
                now = self._clock()
                if now < started:
                    raise SfcTransportUncertain("Local monotonic clock moved backwards")
                if self._frame is not None:
                    delta = (frame.generation - self._frame.generation) & 0xFFFFFFFF
                    if delta == 0:
                        if frame.words != self._frame.words:
                            raise SfcTransportUncertain("SFC generation reused with different data")
                    elif delta >= 0x80000000:
                        raise SfcTransportUncertain("Old or ambiguous SFC generation")
                    else:
                        self._frame_at = started
                else:
                    self._boot, self._frame_at = frame.plc_boot_id, started
                if now - self._frame_at >= 0.5:
                    raise SfcTransportUncertain("SFC frame is stale; reconnect disarmed")
                self._frame = frame
                return frame
            except Exception:
                self._uncertain = True
                raise

    def next_request_id(self):
        with self._lock:
            return _next(self._read("CommitId"))

    def _write(self, name, value, variant_type):
        self._require()
        if name not in _WRITABLE:
            raise OpcUaControlSchemaError("SFC write is outside its mailbox")
        status = self._nodes[name].write_value(self._ua.Variant(value,
            getattr(self._ua.VariantType, variant_type)))
        if status is not None:
            _status_good(status, name)

    def _require_writable(self):
        self._require()
        if self._uncertain:
            raise SfcTransportUncertain("Prior SFC outcome is uncertain; no retry or resume")
        if self._frame_at is None or not 0 <= self._clock() - self._frame_at < 0.5:
            self._uncertain = True
            raise SfcTransportUncertain("A fresh SFC frame is required")
        required = FLAG_COMMISSIONED | FLAG_PIPELINE_COHERENT
        if self._frame.flags & required != required:
            raise OpcUaControlError("PLC-owned SFC capability is not commissioned")

    def write_request(self, request: SfcPlcRequest):
        with self._lock:
            self._require_writable()
            words = encode_request(request)
            if request.plc_boot_id != self._boot:
                raise OpcUaControlError("Request belongs to another PLC boot")
            if request.request_id != self.next_request_id():
                raise OpcUaControlError("Commit edge changed; request was not sent")
            try:
                self._write("Request", list(words), "UInt16")
                # Refresh the lease between the bounded payload RPC and commit.
                # Commit remains last, and no command write is ever retried.
                if request.session_id:
                    self._heartbeat(request.session_id)
                self._write("CommitId", request.request_id, "UInt32")
            except Exception:
                self._uncertain = True
                raise

    def seed_heartbeat(self):
        with self._lock:
            self._require_writable()
            values = self._read("Heartbeat")
            self._heartbeat_token = (values[2] << 16) | values[3]

    def _heartbeat(self, session_id):
        if type(session_id) is not int or not 1 <= session_id <= 0xFFFFFFFF:
            raise ValueError("Heartbeat needs a nonzero server-issued session")
        token = _next(self._heartbeat_token)
        self._write("Heartbeat", [session_id >> 16, session_id & 65535,
            token >> 16, token & 65535], "UInt16")
        self._heartbeat_token = token

    def heartbeat(self, session_id):
        with self._lock:
            self._require_writable()
            try:
                self._heartbeat(session_id)
            except Exception:
                self._uncertain = True
                raise

    def request_stop(self):
        with self._lock:
            self._require()
            if self._uncertain and self._stop_attempted_uncertain:
                raise SfcTransportUncertain("Uncertain STOP already attempted; no automatic retry")
            # An explicit STOP is independent of chart capability and ownership.
            try:
                stop_id = _next(self._read("StopId"))
                self._stop_attempted_uncertain = True
                self._write("StopId", stop_id, "UInt32")
                return stop_id  # Receipt intent, never a confirmed-stop claim.
            except Exception:
                self._uncertain = True
                raise

    def close(self):
        with self._lock:
            self._closed = True
            client, self._client = self._client, None
            self._nodes = None
            if client is not None:
                client.disconnect()
