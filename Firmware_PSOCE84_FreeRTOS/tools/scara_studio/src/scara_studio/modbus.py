"""Bounded Modbus/TCP client for SCARA Studio extension and direct I/O paths.

No connection is opened until ``connect`` is called. Extension mailbox helpers
keep their scoped writes and commit-token-last rule. The incremental raw-PDU
transport requires callers to enforce their own address, interlock, and lease
policies before starting writes.
"""

from __future__ import annotations

import logging
import socket
import struct
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from .parameters import SettingsReadIdentity, SettingsSnapshot
from .protocol import (
    CALIBRATION_PROFILE_INPUT_OFFSET,
    CALIBRATION_PROFILE_WORDS,
    CAP_RETAINED_SETTINGS,
    CHUNK_HOLDING_OFFSET,
    CONTROL_HOLDING_OFFSET,
    CONTROL_SNAPSHOT_OFFSET,
    CONTROL_SNAPSHOT_WORDS,
    RUNTIME_INPUT_OFFSET,
    RUNTIME_WORDS,
    SETTINGS_CANDIDATE_HOLDING_OFFSET,
    SETTINGS_INPUT_OFFSET,
    SETTINGS_SNAPSHOT_WORDS,
    CalibrationProfileSnapshot,
    ControlRequest,
    ControlResult,
    Operation,
    RuntimeSnapshot,
    bytes_to_words,
    crc32_words,
    decode_control_request,
    words_to_bytes,
)
from .runtime_event_journal import (
    EventJournalHeader,
    EventJournalRecord,
    EventJournalUnsupported,
)

MODBUS_TCP_PORT = 1503
MODBUS_UNIT_ID = 255
MAX_READ_WORDS = 125
MAX_WRITE_WORDS = 123
_CONTROL_SNAPSHOT_READ_ATTEMPTS = 3
_CONTROL_SNAPSHOT_RETRY_DELAY_S = 0.001
_CALIBRATION_PROFILE_READ_ATTEMPTS = 5
_CALIBRATION_PROFILE_RETRY_DELAY_S = 0.002
_SETTINGS_SNAPSHOT_READ_ATTEMPTS = 5
_SETTINGS_SNAPSHOT_RETRY_DELAY_S = 0.002
EVENT_JOURNAL_HEADER_INPUT_OFFSET = 226
EVENT_JOURNAL_HEADER_WORDS = 24
EVENT_JOURNAL_RECORD_INPUT_OFFSET = 320
EVENT_JOURNAL_RECORD_WORDS = 22
EVENT_JOURNAL_CAPACITY = 512
MAX_EVENT_JOURNAL_RECORDS_PER_READ = 5
_EVENT_JOURNAL_READ_ATTEMPTS = 3
_EVENT_JOURNAL_RETRY_DELAY_S = 0.001
_SLOW_EXCHANGE_THRESHOLD_MS = 20.0
_SLOW_READ_LOG_INTERVAL_S = 1.0
_LOGGER = logging.getLogger("scara_studio.modbus")


@dataclass(frozen=True, slots=True)
class ModbusExchangeTiming:
    """Bounded metadata for the most recent Modbus/TCP exchange."""

    transaction_id: int
    unit_id: int
    function: int
    sendall_ms: float | None
    response_ms: float | None
    response_header_wait_ms: float | None
    response_body_wait_ms: float | None
    total_ms: float
    failed: bool


@dataclass(slots=True)
class _PendingModbusExchange:
    transaction_id: int
    function: int
    expected_function: int
    request: bytes
    started_s: float
    deadline_s: float
    bytes_sent: int = 0
    response_header: bytearray | None = None
    response_body: bytearray | None = None
    response_length: int | None = None
    response_started_s: float | None = None
    response_body_started_s: float | None = None
    sendall_ms: float | None = None
    response_ms: float | None = None
    response_header_wait_ms: float | None = None
    response_body_wait_ms: float | None = None


def _elapsed_ms(started_s: float | None, ended_s: float) -> float | None:
    if started_s is None:
        return None
    return max(0.0, (ended_s - started_s) * 1000.0)


def _format_elapsed_ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _log_exchange_timing(exchange: ModbusExchangeTiming) -> None:
    if not exchange.failed and exchange.total_ms < _SLOW_EXCHANGE_THRESHOLD_MS:
        return
    level = logging.WARNING if exchange.failed else logging.INFO
    _LOGGER.log(
        level,
        "Modbus exchange %s tid=%04X unit=%d function=%d "
        "sendall_ms=%s response_ms=%s total_ms=%.3f "
        "response_header_wait_ms=%s response_body_wait_ms=%s",
        "failed" if exchange.failed else "slow",
        exchange.transaction_id,
        exchange.unit_id,
        exchange.function,
        _format_elapsed_ms(exchange.sendall_ms),
        _format_elapsed_ms(exchange.response_ms),
        exchange.total_ms,
        _format_elapsed_ms(exchange.response_header_wait_ms),
        _format_elapsed_ms(exchange.response_body_wait_ms),
    )


def _settings_control_identity(result: ControlResult) -> tuple[int, ...]:
    """Return stable semantic control fields, excluding frame-local state.

    Lease time is a countdown and can legitimately change between C1 and C2.
    The seqlock generation is also local to this FC04 frame: each frame is
    validated independently, while this tuple checks that its logical state
    stayed stable across the bracket.
    """
    return (
        result.capabilities,
        result.boot_id,
        result.session_id,
        result.latest_nonheartbeat_request_id,
        result.result,
        result.reason,
        result.staging_upload_id,
        result.next_chunk_index,
        result.received_words,
        result.active_revision,
        result.active_crc32,
        result.calibration_fingerprint,
        result.tool_fingerprint,
        result.command_owner,
        result.heartbeat_token,
        result.upload_state,
    )


class ModbusTcpError(ConnectionError):
    """Malformed response, Modbus exception, or transport failure."""


class ModbusTcpExchangeUncertain(ModbusTcpError):
    """A complete write request was sent without receiving a valid response."""


class ModbusTcpExceptionResponse(ModbusTcpError):
    """A complete, well-formed Modbus exception response from the peer."""

    def __init__(self, function: int, exception_code: int) -> None:
        self.function = function
        self.exception_code = exception_code
        super().__init__(f"FC{function:02d} Modbus exception code {exception_code}")


class SettingsRequestPublicationUncertain(ModbusTcpError):
    """The final mailbox token write may have reached the PLC; never replay it."""


class ModbusTcpClient:
    """Single-socket client with synchronous helpers and raw incremental transport.

    Call from its owning worker thread. Raw asynchronous writes require the
    caller to validate its address map and safety policy before starting them.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = MODBUS_TCP_PORT,
        unit_id: int = MODBUS_UNIT_ID,
        timeout_s: float = 1.0,
        *,
        connection_factory: Callable[..., socket.socket] = socket.create_connection,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not host or not 1 <= port <= 65535 or not 1 <= unit_id <= 255:
            raise ValueError("Invalid Modbus TCP endpoint")
        if not 0 < timeout_s <= 30:
            raise ValueError("Timeout must be in 0..30 seconds")
        self.host = host
        self.port = port
        self.unit_id = unit_id
        self.timeout_s = timeout_s
        self._connection_factory = connection_factory
        self._clock = clock
        self._socket: socket.socket | None = None
        self._transaction_id = 0
        self._lock = threading.RLock()
        self._last_exchange: ModbusExchangeTiming | None = None
        self._last_slow_read_log_s: float | None = None
        self._pending_exchange: _PendingModbusExchange | None = None

    @property
    def connected(self) -> bool:
        return self._socket is not None

    @property
    def last_exchange(self) -> ModbusExchangeTiming | None:
        """Immutable timing for the most recent exchange, without new I/O."""
        return self._last_exchange

    @property
    def pending(self) -> bool:
        """Whether an incremental exchange still needs to be pumped or collected."""
        return self._pending_exchange is not None

    @property
    def pending_io_interest(self) -> frozenset[str]:
        """Socket readiness needed to advance the pending exchange, if any."""
        pending = self._pending_exchange
        if pending is None:
            return frozenset()
        if pending.bytes_sent < len(pending.request):
            return frozenset({"write"})
        return frozenset({"read"})

    @property
    def pending_deadline_s(self) -> float | None:
        """Absolute monotonic deadline for the outstanding exchange."""
        pending = self._pending_exchange
        return None if pending is None else pending.deadline_s

    def fileno(self) -> int:
        """Return the connected socket descriptor, or -1 when disconnected."""
        sock = self._socket
        if sock is None:
            return -1
        try:
            return sock.fileno()
        except (AttributeError, OSError, ValueError):
            return -1

    def _record_exchange_timing(
        self,
        *,
        transaction_id: int,
        function: int,
        started_s: float,
        sendall_ms: float | None,
        response_ms: float | None,
        response_header_wait_ms: float | None,
        response_body_wait_ms: float | None,
        failed: bool,
    ) -> None:
        ended_s = self._clock()
        exchange = ModbusExchangeTiming(
            transaction_id=transaction_id,
            unit_id=self.unit_id,
            function=function,
            sendall_ms=sendall_ms,
            response_ms=response_ms,
            response_header_wait_ms=response_header_wait_ms,
            response_body_wait_ms=response_body_wait_ms,
            total_ms=max(0.0, (ended_s - started_s) * 1000.0),
            failed=failed,
        )
        self._last_exchange = exchange
        if not failed and function in (1, 2, 3, 4) and exchange.total_ms >= _SLOW_EXCHANGE_THRESHOLD_MS:
            previous_log = self._last_slow_read_log_s
            if previous_log is not None and ended_s - previous_log < _SLOW_READ_LOG_INTERVAL_S:
                return
            self._last_slow_read_log_s = ended_s
        _log_exchange_timing(exchange)

    def _mark_last_exchange_failed(self) -> None:
        exchange = self._last_exchange
        if exchange is None or exchange.failed:
            return
        failed_exchange = replace(exchange, failed=True)
        self._last_exchange = failed_exchange
        _log_exchange_timing(failed_exchange)

    def connect(self) -> None:
        with self._lock:
            if self._socket is not None:
                return
            if self._pending_exchange is not None:
                raise ModbusTcpError("Cannot connect while an asynchronous exchange is pending")
            sock = None
            try:
                sock = self._connection_factory((self.host, self.port), self.timeout_s)
                sock.settimeout(self.timeout_s)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError as exc:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                raise ModbusTcpError(f"Could not connect to {self.host}:{self.port}: {exc}") from exc
            self._socket = sock

    def close(self) -> None:
        """Close the socket; a pending exchange is reported by its next pump."""
        with self._lock:
            self._close_socket_locked()

    def _close_socket_locked(self) -> None:
        sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def _next_transaction_id(self) -> int:
        self._transaction_id = self._transaction_id % 0xFFFF + 1
        return self._transaction_id

    def _recv_exact(self, sock: socket.socket, count: int, deadline: float) -> bytes:
        data = bytearray()
        while len(data) < count:
            remaining_s = deadline - self._clock()
            if remaining_s <= 0:
                raise TimeoutError("Modbus TCP exchange exceeded its total deadline")
            sock.settimeout(remaining_s)
            part = sock.recv(count - len(data))
            if not part:
                raise ModbusTcpError("Peer closed the Modbus TCP connection")
            data.extend(part)
        return bytes(data)

    @staticmethod
    def _validate_async_request(pdu: bytes, expected_function: int) -> None:
        if not 1 <= len(pdu) <= 253 or pdu[0] != expected_function:
            raise ValueError("Asynchronous request PDU does not match its function")
        if expected_function not in {3, 4, 5, 6, 16}:
            raise ValueError("Asynchronous exchanges support FC03/FC04/FC05/FC06/FC16")
        if expected_function in {3, 4}:
            if len(pdu) != 5:
                raise ValueError("FC03/FC04 request PDU must contain a start and count")
            offset, count = struct.unpack(">HH", pdu[1:5])
            if not 1 <= count <= MAX_READ_WORDS or offset + count > 0x10000:
                raise ValueError("FC03/FC04 range outside Modbus limits")
        elif expected_function in {5, 6}:
            if len(pdu) != 5:
                raise ValueError("FC05/FC06 request PDU must contain an address and value")
            if expected_function == 5 and pdu[3:5] not in (b"\x00\x00", b"\xff\x00"):
                raise ValueError("FC05 value must be 0x0000 or 0xFF00")
        else:
            if len(pdu) < 7:
                raise ValueError("FC16 request PDU is truncated")
            offset, count, byte_count = struct.unpack(">HHB", pdu[1:6])
            if (
                not 1 <= count <= MAX_WRITE_WORDS
                or offset + count > 0x10000
                or byte_count != count * 2
                or len(pdu) != 6 + byte_count
            ):
                raise ValueError("FC16 request range or payload length is invalid")

    @staticmethod
    def _validate_async_response(
        response: bytes, request_pdu: bytes, expected_function: int
    ) -> None:
        if not response:
            raise ModbusTcpError("Empty Modbus PDU")
        function = response[0]
        if function == (expected_function | 0x80):
            if len(response) != 2:
                raise ModbusTcpError("Malformed Modbus exception response")
            raise ModbusTcpExceptionResponse(expected_function, response[1])
        if function != expected_function:
            raise ModbusTcpError("Unexpected Modbus function in response")
        if expected_function in {3, 4}:
            requested_count = struct.unpack(">H", request_pdu[3:5])[0]
            expected_bytes = requested_count * 2
            if len(response) != expected_bytes + 2 or response[1] != expected_bytes:
                raise ModbusTcpError("FC03/FC04 response byte count mismatch")
        elif expected_function in {5, 6}:
            if response != request_pdu:
                raise ModbusTcpError(f"FC{expected_function:02d} echo does not match request")
        elif len(response) != 5 or response[1:5] != request_pdu[1:5]:
            raise ModbusTcpError("FC16 echo does not match the requested range")

    def begin_exchange(
        self,
        pdu: bytes,
        expected_function: int,
        timeout_s: float | None = None,
    ) -> int:
        """Start one nonblocking Modbus exchange; pump it with pump_exchange()."""
        if not isinstance(pdu, bytes):
            raise TypeError("Asynchronous request PDU must be bytes")
        self._validate_async_request(pdu, expected_function)
        deadline_s = self.timeout_s if timeout_s is None else timeout_s
        if not 0 < deadline_s <= 30:
            raise ValueError("Timeout must be in 0..30 seconds")
        with self._lock:
            if self._pending_exchange is not None:
                raise ModbusTcpError("An asynchronous Modbus exchange is already pending")
            sock = self._socket
            if sock is None:
                raise ModbusTcpError("Not connected")
            transaction_id = self._next_transaction_id()
            request = struct.pack(">HHHB", transaction_id, 0, len(pdu) + 1, self.unit_id) + pdu
            started_s = self._clock()
            try:
                sock.setblocking(False)
            except OSError as exc:
                self._close_socket_locked()
                self._record_exchange_timing(
                    transaction_id=transaction_id,
                    function=expected_function,
                    started_s=started_s,
                    sendall_ms=None,
                    response_ms=None,
                    response_header_wait_ms=None,
                    response_body_wait_ms=None,
                    failed=True,
                )
                raise ModbusTcpError(f"Could not start nonblocking exchange: {exc}") from exc
            self._pending_exchange = _PendingModbusExchange(
                transaction_id=transaction_id,
                function=expected_function,
                expected_function=expected_function,
                request=request,
                started_s=started_s,
                deadline_s=started_s + deadline_s,
                response_header=bytearray(),
                response_body=bytearray(),
            )
            return transaction_id

    def _finish_async_failure(
        self,
        pending: _PendingModbusExchange,
        exc: BaseException,
        *,
        close_socket: bool,
        uncertain: bool = True,
    ) -> ModbusTcpError:
        ended_s = self._clock()
        sendall_ms = pending.sendall_ms
        if sendall_ms is None:
            sendall_ms = _elapsed_ms(pending.started_s, ended_s)
        response_ms = pending.response_ms
        if pending.response_started_s is not None and response_ms is None:
            response_ms = _elapsed_ms(pending.response_started_s, ended_s)
        header_wait_ms = pending.response_header_wait_ms
        if pending.response_started_s is not None and header_wait_ms is None:
            header_wait_ms = _elapsed_ms(pending.response_started_s, ended_s)
        body_wait_ms = pending.response_body_wait_ms
        if pending.response_body_started_s is not None and body_wait_ms is None:
            body_wait_ms = _elapsed_ms(pending.response_body_started_s, ended_s)
        if close_socket:
            self._close_socket_locked()
        self._pending_exchange = None
        self._record_exchange_timing(
            transaction_id=pending.transaction_id,
            function=pending.function,
            started_s=pending.started_s,
            sendall_ms=sendall_ms,
            response_ms=response_ms,
            response_header_wait_ms=header_wait_ms,
            response_body_wait_ms=body_wait_ms,
            failed=True,
        )
        if (
            uncertain
            and pending.function in {5, 6, 15, 16, 22, 23}
            and pending.bytes_sent == len(pending.request)
        ):
            return ModbusTcpExchangeUncertain(
                f"Modbus function {pending.function} request outcome is uncertain: {exc}"
            )
        if isinstance(exc, ModbusTcpError):
            return exc
        return ModbusTcpError(f"Modbus TCP exchange failed: {exc}")

    def pump_exchange(self) -> bytes | None:
        """Make nonblocking progress; return a validated response PDU when complete."""
        with self._lock:
            pending = self._pending_exchange
            if pending is None:
                raise ModbusTcpError("No asynchronous Modbus exchange is pending")
            sock = self._socket
            if sock is None:
                error = self._finish_async_failure(
                    pending,
                    ModbusTcpError("Connection closed with an asynchronous exchange pending"),
                    close_socket=False,
                )
                raise error

            try:
                def check_deadline() -> None:
                    if self._clock() >= pending.deadline_s:
                        address = (
                            struct.unpack(">H", pending.request[8:10])[0]
                            if len(pending.request) >= 10 else None
                        )
                        count = (
                            struct.unpack(">H", pending.request[10:12])[0]
                            if pending.function in {3, 4, 16}
                            and len(pending.request) >= 12 else None
                        )
                        raise TimeoutError(
                            "Modbus TCP exchange exceeded its total deadline; "
                            f"tid={pending.transaction_id} FC{pending.function:02d} "
                            f"address={address} count={count} "
                            f"timeout_ms={(pending.deadline_s - pending.started_s) * 1000:.1f} "
                            f"elapsed_ms={(self._clock() - pending.started_s) * 1000:.1f} "
                            f"sent_bytes={pending.bytes_sent}/{len(pending.request)} "
                            f"header_bytes={len(pending.response_header or ())}/7 "
                            f"body_bytes={len(pending.response_body or ())}"
                        )

                check_deadline()
                while pending.bytes_sent < len(pending.request):
                    try:
                        sent = sock.send(pending.request[pending.bytes_sent:])
                    except (BlockingIOError, InterruptedError):
                        break
                    if sent <= 0:
                        raise ModbusTcpError("Peer closed while sending the Modbus TCP request")
                    pending.bytes_sent += sent
                    check_deadline()
                if pending.bytes_sent < len(pending.request):
                    return None
                if pending.response_started_s is None:
                    pending.sendall_ms = _elapsed_ms(pending.started_s, self._clock())
                    pending.response_started_s = self._clock()

                assert pending.response_header is not None
                while len(pending.response_header) < 7:
                    try:
                        part = sock.recv(7 - len(pending.response_header))
                    except (BlockingIOError, InterruptedError):
                        return None
                    if not part:
                        raise ModbusTcpError("Peer closed during the Modbus TCP response header")
                    pending.response_header.extend(part)
                    check_deadline()

                if pending.response_length is None:
                    rx_transaction, protocol_id, rx_length, rx_unit = struct.unpack(
                        ">HHHB", pending.response_header
                    )
                    if (
                        rx_transaction != pending.transaction_id
                        or protocol_id != 0
                        or rx_unit != self.unit_id
                    ):
                        raise ModbusTcpError("Modbus TCP transaction/protocol/unit mismatch")
                    if not 2 <= rx_length <= 254:
                        raise ModbusTcpError("Modbus TCP response length is invalid")
                    pending.response_length = rx_length - 1
                    pending.response_header_wait_ms = _elapsed_ms(
                        pending.response_started_s, self._clock()
                    )
                    pending.response_body_started_s = self._clock()

                assert pending.response_body is not None
                while len(pending.response_body) < pending.response_length:
                    try:
                        part = sock.recv(pending.response_length - len(pending.response_body))
                    except (BlockingIOError, InterruptedError):
                        return None
                    if not part:
                        raise ModbusTcpError("Peer closed during the Modbus TCP response body")
                    pending.response_body.extend(part)
                    check_deadline()

                response = bytes(pending.response_body)
                self._validate_async_response(
                    response, pending.request[7:], pending.expected_function
                )
            except ModbusTcpError as exc:
                is_exception_response = isinstance(exc, ModbusTcpExceptionResponse)
                error = self._finish_async_failure(
                    pending,
                    exc,
                    close_socket=not is_exception_response,
                    uncertain=not is_exception_response,
                )
                if is_exception_response:
                    try:
                        sock.settimeout(self.timeout_s)
                    except OSError:
                        self._close_socket_locked()
                if error is exc:
                    raise
                raise error from exc
            except (OSError, TimeoutError) as exc:
                error = self._finish_async_failure(pending, exc, close_socket=True)
                raise error from exc

            pending.response_body_wait_ms = _elapsed_ms(
                pending.response_body_started_s, self._clock()
            )
            pending.response_ms = _elapsed_ms(pending.response_started_s, self._clock())
            self._pending_exchange = None
            try:
                sock.settimeout(self.timeout_s)
            except OSError:
                # The complete response is already validated; preserve it for the caller.
                self._close_socket_locked()
            self._record_exchange_timing(
                transaction_id=pending.transaction_id,
                function=pending.function,
                started_s=pending.started_s,
                sendall_ms=pending.sendall_ms,
                response_ms=pending.response_ms,
                response_header_wait_ms=pending.response_header_wait_ms,
                response_body_wait_ms=pending.response_body_wait_ms,
                failed=False,
            )
            return response

    def _exchange_locked(self, pdu: bytes, expected_function: int) -> bytes:
        if self._pending_exchange is not None:
            raise ModbusTcpError(
                "Cannot run a synchronous exchange while an asynchronous exchange is pending"
            )
        sock = self._socket
        if sock is None:
            raise ModbusTcpError("Not connected")
        transaction_id = self._next_transaction_id()
        function = pdu[0]
        length = len(pdu) + 1  # unit identifier plus PDU
        request = struct.pack(">HHHB", transaction_id, 0, length, self.unit_id) + pdu
        started_s = self._clock()
        deadline = started_s + self.timeout_s
        sendall_started_s: float | None = None
        sendall_ms: float | None = None
        response_started_s: float | None = None
        response_ms: float | None = None
        response_header_wait_ms: float | None = None
        response_body_started_s: float | None = None
        response_body_wait_ms: float | None = None
        try:
            sock.settimeout(self.timeout_s)
            sendall_started_s = self._clock()
            sock.sendall(request)
            sendall_ms = _elapsed_ms(sendall_started_s, self._clock())
            response_started_s = self._clock()
            header = self._recv_exact(sock, 7, deadline)
            response_header_wait_ms = _elapsed_ms(response_started_s, self._clock())
            rx_transaction, protocol_id, rx_length, rx_unit = struct.unpack(">HHHB", header)
            if rx_transaction != transaction_id or protocol_id != 0 or rx_unit != self.unit_id:
                raise ModbusTcpError("Modbus TCP transaction/protocol/unit mismatch")
            if not 2 <= rx_length <= 254:
                raise ModbusTcpError("Modbus TCP response length is invalid")
            response_body_started_s = self._clock()
            response = self._recv_exact(sock, rx_length - 1, deadline)
            response_completed_s = self._clock()
            response_body_wait_ms = _elapsed_ms(response_body_started_s, response_completed_s)
            response_ms = _elapsed_ms(response_started_s, response_completed_s)
        except ModbusTcpError:
            ended_s = self._clock()
            if sendall_ms is None:
                sendall_ms = _elapsed_ms(sendall_started_s, ended_s)
            if response_ms is None:
                response_ms = _elapsed_ms(response_started_s, ended_s)
            if response_header_wait_ms is None:
                response_header_wait_ms = _elapsed_ms(response_started_s, ended_s)
            if response_body_started_s is not None and response_body_wait_ms is None:
                response_body_wait_ms = _elapsed_ms(response_body_started_s, ended_s)
            # A truncated or mismatched frame leaves the byte stream's framing
            # untrustworthy. Do not reuse this socket for another transaction.
            self.close()
            self._record_exchange_timing(
                transaction_id=transaction_id,
                function=function,
                started_s=started_s,
                sendall_ms=sendall_ms,
                response_ms=response_ms,
                response_header_wait_ms=response_header_wait_ms,
                response_body_wait_ms=response_body_wait_ms,
                failed=True,
            )
            raise
        except (OSError, TimeoutError) as exc:
            ended_s = self._clock()
            if sendall_ms is None:
                sendall_ms = _elapsed_ms(sendall_started_s, ended_s)
            if response_ms is None:
                response_ms = _elapsed_ms(response_started_s, ended_s)
            if response_header_wait_ms is None:
                response_header_wait_ms = _elapsed_ms(response_started_s, ended_s)
            if response_body_started_s is not None and response_body_wait_ms is None:
                response_body_wait_ms = _elapsed_ms(response_body_started_s, ended_s)
            self.close()
            self._record_exchange_timing(
                transaction_id=transaction_id,
                function=function,
                started_s=started_s,
                sendall_ms=sendall_ms,
                response_ms=response_ms,
                response_header_wait_ms=response_header_wait_ms,
                response_body_wait_ms=response_body_wait_ms,
                failed=True,
            )
            raise ModbusTcpError(f"Modbus TCP exchange failed: {exc}") from exc
        if len(response) < 1:
            self.close()
            self._record_exchange_timing(
                transaction_id=transaction_id,
                function=function,
                started_s=started_s,
                sendall_ms=sendall_ms,
                response_ms=response_ms,
                response_header_wait_ms=response_header_wait_ms,
                response_body_wait_ms=response_body_wait_ms,
                failed=True,
            )
            raise ModbusTcpError("Empty Modbus PDU")
        function = response[0]
        if function == (expected_function | 0x80):
            if len(response) != 2:
                self.close()
                self._record_exchange_timing(
                    transaction_id=transaction_id,
                    function=pdu[0],
                    started_s=started_s,
                    sendall_ms=sendall_ms,
                    response_ms=response_ms,
                    response_header_wait_ms=response_header_wait_ms,
                    response_body_wait_ms=response_body_wait_ms,
                    failed=True,
                )
                raise ModbusTcpError("Malformed Modbus exception response")
            code = response[1] if len(response) > 1 else -1
            self._record_exchange_timing(
                transaction_id=transaction_id,
                function=pdu[0],
                started_s=started_s,
                sendall_ms=sendall_ms,
                response_ms=response_ms,
                response_header_wait_ms=response_header_wait_ms,
                response_body_wait_ms=response_body_wait_ms,
                failed=True,
            )
            raise ModbusTcpError(f"Modbus exception code {code}")
        if function != expected_function:
            self.close()
            self._record_exchange_timing(
                transaction_id=transaction_id,
                function=pdu[0],
                started_s=started_s,
                sendall_ms=sendall_ms,
                response_ms=response_ms,
                response_header_wait_ms=response_header_wait_ms,
                response_body_wait_ms=response_body_wait_ms,
                failed=True,
            )
            raise ModbusTcpError("Unexpected Modbus function in response")
        self._record_exchange_timing(
            transaction_id=transaction_id,
            function=pdu[0],
            started_s=started_s,
            sendall_ms=sendall_ms,
            response_ms=response_ms,
            response_header_wait_ms=response_header_wait_ms,
            response_body_wait_ms=response_body_wait_ms,
            failed=False,
        )
        return response

    def read_input_registers(self, offset: int, count: int) -> tuple[int, ...]:
        if not 0 <= offset <= 0xFFFF or not 1 <= count <= MAX_READ_WORDS or offset + count > 0x10000:
            raise ValueError("FC04 range outside Modbus limits")
        with self._lock:
            response = self._exchange_locked(struct.pack(">BHH", 4, offset, count), 4)
            if len(response) != 2 + count * 2 or response[1] != count * 2:
                self.close()
                self._mark_last_exchange_failed()
                raise ModbusTcpError("FC04 response byte count mismatch")
            return bytes_to_words(response[2:])

    def _write_multiple_registers(self, offset: int, words: Sequence[int]) -> None:
        values = tuple(words)
        if not 0 <= offset <= 0xFFFF or not 1 <= len(values) <= MAX_WRITE_WORDS:
            raise ValueError("FC16 range outside Modbus limits")
        if offset + len(values) > 0x10000:
            raise ValueError("FC16 address range overflow")
        payload = words_to_bytes(values)
        pdu = struct.pack(">BHHB", 16, offset, len(values), len(payload)) + payload
        with self._lock:
            response = self._exchange_locked(pdu, 16)
            if len(response) != 5 or struct.unpack(">HH", response[1:5]) != (offset, len(values)):
                self.close()
                self._mark_last_exchange_failed()
                raise ModbusTcpError("FC16 echo does not match the requested range")

    def write_control_request(self, request: ControlRequest) -> None:
        """Publish an extension mailbox; the nonzero commit token is last."""
        header = request.header_words()
        if request.operation != Operation.UPLOAD_CHUNK and request.chunk_words:
            raise ValueError("Only UPLOAD_CHUNK may write the chunk window")
        decode_control_request(
            header,
            request.chunk_payload() if request.operation == Operation.UPLOAD_CHUNK else (),
            request.settings_words,
        )
        with self._lock:
            if request.operation == Operation.UPLOAD_CHUNK:
                self._write_multiple_registers(CHUNK_HOLDING_OFFSET, request.chunk_payload())
            if request.operation == Operation.PREPARE_SETTINGS:
                self._write_multiple_registers(
                    SETTINGS_CANDIDATE_HOLDING_OFFSET, request.settings_words
                )
            self._write_multiple_registers(CONTROL_HOLDING_OFFSET, header[:31])
            try:
                self._write_multiple_registers(CONTROL_HOLDING_OFFSET + 31, (header[31],))
            except Exception as exc:
                if request.operation in (
                    Operation.PREPARE_SETTINGS,
                    Operation.COMMIT_SETTINGS,
                    Operation.CANCEL_SETTINGS,
                    Operation.RELEASE_SESSION,
                ):
                    raise SettingsRequestPublicationUncertain(
                        f"{request.operation.name} request {request.request_id} final token write outcome is uncertain"
                    ) from exc
                raise

    def read_control_result(self) -> ControlResult:
        # Markers bracket the unchanged 32-WORD payload in a single FC04
        # response. Older PLC builds return zero in the reserved marker words;
        # the decoder keeps those explicitly unsequenced for diagnostics only.
        last_torn_read: ValueError | None = None
        for attempt in range(_CONTROL_SNAPSHOT_READ_ATTEMPTS):
            words = self.read_input_registers(CONTROL_SNAPSHOT_OFFSET, CONTROL_SNAPSHOT_WORDS)
            try:
                return ControlResult.from_words(words)
            except ValueError as exc:
                if str(exc) not in {
                    "Control result snapshot generation markers mismatch",
                    "Control result snapshot generation is odd/in progress",
                }:
                    raise
                last_torn_read = exc
                if attempt + 1 < _CONTROL_SNAPSHOT_READ_ATTEMPTS:
                    time.sleep(_CONTROL_SNAPSHOT_RETRY_DELAY_S)
        assert last_torn_read is not None
        raise last_torn_read

    def read_runtime_snapshot(self) -> RuntimeSnapshot:
        words = self.read_input_registers(RUNTIME_INPUT_OFFSET, RUNTIME_WORDS)
        return RuntimeSnapshot.from_words(words)

    def read_event_journal_header(self) -> EventJournalHeader | None:
        """Read the guarded optional event journal header using FC04 only.

        A zeroed frame is the explicit compatibility signal from v54 servers.
        Only torn generation markers are retried; a malformed nonzero header
        remains an incompatibility and is surfaced to the monitor.
        """
        last_torn_read: ValueError | None = None
        for attempt in range(_EVENT_JOURNAL_READ_ATTEMPTS):
            words = self.read_input_registers(
                EVENT_JOURNAL_HEADER_INPUT_OFFSET, EVENT_JOURNAL_HEADER_WORDS
            )
            try:
                return EventJournalHeader.from_words(words)
            except EventJournalUnsupported:
                return None
            except ValueError as exc:
                if str(exc) not in {
                    "Event journal header generation markers mismatch",
                    "Event journal header generation is zero or odd/in progress",
                }:
                    raise
                last_torn_read = exc
                if attempt + 1 < _EVENT_JOURNAL_READ_ATTEMPTS:
                    time.sleep(_EVENT_JOURNAL_RETRY_DELAY_S)
        assert last_torn_read is not None
        raise last_torn_read

    def read_event_journal_records(
        self, sequences: Sequence[int]
    ) -> tuple[EventJournalRecord, ...]:
        """Read one contiguous, bounded event range, splitting at ring wrap."""
        expected = tuple(sequences)
        if not 1 <= len(expected) <= MAX_EVENT_JOURNAL_RECORDS_PER_READ:
            raise ValueError("Event journal reads must request 1..5 records")
        if any(type(sequence) is not int or not 1 <= sequence <= 0xFFFF_FFFE
               for sequence in expected):
            raise ValueError(
                "Event journal sequences must be in 1..0xFFFFFFFE"
            )
        if any(right != left + 1 for left, right in pairwise(expected)):
            raise ValueError("Event journal sequences must be contiguous")

        records: list[EventJournalRecord] = []
        index = 0
        while index < len(expected):
            first_sequence = expected[index]
            first_slot = (first_sequence - 1) % EVENT_JOURNAL_CAPACITY
            count = min(
                len(expected) - index,
                EVENT_JOURNAL_CAPACITY - first_slot,
            )
            offset = EVENT_JOURNAL_RECORD_INPUT_OFFSET + first_slot * EVENT_JOURNAL_RECORD_WORDS
            words = self.read_input_registers(
                offset, count * EVENT_JOURNAL_RECORD_WORDS
            )
            page_records = tuple(
                EventJournalRecord.from_words(
                    words[record_index * EVENT_JOURNAL_RECORD_WORDS:
                          (record_index + 1) * EVENT_JOURNAL_RECORD_WORDS],
                    expected[index + record_index],
                )
                for record_index in range(count)
            )
            records.extend(page_records)
            index += count
        return tuple(records)

    def read_calibration_profile_snapshot(self) -> CalibrationProfileSnapshot:
        """Read one independently guarded, read-only retained calibration frame."""
        last_torn_read: ValueError | None = None
        for attempt in range(_CALIBRATION_PROFILE_READ_ATTEMPTS):
            words = self.read_input_registers(
                CALIBRATION_PROFILE_INPUT_OFFSET, CALIBRATION_PROFILE_WORDS)
            try:
                return CalibrationProfileSnapshot.from_words(words)
            except ValueError as exc:
                if str(exc) not in {
                    "Calibration profile generation markers mismatch",
                    "Calibration profile generation is zero or odd/in progress",
                }:
                    raise
                last_torn_read = exc
                if attempt + 1 < _CALIBRATION_PROFILE_READ_ATTEMPTS:
                    time.sleep(_CALIBRATION_PROFILE_RETRY_DELAY_S)
        assert last_torn_read is not None
        raise last_torn_read

    def read_installation_profile_snapshot(self) -> CalibrationProfileSnapshot:
        """Read calibration and cross-check its identity against stable controls.

        Control and profile generations guard their own FC04 frames and need not
        be numerically equal. The profile is accepted only when both control
        frames retain the same semantic state and boot/calibration identity.
        """
        last_mismatch = "PLC calibration profile did not match a coherent control snapshot"
        for attempt in range(_CALIBRATION_PROFILE_READ_ATTEMPTS):
            before = self.read_control_result()
            profile = self.read_calibration_profile_snapshot()
            after = self.read_control_result()
            if (
                _settings_control_identity(before) == _settings_control_identity(after)
                and before.snapshot_generation is not None
                and after.snapshot_generation is not None
                and before.boot_id == after.boot_id == profile.boot_id
                and before.calibration_fingerprint == profile.calibration_fingerprint
                and after.calibration_fingerprint == profile.calibration_fingerprint
            ):
                return profile
            if before.boot_id != after.boot_id or before.boot_id != profile.boot_id:
                last_mismatch = "PLC rebooted while the calibration profile was being read"
            elif (
                before.calibration_fingerprint != after.calibration_fingerprint
                or before.calibration_fingerprint != profile.calibration_fingerprint
            ):
                last_mismatch = "PLC calibration changed while the profile was being read"
            elif _settings_control_identity(before) != _settings_control_identity(after):
                last_mismatch = "PLC control identity changed while the calibration profile was being read"
            if attempt + 1 < _CALIBRATION_PROFILE_READ_ATTEMPTS:
                time.sleep(_CALIBRATION_PROFILE_RETRY_DELAY_S)
        raise ModbusTcpError(last_mismatch)

    def read_settings_snapshot(self) -> SettingsSnapshot:
        """Read settings from a bracketed PLC image.

        Commissioned images require boot, session, program, calibration, and
        tool identity to agree with stable control brackets and the guarded
        runtime frame. An explicit read-only prototype path is available only
        while both control brackets and the runtime report boot ID zero and
        both control brackets report no capabilities. Each window's seqlock
        generation is local and is not compared across FC04 requests.
        """
        last_mismatch = "PLC settings did not match a coherent control/runtime snapshot"
        for attempt in range(_SETTINGS_SNAPSHOT_READ_ATTEMPTS):
            before = self.read_control_result()
            runtime = self.read_runtime_snapshot()
            raw = self.read_input_registers(SETTINGS_INPUT_OFFSET, SETTINGS_SNAPSHOT_WORDS)
            after = self.read_control_result()
            prototype_read_only = (
                before.capabilities == 0
                and before.boot_id == 0
                and after.capabilities == 0
                and after.boot_id == 0
                and runtime.boot_id == 0
            )
            if prototype_read_only:
                if raw[4:6] == (0, 0) and raw[6:64] == (0,) * 58:
                    raise ModbusTcpError(
                        "Prototype parameter data is not published by the PLC"
                    )
                return SettingsSnapshot.from_words(
                    raw,
                    received_monotonic_s=self._clock(),
                    prototype_read_only=True,
                )
            snapshot = SettingsSnapshot.from_words(raw)
            if not (before.capabilities & CAP_RETAINED_SETTINGS):
                raise ModbusTcpError("PLC has not advertised retained-settings capability")
            calibration_crc = crc32_words(snapshot.parameters.calibration_words)
            if (
                _settings_control_identity(before) == _settings_control_identity(after)
                and before.snapshot_generation is not None
                and after.snapshot_generation is not None
                and before.boot_id == runtime.boot_id == snapshot.boot_id
                and before.session_id == runtime.session_id
                and before.active_revision == runtime.program_revision
                and before.active_crc32 == runtime.image_crc32
                and before.calibration_fingerprint == runtime.calibration_fingerprint == calibration_crc
                and before.tool_fingerprint == runtime.tool_fingerprint
            ):
                return SettingsSnapshot.from_words(
                    raw,
                    received_monotonic_s=self._clock(),
                    control_generation=before.snapshot_generation,
                    runtime_generation=runtime.generation,
                    control_boot_id=before.boot_id,
                    runtime_boot_id=runtime.boot_id,
                    read_identity=SettingsReadIdentity(
                        session_id=before.session_id,
                        program_revision=before.active_revision,
                        program_crc32=before.active_crc32,
                        calibration_fingerprint=before.calibration_fingerprint,
                        tool_fingerprint=before.tool_fingerprint,
                    ),
                )
            if before.boot_id != after.boot_id or before.boot_id != runtime.boot_id or before.boot_id != snapshot.boot_id:
                last_mismatch = "PLC rebooted while the settings snapshot was being read"
            elif before.calibration_fingerprint != calibration_crc:
                last_mismatch = "PLC calibration changed while the settings snapshot was being read"
            if attempt + 1 < _SETTINGS_SNAPSHOT_READ_ATTEMPTS:
                time.sleep(_SETTINGS_SNAPSHOT_RETRY_DELAY_S)
        raise ModbusTcpError(last_mismatch)

    def read_extension_snapshot(self) -> tuple[ControlResult, RuntimeSnapshot]:
        """Read the small control result and then validate the coherent runtime image."""
        return self.read_control_result(), self.read_runtime_snapshot()
