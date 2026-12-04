from __future__ import annotations

import json
import logging
import socket
import struct
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

from scara_studio.fingerprints import calibration_fingerprint, calibration_words
from scara_studio.modbus import (
    ModbusTcpClient,
    ModbusTcpError,
    ModbusTcpExchangeUncertain,
    SettingsRequestPublicationUncertain,
)
from scara_studio.protocol import (
    CALIBRATION_PROFILE_INPUT_OFFSET,
    CALIBRATION_PROFILE_WORDS,
    CAP_RETAINED_SETTINGS,
    SETTINGS_CANDIDATE_HOLDING_OFFSET,
    SETTINGS_CANDIDATE_WORDS,
    SETTINGS_INPUT_OFFSET,
    SETTINGS_SNAPSHOT_WORDS,
    ControlRequest,
    Operation,
    crc32_words,
)


class FakeSocket:
    def __init__(self):
        self.responses = bytearray()
        self.sent = []
        self.closed = False
        self.input_words = {}
        self.raise_exception = False
        self.response_mutator = None
        self.socket_options = []
        self.blocking = True

    def settimeout(self, _timeout):
        self.blocking = True

    def setblocking(self, blocking):
        self.blocking = blocking

    def setsockopt(self, level, option, value):
        self.socket_options.append((level, option, value))

    def sendall(self, request):
        self.sent.append(bytes(request))
        transaction, protocol, _length, unit = struct.unpack(">HHHB", request[:7])
        assert protocol == 0
        pdu = request[7:]
        function = pdu[0]
        if self.raise_exception:
            response_pdu = bytes((function | 0x80, 2))
        elif function == 16:
            start, count = struct.unpack(">HH", pdu[1:5])
            response_pdu = struct.pack(">BHH", 16, start, count)
        elif function == 4:
            start, count = struct.unpack(">HH", pdu[1:5])
            words = self.input_words.get(start, [0] * count)
            assert len(words) == count
            payload = struct.pack(f">{count}H", *words)
            response_pdu = bytes((4, len(payload))) + payload
        else:
            response_pdu = bytes((function | 0x80, 1))
        response = struct.pack(">HHHB", transaction, 0, len(response_pdu) + 1, unit) + response_pdu
        if self.response_mutator is not None:
            response = self.response_mutator(response)
        self.responses.extend(response)

    def recv(self, count):
        part = bytes(self.responses[:count])
        del self.responses[:count]
        return part

    def shutdown(self, _how):
        pass

    def close(self):
        self.closed = True


class IncrementalFakeSocket:
    """Socket double that forces partial progress and would-block boundaries."""

    def __init__(self, *, input_words=None, no_response=False, response_mutator=None):
        self.outbound = bytearray()
        self.responses = bytearray()
        self.closed = False
        self.blocking = True
        self.input_words = input_words or {}
        self.no_response = no_response
        self.response_mutator = response_mutator
        self.block_send_next = True
        self.block_recv_next = False
        self.sent_adus = 0
        self.response_bytes_read = 0
        self.socket_options = []

    def settimeout(self, _timeout):
        self.blocking = True

    def setblocking(self, blocking):
        self.blocking = blocking

    def setsockopt(self, level, option, value):
        self.socket_options.append((level, option, value))

    def fileno(self):
        return 77

    def send(self, data):
        if self.block_send_next:
            self.block_send_next = False
            raise BlockingIOError()
        self.block_send_next = True
        part = bytes(data[:3])
        self.outbound.extend(part)
        if len(self.outbound) >= 7:
            _tid, _protocol, mbap_length, _unit = struct.unpack(">HHHB", self.outbound[:7])
            if len(self.outbound) >= 6 + mbap_length and not self.sent_adus:
                self.sent_adus += 1
                if not self.no_response:
                    self._make_response(mbap_length)
        return len(part)

    def _make_response(self, mbap_length):
        transaction, _protocol, _length, unit = struct.unpack(">HHHB", self.outbound[:7])
        request_pdu = bytes(self.outbound[7 : 6 + mbap_length])
        function = request_pdu[0]
        if function in {3, 4}:
            offset, count = struct.unpack(">HH", request_pdu[1:5])
            words = self.input_words.get(offset, tuple(range(count)))
            payload = struct.pack(f">{count}H", *words)
            response_pdu = bytes((function, len(payload))) + payload
        elif function in {5, 6}:
            response_pdu = request_pdu
        else:
            response_pdu = bytes((16,)) + request_pdu[1:5]
        response = struct.pack(">HHHB", transaction, 0, len(response_pdu) + 1, unit) + response_pdu
        if self.response_mutator is not None:
            response = self.response_mutator(response)
        self.responses.extend(response)

    def recv(self, count):
        if self.block_recv_next:
            self.block_recv_next = False
            raise BlockingIOError()
        if not self.responses:
            raise BlockingIOError()
        self.block_recv_next = True
        part = bytes(self.responses[: min(count, 2)])
        del self.responses[: len(part)]
        self.response_bytes_read += len(part)
        return part

    def shutdown(self, _how):
        pass

    def close(self):
        self.closed = True


def _pump_to_completion(client, *, limit=100):
    for _ in range(limit):
        response = client.pump_exchange()
        if response is not None:
            return response
    raise AssertionError("Incremental Modbus exchange did not complete")


def test_incremental_fc04_handles_partial_send_header_and_body_and_restores_sync_mode():
    sock = IncrementalFakeSocket(input_words={0x10: (0x1234, 0xABCD)})
    client = ModbusTcpClient(connection_factory=lambda *_: sock, timeout_s=0.5)
    client.connect()

    assert client.fileno() == 77
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1) in sock.socket_options
    tid = client.begin_exchange(struct.pack(">BHH", 4, 0x10, 2), 4)
    assert tid == 1
    assert client.pending
    assert client.pending_io_interest == frozenset({"write"})
    assert client.pending_deadline_s is not None
    with pytest.raises(ModbusTcpError, match="already pending"):
        client.begin_exchange(struct.pack(">BHH", 4, 0, 1), 4)
    with pytest.raises(ModbusTcpError, match="synchronous exchange"):
        client.read_input_registers(0, 1)

    response = None
    saw_partial_header = False
    saw_partial_body = False
    expected_response_bytes = 7 + 2 + 4
    for _ in range(100):
        response = client.pump_exchange()
        received = sock.response_bytes_read
        saw_partial_header |= 0 < received < 7
        saw_partial_body |= 7 < received < expected_response_bytes
        if response is not None:
            break

    assert response == bytes((4, 4, 0x12, 0x34, 0xAB, 0xCD))
    assert saw_partial_header and saw_partial_body
    assert sock.sent_adus == 1
    assert not client.pending
    assert client.pending_io_interest == frozenset()
    assert client.pending_deadline_s is None
    assert sock.blocking
    assert not sock.closed
    assert client.last_exchange.transaction_id == tid
    assert not client.last_exchange.failed


@pytest.mark.parametrize(
    ("pdu", "function", "expected"),
    [
        (struct.pack(">BHH", 3, 0x20, 2), 3, bytes((3, 4, 0, 0, 0, 1))),
        (struct.pack(">BHH", 5, 7, 0xFF00), 5, struct.pack(">BHH", 5, 7, 0xFF00)),
        (struct.pack(">BHH", 6, 8, 0x1234), 6, struct.pack(">BHH", 6, 8, 0x1234)),
        (
            struct.pack(">BHHBHH", 16, 9, 2, 4, 0x1234, 0xABCD),
            16,
            struct.pack(">BHH", 16, 9, 2),
        ),
    ],
)
def test_incremental_exchange_supports_read_and_write_function_pdus(pdu, function, expected):
    sock = IncrementalFakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    client.begin_exchange(pdu, function)

    assert _pump_to_completion(client) == expected
    assert sock.sent_adus == 1
    assert not client.pending
    assert not client.last_exchange.failed
    client.close()


def test_incremental_mismatched_tid_closes_stream_without_replay():
    def change_transaction_id(packet):
        return bytes((packet[0] ^ 0x01,)) + packet[1:]

    sock = IncrementalFakeSocket(response_mutator=change_transaction_id)
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    client.begin_exchange(struct.pack(">BHH", 4, 0, 1), 4)

    with pytest.raises(ModbusTcpError, match="transaction/protocol/unit mismatch"):
        _pump_to_completion(client)

    assert sock.sent_adus == 1
    assert sock.closed
    assert not client.connected
    assert not client.pending


def test_incremental_write_timeout_reports_uncertain_outcome_without_replay():
    now = [4.0]
    sock = IncrementalFakeSocket(no_response=True)
    client = ModbusTcpClient(
        connection_factory=lambda *_: sock,
        timeout_s=0.25,
        clock=lambda: now[0],
    )
    client.connect()
    client.begin_exchange(struct.pack(">BHH", 6, 12, 0xABCD), 6)

    for _ in range(100):
        if client.pending_io_interest == frozenset({"read"}):
            break
        assert client.pump_exchange() is None
    assert client.pending_io_interest == frozenset({"read"})
    assert sock.sent_adus == 1

    now[0] = client.pending_deadline_s + 0.001
    with pytest.raises(ModbusTcpExchangeUncertain, match="outcome is uncertain"):
        client.pump_exchange()

    assert sock.sent_adus == 1
    assert sock.closed
    assert not client.pending
    assert client.last_exchange.failed


def test_incremental_bad_write_echo_is_uncertain_after_complete_send():
    def corrupt_echo(packet):
        return packet[:11] + bytes((packet[11] ^ 1,)) + packet[12:]

    sock = IncrementalFakeSocket(response_mutator=corrupt_echo)
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    client.begin_exchange(struct.pack(">BHH", 6, 3, 0x1234), 6)

    with pytest.raises(ModbusTcpExchangeUncertain, match="outcome is uncertain"):
        _pump_to_completion(client)

    assert sock.sent_adus == 1
    assert sock.closed
    assert not client.pending


def test_no_socket_until_explicit_connect_and_endpoint_default():
    created = []

    def factory(address, timeout):
        created.append((address, timeout))
        return FakeSocket()

    client = ModbusTcpClient(connection_factory=factory)
    assert not client.connected
    assert not created
    client.connect()
    assert client.connected
    assert client.unit_id == 255
    assert created[0][0] == ("127.0.0.1", 1503)
    client.close()
    assert not client.connected

    with pytest.raises(ValueError, match="Invalid Modbus TCP endpoint"):
        ModbusTcpClient(unit_id=0)


def test_exchange_timing_is_correlated_bounded_and_logged_only_when_slow(caplog):
    now = [0.0]

    class TimedSocket(FakeSocket):
        def sendall(self, request):
            super().sendall(request)
            now[0] += 0.005

        def recv(self, count):
            part = super().recv(count)
            now[0] += 0.008
            return part

    sock = TimedSocket()
    sock.input_words[48] = [0x1234, 0xABCD]
    client = ModbusTcpClient(
        connection_factory=lambda *_: sock,
        clock=lambda: now[0],
    )
    client._transaction_id = 0x1234
    client.connect()

    with caplog.at_level(logging.INFO):
        assert client.read_input_registers(48, 2) == (0x1234, 0xABCD)

    exchange = client.last_exchange
    assert exchange.transaction_id == 0x1235
    assert struct.unpack(">H", sock.sent[0][:2])[0] == exchange.transaction_id
    assert exchange.unit_id == 255
    assert exchange.function == 4
    assert exchange.sendall_ms == pytest.approx(5.0)
    assert exchange.response_ms == pytest.approx(16.0)
    assert exchange.response_header_wait_ms == pytest.approx(8.0)
    assert exchange.response_body_wait_ms == pytest.approx(8.0)
    assert exchange.total_ms == pytest.approx(21.0)
    assert not exchange.failed
    assert "tid=1235" in caplog.text
    assert "unit=255" in caplog.text
    assert "function=4" in caplog.text
    assert "sendall_ms=5.000" in caplog.text
    assert "response_ms=16.000" in caplog.text
    assert "total_ms=21.000" in caplog.text
    assert "response_header_wait_ms=8.000" in caplog.text
    assert "response_body_wait_ms=8.000" in caplog.text
    assert "1234" not in caplog.text
    assert "43981" not in caplog.text
    assert "offset=48" not in caplog.text
    with pytest.raises(FrozenInstanceError):
        exchange.total_ms = 0.0

    client.close()


def test_exchange_timing_does_not_log_fast_success(caplog):
    sock = FakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock, clock=lambda: 1.0)
    client.connect()

    with caplog.at_level(logging.INFO):
        assert client.read_input_registers(48, 1) == (0,)

    assert client.last_exchange.total_ms == 0.0
    assert not client.last_exchange.failed
    assert caplog.text == ""
    client.close()


def test_exchange_body_receive_failure_records_and_logs_timing(caplog):
    now = [0.0]

    class ReceiveFailureSocket(FakeSocket):
        receive_calls = 0

        def sendall(self, request):
            super().sendall(request)
            now[0] += 0.005

        def recv(self, count):
            if self.receive_calls == 0:
                self.receive_calls += 1
                part = super().recv(count)
                now[0] += 0.008
                return part
            now[0] += 0.008
            raise OSError("receive failed")

    sock = ReceiveFailureSocket()
    client = ModbusTcpClient(
        connection_factory=lambda *_: sock,
        clock=lambda: now[0],
    )
    client.connect()

    with caplog.at_level(logging.INFO), pytest.raises(
        ModbusTcpError, match="exchange failed"
    ):
        client.read_input_registers(48, 2)

    exchange = client.last_exchange
    assert exchange.transaction_id == 1
    assert exchange.unit_id == 255
    assert exchange.function == 4
    assert exchange.sendall_ms == pytest.approx(5.0)
    assert exchange.response_ms == pytest.approx(16.0)
    assert exchange.response_header_wait_ms == pytest.approx(8.0)
    assert exchange.response_body_wait_ms == pytest.approx(8.0)
    assert exchange.total_ms == pytest.approx(21.0)
    assert exchange.failed
    assert "Modbus exchange failed" in caplog.text
    assert "tid=0001" in caplog.text
    assert "unit=255" in caplog.text
    assert "function=4" in caplog.text
    assert "sendall_ms=5.000" in caplog.text
    assert "response_ms=16.000" in caplog.text
    assert "total_ms=21.000" in caplog.text
    assert "response_header_wait_ms=8.000" in caplog.text
    assert "response_body_wait_ms=8.000" in caplog.text
    assert "offset=48" not in caplog.text
    assert sock.closed
    assert not client.connected


def test_socket_is_closed_if_setup_fails_after_connect():
    class SocketSetupFailure(FakeSocket):
        def settimeout(self, _timeout):
            raise OSError("timeout setup failed")

    sock = SocketSetupFailure()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)

    with pytest.raises(ModbusTcpError, match="timeout setup failed"):
        client.connect()

    assert sock.closed
    assert not client.connected


def test_upload_mailbox_write_order_commit_token_is_last():
    sock = FakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    request = ControlRequest(Operation.UPLOAD_CHUNK, 5, session_id=2, boot_id=3,
                            upload_id=4, total_image_words=40, chunk_index=0,
                            chunk_words=tuple(range(40)), commit_token=17)
    client.write_control_request(request)
    decoded = []
    for packet in sock.sent:
        pdu = packet[7:]
        assert pdu[0] == 16
        start, count = struct.unpack(">HH", pdu[1:5])
        decoded.append((start, count))
    assert decoded == [(256, 40), (128, 31), (159, 1)]
    assert struct.unpack(">H", sock.sent[-1][-2:])[0] == 17
    client.close()


def test_prepare_settings_writes_candidate_before_header_and_commit_token():
    fixture_path = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    payload = tuple(fixture["candidate_payload_words"])
    sock = FakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    request = ControlRequest(
        Operation.PREPARE_SETTINGS,
        19,
        session_id=8,
        boot_id=fixture["boot_id"],
        upload_id=77,
        program_revision=fixture["base_settings_crc32"],
        total_image_words=SETTINGS_CANDIDATE_WORDS,
        image_crc32=fixture["candidate_settings_crc32"],
        parameter=1,
        commit_token=9,
        settings_words=payload,
    )
    client.write_control_request(request)
    ranges = []
    for packet in sock.sent:
        pdu = packet[7:]
        assert pdu[0] == 16
        start, count = struct.unpack(">HH", pdu[1:5])
        ranges.append((start, count))
    assert ranges == [
        (SETTINGS_CANDIDATE_HOLDING_OFFSET, SETTINGS_CANDIDATE_WORDS),
        (128, 31),
        (159, 1),
    ]
    assert struct.unpack(">H", sock.sent[0][-2:])[0] == payload[-1]
    assert struct.unpack(">H", sock.sent[-1][-2:])[0] == request.commit_token
    client.close()


def test_settings_final_token_transport_timeout_is_marked_uncertain():
    class TokenFailureClient(ModbusTcpClient):
        def __init__(self):
            super().__init__()
            self.writes = []

        def _write_multiple_registers(self, offset, words):
            self.writes.append((offset, tuple(words)))
            if offset == 159:
                raise ModbusTcpError("lost final token response")

    fixture_path = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    client = TokenFailureClient()
    request = ControlRequest(
        Operation.PREPARE_SETTINGS,
        19,
        session_id=8,
        boot_id=fixture["boot_id"],
        upload_id=77,
        program_revision=fixture["base_settings_crc32"],
        total_image_words=58,
        image_crc32=fixture["candidate_settings_crc32"],
        parameter=1,
        commit_token=9,
        settings_words=tuple(fixture["candidate_payload_words"]),
    )
    with pytest.raises(SettingsRequestPublicationUncertain, match="outcome is uncertain"):
        client.write_control_request(request)
    assert [offset for offset, _ in client.writes] == [160, 128, 159]


def test_settings_snapshot_reader_brackets_all_windows_and_checks_capability():
    fixture_path = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    calibration_crc = fixture["base_calibration_crc32"]

    class SettingsReader(ModbusTcpClient):
        def __init__(
            self,
            capabilities=CAP_RETAINED_SETTINGS,
            *,
            control_generations=None,
            runtime_generation=None,
            active_revisions=(0, 0),
            runtime_revision=0,
            runtime_tool_fingerprint=0,
            settings_words=None,
        ):
            super().__init__(clock=lambda: 123.5)
            self.capabilities = capabilities
            self.reads = []
            self.control_reads = 0
            self.control_generations = control_generations or (
                fixture["snapshot_generation"], fixture["snapshot_generation"]
            )
            self.runtime_generation = runtime_generation or fixture["snapshot_generation"]
            self.active_revisions = active_revisions
            self.runtime_revision = runtime_revision
            self.runtime_tool_fingerprint = runtime_tool_fingerprint
            self.settings_words = settings_words or fixture["snapshot_words"]

        def read_control_result(self):
            self.reads.append(("control",))
            self.control_reads += 1
            bracket_index = min(self.control_reads - 1, 1)
            return SimpleNamespace(
                capabilities=self.capabilities,
                snapshot_generation=self.control_generations[bracket_index],
                boot_id=fixture["boot_id"],
                session_id=0,
                latest_nonheartbeat_request_id=0,
                result=0,
                reason=0,
                staging_upload_id=0,
                next_chunk_index=0,
                received_words=0,
                active_revision=self.active_revisions[bracket_index],
                active_crc32=0,
                calibration_fingerprint=calibration_crc,
                tool_fingerprint=0,
                command_owner=0,
                heartbeat_token=0,
                upload_state=0,
                # This countdown naturally changes between bracket reads.
                lease_remaining_ms=1000 - self.control_reads,
            )

        def read_runtime_snapshot(self):
            self.reads.append(("runtime",))
            return SimpleNamespace(
                generation=self.runtime_generation,
                boot_id=fixture["boot_id"],
                session_id=0,
                program_revision=self.runtime_revision,
                image_crc32=0,
                calibration_fingerprint=calibration_crc,
                tool_fingerprint=self.runtime_tool_fingerprint,
            )

        def read_input_registers(self, offset, count):
            self.reads.append((offset, count))
            assert (offset, count) == (SETTINGS_INPUT_OFFSET, SETTINGS_SNAPSHOT_WORDS)
            return tuple(self.settings_words)

    reader = SettingsReader()
    snapshot = reader.read_settings_snapshot()
    assert snapshot.received_monotonic_s == 123.5
    assert reader.reads == [
        ("control",),
        ("runtime",),
        (SETTINGS_INPUT_OFFSET, SETTINGS_SNAPSHOT_WORDS),
        ("control",),
    ]
    with pytest.raises(ModbusTcpError, match="has not advertised"):
        SettingsReader(capabilities=0).read_settings_snapshot()

    # Each FC04 window has a valid local seqlock, but independently sampled
    # windows need not expose the same numeric generation.
    reader = SettingsReader(control_generations=(44, 48), runtime_generation=46)
    snapshot = reader.read_settings_snapshot()
    assert snapshot.generation == 42
    assert snapshot.control_generation == 44
    assert snapshot.runtime_generation == 46
    assert snapshot.received_monotonic_s == 123.5
    assert snapshot.read_identity is not None
    assert snapshot.read_identity.session_id == 0
    assert snapshot.read_identity.program_revision == 0
    assert snapshot.read_identity.program_crc32 == 0
    assert snapshot.read_identity.calibration_fingerprint == calibration_crc
    assert snapshot.read_identity.tool_fingerprint == 0
    assert snapshot.is_control_runtime_coherent

    # Matching boot/calibration is insufficient if the semantic program
    # identity changes between C1 and C2.
    reader = SettingsReader(
        control_generations=(44, 48),
        runtime_generation=46,
        active_revisions=(5, 6),
        runtime_revision=5,
    )
    with pytest.raises(ModbusTcpError, match="coherent control/runtime"):
        reader.read_settings_snapshot()
    assert len(reader.reads) == 4 * 5

    reader = SettingsReader(runtime_tool_fingerprint=1)
    with pytest.raises(ModbusTcpError, match="coherent control/runtime"):
        reader.read_settings_snapshot()
    assert len(reader.reads) == 4 * 5

    torn_settings = list(fixture["snapshot_words"])
    torn_settings[64] = 44
    reader = SettingsReader(settings_words=torn_settings)
    with pytest.raises(ValueError, match="generation markers mismatch"):
        reader.read_settings_snapshot()


def test_fc04_limits_and_modbus_exception():
    sock = FakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    with pytest.raises(ValueError, match="FC04"):
        client.read_input_registers(0, 126)
    client.connect()
    assert client.read_input_registers(0, 3) == (0, 0, 0)
    sock.raise_exception = True
    with pytest.raises(ModbusTcpError, match="exception code 2"):
        client.read_input_registers(0, 3)
    client.close()


@pytest.mark.parametrize("response_unit_id", [0, 255])
def test_configured_unit_id_one_rejects_zero_and_255_responses(response_unit_id):
    sock = FakeSocket()
    client = ModbusTcpClient(unit_id=1, connection_factory=lambda *_: sock)
    client.connect()
    sock.response_mutator = lambda packet: packet[:6] + bytes((response_unit_id,)) + packet[7:]

    with pytest.raises(ModbusTcpError, match="transaction/protocol/unit mismatch"):
        client.read_input_registers(0, 1)

    assert sock.closed
    assert not client.connected


@pytest.mark.parametrize(
    ("function", "mutator", "message"),
    [
        (4, lambda packet: bytes((packet[0] ^ 0x01,)) + packet[1:], "transaction/protocol/unit mismatch"),
        (4, lambda packet: packet[:2] + bytes((packet[2] ^ 0x01,)) + packet[3:], "transaction/protocol/unit mismatch"),
        (4, lambda packet: packet[:6] + bytes((packet[6] ^ 0x01,)) + packet[7:], "transaction/protocol/unit mismatch"),
        (4, lambda packet: packet[:6] + b"\x00" + packet[7:], "transaction/protocol/unit mismatch"),
        (4, lambda packet: packet[:6] + b"\x01" + packet[7:], "transaction/protocol/unit mismatch"),
        (4, lambda packet: packet[:4] + b"\x00\x01" + packet[6:], "response length is invalid"),
        (4, lambda packet: packet[:7] + bytes((5,)) + packet[8:], "Unexpected Modbus function"),
        (4, lambda packet: packet[:-1], "Peer closed"),
        (4, lambda packet: packet[:8] + bytes((packet[8] - 1,)) + packet[9:], "byte count mismatch"),
        (16, lambda packet: packet[:9] + bytes((packet[9] ^ 0x01,)) + packet[10:], "echo does not match"),
    ],
)
def test_malformed_response_closes_socket(function, mutator, message):
    sock = FakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    sock.response_mutator = mutator

    with pytest.raises(ModbusTcpError, match=message):
        if function == 4:
            client.read_input_registers(0, 1)
        else:
            client._write_multiple_registers(0, (0x1234,))

    assert sock.closed
    assert not client.connected


def test_fragmented_response_obeys_one_total_exchange_deadline():
    now = [0.0]

    class SlowFragmentSocket(FakeSocket):
        def __init__(self):
            super().__init__()
            self.timeouts = []

        def settimeout(self, timeout):
            self.timeouts.append(timeout)

        def recv(self, count):
            now[0] += 0.2
            return super().recv(min(count, 1))

    sock = SlowFragmentSocket()
    client = ModbusTcpClient(
        connection_factory=lambda *_: sock,
        timeout_s=1.0,
        clock=lambda: now[0],
    )
    client.connect()
    sock.timeouts.clear()

    with pytest.raises(ModbusTcpError, match="total deadline"):
        client.read_input_registers(0, 1)

    exchange = client.last_exchange
    assert exchange.response_ms == pytest.approx(1000.0)
    assert exchange.response_header_wait_ms == pytest.approx(1000.0)
    assert exchange.response_body_wait_ms is None
    assert sock.closed
    assert not client.connected
    assert sock.timeouts[1:] == pytest.approx([1.0, 0.8, 0.6, 0.4, 0.2])


def test_valid_modbus_exception_keeps_framed_connection_open():
    sock = FakeSocket()
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    sock.raise_exception = True

    with pytest.raises(ModbusTcpError, match="exception code 2"):
        client.read_input_registers(0, 1)

    assert not sock.closed
    assert client.connected
    client.close()


def test_read_snapshot_checks_the_generation_markers():
    sock = FakeSocket()
    control = [0] * 32
    control[0:2] = [0x5356, 1]
    control[2:6] = [0, 256, 24, 120]
    control[6:10] = [0, 7, 0, 9]
    control[29] = 1000
    runtime = [0] * 64
    runtime[0:2] = [0x5254, 1]
    runtime[2:4] = [0, 22]
    runtime[52:54] = [0x0004, 0xA005]
    runtime[58:60] = [0x0001, 24]
    runtime[62:64] = [0, 22]
    # Control result now includes coherent start/end markers in the same FC04
    # read; generation 2 is even and committed.
    sock.input_words[126] = [0, 2, *control, 0, 2]
    sock.input_words[256] = runtime
    client = ModbusTcpClient(connection_factory=lambda *_: sock)
    client.connect()
    result, snapshot = client.read_extension_snapshot()
    assert result.boot_id == 7
    assert result.session_id == 9
    assert result.snapshot_generation == 2
    assert struct.unpack(">HH", sock.sent[0][8:12]) == (126, 36)
    assert snapshot.generation == 22
    assert snapshot.digital_inputs == 0xA005
    assert snapshot.di_quality == 0x0001
    assert snapshot.di_age_ms == 24
    assert snapshot.di_fresh
    sock.input_words[256][63] = 23
    with pytest.raises(ValueError, match="torn"):
        client.read_runtime_snapshot()
    client.close()


def test_control_result_reader_retries_only_torn_generation_frames():
    fixture_path = (Path(__file__).resolve().parents[3] / "docs"
                    / "scara_visual_programming" / "fixtures" / "control_result_v1.json")
    payload = tuple(json.loads(fixture_path.read_text(encoding="utf-8"))["cases"][1]["words"])
    mismatched = [0, 2, *payload, 0, 4]
    committed = [0, 2, *payload, 0, 2]

    class SnapshotReader(ModbusTcpClient):
        def __init__(self, frames):
            super().__init__()
            self.frames = list(frames)
            self.requests = []

        def read_input_registers(self, offset, count):
            self.requests.append((offset, count))
            return tuple(self.frames.pop(0))

    client = SnapshotReader((mismatched, committed))
    result = client.read_control_result()
    assert result.snapshot_generation == 2
    assert client.requests == [(126, 36), (126, 36)]

    client = SnapshotReader((mismatched, mismatched, mismatched))
    with pytest.raises(ValueError, match="markers mismatch"):
        client.read_control_result()
    assert client.requests == [(126, 36)] * 3

    # A malformed/unsupported payload is not a scan race and must not be retried.
    invalid_payload = list(payload)
    invalid_payload[0] = 0
    client = SnapshotReader(([0, 2, *invalid_payload, 0, 2], committed))
    with pytest.raises(ValueError, match="magic/version"):
        client.read_control_result()
    assert client.requests == [(126, 36)]


def _sample_calibration_profile_vector():
    config = {
        "link1_cm": 12.054, "link2_cm": 12.020,
        "motor_counts_per_rev": 16384.0, "gear_j1": 30.044, "gear_j2": 30.044,
        "zero_j1_count": -54000, "zero_j2_count": 197000,
        "j1_count_sign": -1, "j2_count_sign": -1,
        "j1_min_deg": -30.0005, "j1_max_deg": 180.0,
        "j2_min_deg": -120.0, "j2_max_deg": 120.0,
        "j2_comp_enabled": True, "j1_comp_reference_count": -123060,
        "j2_compensation_count": -21000, "z_pitch_mm": 8.0, "z_gear": 2.0,
        "z_zero_count": 700000, "z_count_sign": 1, "z_min_count": 0,
        "z_max_count": 700000, "home_offset_counts": [-54000, 197000, 700000],
        "synchronized_arrival": True,
    }
    return calibration_words(config), calibration_fingerprint(config)


def _profile_frame(generation, boot_id, fingerprint, vector):
    def u32_words(value):
        return value >> 16, value & 0xFFFF

    return (*u32_words(generation), *u32_words(boot_id), *u32_words(fingerprint), *vector,
            *u32_words(generation))


def _control_frame(generation, boot_id, fingerprint):
    def u32_words(value):
        return value >> 16, value & 0xFFFF

    payload = [0] * 32
    payload[0:6] = [0x5356, 1, 0, 256, 24, 120]
    payload[6:8] = u32_words(boot_id)
    payload[24:26] = u32_words(fingerprint)
    return (*u32_words(generation), *payload, *u32_words(generation))


class ProfileFrameReader(ModbusTcpClient):
    def __init__(self, frames_by_offset):
        super().__init__()
        self.frames_by_offset = {offset: list(frames) for offset, frames in frames_by_offset.items()}
        self.requests = []

    def read_input_registers(self, offset, count):
        self.requests.append((offset, count))
        frames = self.frames_by_offset[offset]
        return tuple(frames.pop(0))


def test_calibration_profile_snapshot_validates_crc_and_full_width():
    from scara_studio.protocol import CalibrationProfileSnapshot

    vector, fingerprint = _sample_calibration_profile_vector()
    frame = _profile_frame(42, 0x12345678, fingerprint, vector)
    snapshot = CalibrationProfileSnapshot.from_words(frame)

    assert len(frame) == CALIBRATION_PROFILE_WORDS
    assert snapshot.generation == 42
    assert snapshot.boot_id == 0x12345678
    assert snapshot.calibration_fingerprint == fingerprint
    assert snapshot.calibration_words == vector
    assert crc32_words(snapshot.calibration_words) == fingerprint

    corrupt = list(frame)
    corrupt[10] ^= 1
    with pytest.raises(ValueError, match="CRC mismatch"):
        CalibrationProfileSnapshot.from_words(corrupt)


def test_profile_reader_retries_a_torn_frame_but_not_invalid_calibration():
    vector, fingerprint = _sample_calibration_profile_vector()
    valid = _profile_frame(42, 0x12345678, fingerprint, vector)
    torn = list(valid)
    torn[-1] = 44
    client = ProfileFrameReader({CALIBRATION_PROFILE_INPUT_OFFSET: [torn, valid]})

    snapshot = client.read_calibration_profile_snapshot()

    assert snapshot.generation == 42
    assert client.requests == [(CALIBRATION_PROFILE_INPUT_OFFSET, CALIBRATION_PROFILE_WORDS)] * 2

    invalid = list(valid)
    invalid[10] ^= 1
    client = ProfileFrameReader({CALIBRATION_PROFILE_INPUT_OFFSET: [invalid, valid]})
    with pytest.raises(ValueError, match="CRC mismatch"):
        client.read_calibration_profile_snapshot()
    assert client.requests == [(CALIBRATION_PROFILE_INPUT_OFFSET, CALIBRATION_PROFILE_WORDS)]


def test_installation_profile_accepts_independently_coherent_frame_generations():
    vector, fingerprint = _sample_calibration_profile_vector()
    control2 = _control_frame(2, 0x12345678, fingerprint)
    control4 = _control_frame(4, 0x12345678, fingerprint)
    profile4 = _profile_frame(4, 0x12345678, fingerprint, vector)
    client = ProfileFrameReader({
        126: [control2, control4],
        CALIBRATION_PROFILE_INPUT_OFFSET: [profile4],
    })

    snapshot = client.read_installation_profile_snapshot()

    assert snapshot.generation == 4
    assert snapshot.boot_id == 0x12345678
    assert client.requests == [
        (126, 36), (CALIBRATION_PROFILE_INPUT_OFFSET, CALIBRATION_PROFILE_WORDS), (126, 36),
    ]


def test_installation_profile_rejects_control_semantic_change_between_brackets():
    vector, fingerprint = _sample_calibration_profile_vector()
    control_before = _control_frame(2, 0x12345678, fingerprint)
    control_after = list(_control_frame(4, 0x12345678, fingerprint))
    control_after[22] = 1  # Active program revision changed while reading.
    profile = _profile_frame(6, 0x12345678, fingerprint, vector)
    client = ProfileFrameReader({
        126: [control_before, tuple(control_after)] * 5,
        CALIBRATION_PROFILE_INPUT_OFFSET: [profile] * 5,
    })

    with pytest.raises(ModbusTcpError, match="control identity changed"):
        client.read_installation_profile_snapshot()

    assert len(client.requests) == 15


def test_installation_profile_read_fails_when_calibration_changes_mid_read():
    vector, fingerprint = _sample_calibration_profile_vector()
    control_before = _control_frame(2, 0x12345678, fingerprint)
    changed = fingerprint ^ 0x10
    control_after = _control_frame(4, 0x12345678, changed)
    profile = _profile_frame(2, 0x12345678, fingerprint, vector)
    client = ProfileFrameReader({
        126: [control_before, control_after] * 5,
        CALIBRATION_PROFILE_INPUT_OFFSET: [profile] * 5,
    })

    with pytest.raises(ModbusTcpError, match="calibration changed"):
        client.read_installation_profile_snapshot()

    assert len(client.requests) == 15

