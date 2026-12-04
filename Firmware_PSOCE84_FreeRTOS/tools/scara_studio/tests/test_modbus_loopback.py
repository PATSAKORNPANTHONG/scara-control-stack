from __future__ import annotations

import errno
import socket
import struct
import threading
import time

import pytest

from scara_studio.modbus import ModbusTcpClient, ModbusTcpError


def _is_socket_permission_denial(exc: OSError) -> bool:
    return (
        isinstance(exc, PermissionError)
        or exc.errno in {errno.EACCES, errno.EPERM, 10013}
        or getattr(exc, "winerror", None) == 10013
    )


def _recv_exact(
    sock: socket.socket,
    count: int,
    *,
    allow_clean_eof: bool = False,
    timeout_s: float = 1.5,
) -> bytes | None:
    data = bytearray()
    deadline = time.monotonic() + timeout_s
    while len(data) < count:
        try:
            part = sock.recv(count - len(data))
        except TimeoutError:
            if time.monotonic() >= deadline:
                if data:
                    raise AssertionError("Timed out during a partial Modbus/TCP frame")
                raise
            continue
        if not part:
            if allow_clean_eof and not data:
                return None
            raise AssertionError("Client closed during a Modbus/TCP frame")
        data.extend(part)
    return bytes(data)


class _Fc04LoopbackServer:
    """One-connection FC04-only server used for local socket integration tests."""

    def __init__(self, requests: tuple[tuple[int, int, tuple[int, ...]], ...]):
        self.requests = requests
        self.transaction_ids: list[int] = []
        self.accepted_connections = 0
        self.errors: list[BaseException] = []
        self._stop = threading.Event()
        self._connection_lock = threading.Lock()
        self._connection: socket.socket | None = None

        listener: socket.socket | None = None
        try:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(0.1)
        except OSError as exc:
            if listener is not None:
                listener.close()
            if _is_socket_permission_denial(exc):
                pytest.skip(f"OS denied loopback listener access: {exc}")
            raise
        assert listener is not None
        self._listener = listener
        self.port = listener.getsockname()[1]
        self._thread = threading.Thread(
            target=self._serve,
            name="modbus-fc04-loopback",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def _serve(self) -> None:
        connection: socket.socket | None = None
        try:
            while not self._stop.is_set():
                try:
                    connection, address = self._listener.accept()
                    break
                except TimeoutError:
                    continue
            if connection is None:
                return

            self.accepted_connections += 1
            if address[0] != "127.0.0.1":
                raise AssertionError(f"Unexpected non-loopback peer: {address[0]}")
            connection.settimeout(0.2)
            with self._connection_lock:
                self._connection = connection

            while not self._stop.is_set():
                try:
                    header = _recv_exact(connection, 7, allow_clean_eof=True, timeout_s=0.3)
                except TimeoutError:
                    continue
                if header is None:
                    break

                transaction_id, protocol_id, length, unit_id = struct.unpack(">HHHB", header)
                if protocol_id != 0:
                    raise AssertionError(f"Unexpected request protocol ID: {protocol_id}")
                if unit_id != 1:
                    raise AssertionError(f"Unexpected request unit ID: {unit_id}")
                if length != 6:
                    raise AssertionError(f"Unexpected FC04 request length: {length}")
                pdu = _recv_exact(connection, length - 1)
                assert pdu is not None
                if pdu[0] != 4:
                    raise AssertionError(f"Loopback server accepts FC04 only, got function {pdu[0]}")

                index = len(self.transaction_ids)
                if index >= len(self.requests):
                    raise AssertionError("Client sent more FC04 requests than expected")
                offset, count, words = self.requests[index]
                expected_pdu = struct.pack(">BHH", 4, offset, count)
                if pdu != expected_pdu:
                    raise AssertionError(f"Unexpected FC04 request PDU: {pdu.hex()}")
                self.transaction_ids.append(transaction_id)

                response_pdu = bytes((4, count * 2)) + struct.pack(f">{count}H", *words)
                response = struct.pack(">HHHB", transaction_id, 0, len(response_pdu) + 1, unit_id)
                connection.sendall(response + response_pdu)

            if not self._stop.is_set() and len(self.transaction_ids) != len(self.requests):
                raise AssertionError(
                    f"Expected {len(self.requests)} FC04 requests, received {len(self.transaction_ids)}"
                )
        except Exception as exc:  # noqa: BLE001 - forward any worker failure to the test thread.
            if not self._stop.is_set():
                self.errors.append(exc)
        finally:
            if connection is not None:
                with self._connection_lock:
                    self._connection = None
                try:
                    connection.close()
                except OSError:
                    pass
            try:
                self._listener.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        with self._connection_lock:
            connection = self._connection
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass
        self._thread.join(timeout=2.0)
        assert not self._thread.is_alive(), "Loopback Modbus server thread did not stop"


def test_fc04_real_tcp_loopback_preserves_mbap_words_and_transaction_progression():
    expected = (
        (0x0010, 2, (0x1234, 0xABCD)),
        (0x0020, 3, (0x0001, 0x8000, 0xFFFE)),
    )
    server = _Fc04LoopbackServer(expected)
    server.start()
    client = ModbusTcpClient(
        host="127.0.0.1",
        port=server.port,
        unit_id=1,
        timeout_s=1.0,
    )
    try:
        client.connect()
        assert client.read_input_registers(expected[0][0], expected[0][1]) == expected[0][2]
        assert client.connected
        assert client.read_input_registers(expected[1][0], expected[1][1]) == expected[1][2]
        assert client.connected
    except ModbusTcpError as exc:
        cause = exc.__cause__
        if isinstance(cause, OSError) and _is_socket_permission_denial(cause):
            pytest.skip(f"OS denied loopback client access: {cause}")
        raise
    finally:
        client.close()
        server.stop()

    assert server.errors == []
    assert server.accepted_connections == 1
    assert server.transaction_ids == [1, 2]
