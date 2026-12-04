from __future__ import annotations

import math
import logging
import struct
from dataclasses import replace
from types import SimpleNamespace

import pytest

from scara_studio.psoc_direct import (
    CMD_ENABLE,
    CMD_HOME_OFFSET,
    CMD_MOVE_J,
    CMD_READ_HOME_CONFIG,
    CMD_RESET_FAULT,
    CMD_STOP,
    DIRECT_INPUT_WORDS,
    DirectPsocClient,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
    DO_RELAY_SYNC_READY,
    FEEDBACK_MAX_AGE_MS,
    HOME_CONFIG_WORDS,
    MOTION_BASE_HR,
    MOTION_DISPATCHING,
    MOTION_DONE,
    MOTION_EXECUTING,
    MOTION_FAULT,
    MOTION_FAULT_RTU,
    MOTION_IDLE,
    MOTION_STOPPING,
    PLC_WATCHDOG_HEARTBEAT_HR,
    PLC_WATCHDOG_TIMEOUT_MS,
    PRE_POLL_HEARTBEAT_RESPONSE_BUDGET_MS,
    _i32,
)
from scara_studio.modbus import ModbusTcpError


def put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def put_i32(words: list[int], offset: int, value: int) -> None:
    put_u32(words, offset, value & 0xFFFF_FFFF)


def valid_words() -> list[int]:
    words = [0] * 125
    words[80] = 7
    words[99] = 0x0007
    for index in (91, 92, 93):
        words[index] = 20
    words[120] = 35
    put_i32(words, 100, -12345)
    put_i32(words, 102, 23456)
    put_i32(words, 104, -34567)
    return words


class FakeDirectClient:
    def __init__(self, clock):
        self.connected = True
        self.clock = clock
        self.words = valid_words()
        self.ao_commands = (1000, 2000, 12000, 16000)
        self.accepted_sequence = 40
        self.motion_state = 0
        self.motion_fault = 0
        self.active_command = 0
        self.mailbox_sequence = 900
        self.connection_generation = 1
        self.timeout_s = 1.0
        self.home_config_words = (0, 0, 0, 0)
        self.holding_register_reads = []
        self.fc04_elapsed_ms = None
        self.fc03_elapsed_ms = None
        self.snapshot_reads = []
        self.events = []
        self.register_writes: list[tuple[int, int]] = []
        self.heartbeat_write_times: list[float] = []
        self.coil_writes: list[tuple[int, bool]] = []
        self.command_writes: list[tuple[int, list[int]]] = []
        self.fail_next_command_write = False
        self.fail_next_heartbeat = False
        self.before_snapshot_return = None
        self.after_heartbeat_return = None
        self.after_command_return = None

    def read_snapshot(
        self,
        *,
        include_ao_commands=True,
        cached_ao_commands=None,
        cached_ao_commands_received_monotonic_s=None,
    ):
        self.snapshot_reads.append((include_ao_commands, cached_ao_commands))
        self.events.append(("snapshot", include_ao_commands))
        if self.before_snapshot_return is not None:
            self.before_snapshot_return()
        words = list(self.words)
        words[96] = self.accepted_sequence
        words[97] = self.motion_state
        words[98] = self.motion_fault
        words[113] = self.active_command
        words[121:125] = self.home_config_words
        if include_ao_commands:
            ao_commands = self.ao_commands
            fc03_elapsed_ms = self.fc03_elapsed_ms
        else:
            assert cached_ao_commands is not None
            ao_commands = cached_ao_commands
            fc03_elapsed_ms = None
        received_monotonic_s = self.clock()
        return DirectPsocSnapshot(
            tuple(words), ao_commands, received_monotonic_s,
            self.fc04_elapsed_ms, fc03_elapsed_ms, include_ao_commands,
            ao_commands_received_monotonic_s=(
                received_monotonic_s
                if include_ao_commands
                else cached_ao_commands_received_monotonic_s
            ),
        )

    def read_monitor_snapshot(self):
        # Keep the service fake aligned with the complete read-only monitor image.
        return self.read_snapshot()

    def read_armed_snapshot(self, previous_snapshot):
        fc04_started_s = self.clock()
        self.snapshot_reads.append((False, previous_snapshot.ao_commands))
        self.events.append(("snapshot", False))
        if self.before_snapshot_return is not None:
            self.before_snapshot_return()
        words = list(self.words)
        words[96] = self.accepted_sequence
        words[97] = self.motion_state
        words[98] = self.motion_fault
        words[113] = self.active_command
        words[121:125] = self.home_config_words
        received_monotonic_s = self.clock()
        fc04_elapsed_ms = (
            max(0.0, (received_monotonic_s - fc04_started_s) * 1000.0)
            if self.fc04_elapsed_ms is None else self.fc04_elapsed_ms
        )
        return DirectPsocSnapshot(
            tuple(words),
            previous_snapshot.ao_commands,
            received_monotonic_s,
            fc04_elapsed_ms,
            None,
            False,
            (received_monotonic_s,) * 125,
            previous_snapshot.ao_commands_received_monotonic_s,
            fc04_elapsed_ms,
            received_monotonic_s,
        )

    def read_holding_registers(self, offset, count):
        self.holding_register_reads.append((offset, count))
        if (offset, count) == (96, 1):
            return (self.mailbox_sequence,)
        if (offset, count) == (112, 4):
            return self.home_config_words
        raise AssertionError(f"Unexpected FC03 read {offset}:{count}")

    def write_single_register(self, address, value):
        if address == PLC_WATCHDOG_HEARTBEAT_HR and self.fail_next_heartbeat:
            self.fail_next_heartbeat = False
            self.connected = False
            raise TimeoutError("simulated HR48 timeout")
        self.register_writes.append((address, value))
        if 0 <= address < len(self.ao_commands):
            commands = list(self.ao_commands)
            commands[address] = value
            self.ao_commands = tuple(commands)
        if address == PLC_WATCHDOG_HEARTBEAT_HR:
            self.events.append(("heartbeat", value))
            self.heartbeat_write_times.append(self.clock())
        if address == PLC_WATCHDOG_HEARTBEAT_HR and self.after_heartbeat_return is not None:
            delayed_return = self.after_heartbeat_return
            self.after_heartbeat_return = None
            delayed_return()

    def write_single_coil(self, address, value):
        self.coil_writes.append((address, value))

    def write_multiple_registers(self, offset, words):
        self.command_writes.append((offset, list(words)))
        if self.fail_next_command_write:
            self.fail_next_command_write = False
            self.connected = False
            raise TimeoutError("simulated FC16 timeout after send")
        self.mailbox_sequence = words[0]
        self.active_command = words[1]
        if self.after_command_return is not None:
            delayed_return = self.after_command_return
            self.after_command_return = None
            delayed_return()


def make_service():
    now = [20.0]
    client = FakeDirectClient(lambda: now[0])
    service = DirectPsocService(
        client, clock=lambda: now[0], sleeper=lambda _duration: None
    )
    return service, client, now


class IncrementalDirectClient:
    """A deterministic one-ADU transport for async service tests."""

    def __init__(self):
        self.connected = True
        self.connection_generation = 7
        self.timeout_s = 1.0
        self.words = valid_words()
        self.ao_commands = (1000, 2000, 12000, 16000)
        self.started = []
        self._tid = 0
        self._pending = None
        self._response = None
        self._blocked = True
        self.fail_next_pump = False

    @property
    def pending(self):
        return self._pending is not None

    @property
    def pending_deadline_s(self):
        return 21.0 if self.pending else None

    @property
    def pending_io_interest(self):
        return frozenset({"read"}) if self.pending else frozenset()

    def fileno(self):
        return 5 if self.connected else -1

    def begin_exchange(self, pdu, expected_function, timeout_s=None):
        assert not self.pending
        self._tid += 1
        self._pending = (self._tid, bytes(pdu), expected_function)
        self.started.append((self._tid, bytes(pdu), expected_function, timeout_s))
        return self._tid

    def pump_exchange(self):
        assert self.pending
        if self._blocked:
            return None
        if self.fail_next_pump:
            self.fail_next_pump = False
            self.close()
            raise ModbusTcpError("simulated connection loss")
        self._blocked = True
        self._pending = None
        response, self._response = self._response, None
        return response

    def complete(self, pdu):
        self._response = bytes(pdu)
        self._blocked = False

    def close(self):
        self.connected = False
        self._pending = None
        self._response = None

    @staticmethod
    def read_response(function, words):
        payload = struct.pack(f">{len(words)}H", *words)
        return bytes((function, len(payload))) + payload


class DeadlineIncrementalDirectClient(IncrementalDirectClient):
    """Incremental test client that enforces each request's total deadline."""

    def __init__(self, clock):
        super().__init__()
        self._clock = clock
        self._pending_deadline_s = None

    @property
    def pending_deadline_s(self):
        return self._pending_deadline_s if self.pending else None

    def begin_exchange(self, pdu, expected_function, timeout_s=None):
        tid = super().begin_exchange(pdu, expected_function, timeout_s)
        timeout = self.timeout_s if timeout_s is None else timeout_s
        self._pending_deadline_s = self._clock() + timeout
        return tid

    def pump_exchange(self):
        if self.pending and self._clock() >= self._pending_deadline_s:
            self.close()
            raise ModbusTcpError("Modbus TCP exchange exceeded its total deadline")
        return super().pump_exchange()

    def close(self):
        super().close()
        self._pending_deadline_s = None


def make_async_armed_service():
    now = [20.0]
    client = IncrementalDirectClient()
    words = list(client.words)
    words[96] = 40
    words[97] = MOTION_IDLE
    words[98] = 0
    words[113] = 0
    client.words = words
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(words), client.ao_commands, now[0],
        fc04_elapsed_ms=1.0, fc03_elapsed_ms=0.0, ao_commands_fresh=True,
        input_word_received_monotonic_s=(now[0],) * 125,
        ao_commands_received_monotonic_s=now[0],
        safety_fc04_elapsed_ms=1.0,
        safety_received_monotonic_s=now[0],
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "legacy"
    service._armed_since_s = now[0]
    service._last_heartbeat_s = now[0]
    service._last_armed_safety_read_ms = 1.0
    service._watchdog_current_fc04_ms = 1.0
    service._heartbeat_response_budget_ms = 5.0
    service._sequence_seeded = True
    service._sequence = 40
    service._next_poll_s = now[0] + 1.0
    return service, client, now


@pytest.mark.parametrize("map_version", (7, 8))
def test_async_service_keeps_monitor_fc04_fc03_reads_pending_between_responses(map_version):
    client = IncrementalDirectClient()
    client.words[80] = map_version
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])

    service.advance(now=now[0])
    assert client.started == [(1, struct.pack(">BHH", 4, 0, 125), 4, None)]
    assert service.drain_events() == ()

    service.advance(now=now[0], io_ready=True)
    assert len(client.started) == 1  # A would-block pump leaves FC03 unsent.

    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert client.started[1][1] == struct.pack(">BHH", 3, 0, 4)
    assert service.drain_events() == ()

    service.advance(now=now[0], io_ready=True)
    assert len(client.started) == 2
    client.complete(IncrementalDirectClient.read_response(3, client.ao_commands))
    service.advance(now=now[0], io_ready=True)

    events = service.drain_events()
    assert tuple(name for name, _payload in events) == ("diagnostic", "snapshot")
    assert events[0][1] == (
        "Direct telemetry response validated: FC04 125/125 registers "
        f"(250 data bytes), map version={map_version}; "
        "FC03 4/4 registers (8 data bytes), snapshot constructed"
    )
    snapshot_events = [payload for name, payload in events if name == "snapshot"]
    assert len(snapshot_events) == 1
    snapshot = snapshot_events[0]
    assert snapshot.map_supported
    assert snapshot.words == tuple(client.words)
    assert snapshot.ao_commands == client.ao_commands
    assert snapshot.ao_commands_fresh
    assert not client.pending


def test_async_deadline_ignores_expired_poll_tick_while_fc04_is_pending():
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])

    service.advance(now=now[0])

    assert service.pending_deadline_s == 21.0
    assert service.next_deadline_s == 21.0


def test_fc04_poll_deadline_is_443ms_after_a_47ms_previous_fc04():
    now = [20.047]
    client = DeadlineIncrementalDirectClient(lambda: now[0])
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), client.ao_commands, 20.047,
        fc04_elapsed_ms=47.0, fc03_elapsed_ms=None,
        safety_fc04_elapsed_ms=47.0, safety_received_monotonic_s=20.047,
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    service._last_armed_safety_read_ms = 47.0
    service._watchdog_current_fc04_ms = 47.0

    service.advance(now=now[0])

    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    assert client.started[-1][3] == pytest.approx(0.443)
    assert client.pending_deadline_s == pytest.approx(20.490)
    assert service.next_deadline_s == pytest.approx(20.490)


def test_fc04_pending_deadline_serviced_on_time_times_out_before_lease_expiry(
    direct_warning_caplog,
):
    now = [20.047]
    client = DeadlineIncrementalDirectClient(lambda: now[0])
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), client.ao_commands, 20.047,
        fc04_elapsed_ms=47.0, fc03_elapsed_ms=None,
        safety_fc04_elapsed_ms=47.0, safety_received_monotonic_s=20.047,
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    service._last_armed_safety_read_ms = 47.0

    service.advance(now=now[0])
    assert client.pending_deadline_s == pytest.approx(20.490)

    now[0] = 20.490
    service.advance(now=now[0], io_ready=False)

    assert not client.connected
    assert len(client.started) == 1
    assert client.started[0][1] == struct.pack(">BHH", 4, 0, 125)
    assert not any(
        "output watchdog lease expired" in record.getMessage()
        for record in direct_warning_caplog.records
    )
    errors = [payload for name, payload in service.drain_events() if name == "error"]
    assert errors == ["Modbus TCP exchange exceeded its total deadline"]


def test_async_fc04_219ms_delay_after_31ms_read_is_within_500ms_lease():
    now = [20.031]
    client = IncrementalDirectClient()
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), client.ao_commands, 20.031,
        fc04_elapsed_ms=31.0, fc03_elapsed_ms=None,
        safety_fc04_elapsed_ms=31.0, safety_received_monotonic_s=20.031,
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    service._last_armed_safety_read_ms = 31.0
    service._watchdog_current_fc04_ms = 31.0

    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    assert client.started[-1][3] == pytest.approx(0.459)

    # The 219 ms response completes 250 ms after the last lease anchor.
    # Firmware still owns the output lease until 500 ms from that anchor.
    now[0] = 20.250
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert service.enabled
    assert client.connected
    assert service._last_heartbeat_s == pytest.approx(20.031)
    assert len(client.started) >= 1
    assert all(request[1][0] not in (5, 6, 16) for request in client.started)
    assert not any(name == "error" for name, _payload in service.drain_events())


@pytest.mark.parametrize("expiry_ms", (500, 501))
def test_fc04_watchdog_diagnostic_identifies_late_pending_progress_without_writes(
    expiry_ms,
    direct_warning_caplog,
):
    now = [20.047]
    client = DeadlineIncrementalDirectClient(lambda: now[0])
    client._tid = 5478
    client.last_exchange = SimpleNamespace(
        transaction_id=5478,
        function=4,
        total_ms=47.0,
        sendall_ms=0.5,
        response_ms=46.0,
        response_header_wait_ms=1.0,
        response_body_wait_ms=45.0,
        failed=False,
    )
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), client.ao_commands, 20.047,
        fc04_elapsed_ms=47.0, fc03_elapsed_ms=None,
        safety_fc04_elapsed_ms=47.0, safety_received_monotonic_s=20.047,
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    service._last_armed_safety_read_ms = 47.0
    service._watchdog_current_fc04_ms = 47.0

    with direct_warning_caplog.at_level(logging.WARNING, logger="scara_studio.psoc_direct"):
        service.advance(now=now[0])
        assert client.started[-1][0] == 5479
        assert client.pending_deadline_s == pytest.approx(20.490)
        now[0] = 20.0 + expiry_ms / 1000.0
        service.advance(now=now[0], io_ready=True)

    warning = next(record.getMessage() for record in direct_warning_caplog.records)
    assert "flow=poll action=none" in warning
    assert "pending_tid=5479 function=FC04" in warning
    assert f"lease={expiry_ms}.0 ms/500 ms" in warning
    assert f"request_elapsed={expiry_ms - 47}.0 ms" in warning
    assert f"remaining={490 - expiry_ms}.0 ms" in warning
    assert f"advance_gap={expiry_ms - 47}.0 ms io_ready=true" in warning
    assert f"pending_deadline_lateness={expiry_ms - 490}.0 ms" in warning
    assert "last_FC04_duration=47.0 ms" in warning
    assert "last_exchange=[tid=5478 function=FC04" in warning

    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert not client.connected
    assert not service.enabled
    assert service.snapshot is None
    assert len(client.started) == 1
    assert client.started[0][1] == struct.pack(">BHH", 4, 0, 125)
    assert all(request[1][0] not in (5, 6, 16) for request in client.started)


def test_async_stop_after_inflight_monitor_read_skips_unsent_ao_fc03():
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.advance(now=now[0])
    assert client.started[0][1] == struct.pack(">BHH", 4, 0, 125)

    assert service.queue_action("stop", token="stop-now")
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    # STOP needs the command mailbox sequence, but the monitor's FC03 AO
    # mirror continuation was not started after the STOP intent.
    assert client.started[-1][1] == struct.pack(">BHH", 3, MOTION_BASE_HR, 1)
    assert struct.pack(">BHH", 3, 0, 4) not in [request[1] for request in client.started]
    events = service.drain_events()
    assert any(name == "snapshot" and payload.map_supported for name, payload in events)


@pytest.fixture
def direct_warning_caplog(caplog, monkeypatch):
    # Earlier packaged-runtime tests configure the application logger with
    # propagation disabled. Restore capture-friendly state for these tests,
    # while monkeypatch guarantees the shared logging state is put back.
    for name in ("scara_studio", "scara_studio.psoc_direct"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "propagate", True)
        monkeypatch.setattr(logger, "disabled", False)
    return caplog


def test_async_watchdog_expiry_cancels_pending_physical_action_and_closes(direct_warning_caplog):
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), (1000, 2000, 12000, 16000), 20.0
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    assert service.queue_action("write_ao", 0, 2500, token="ao-pending")

    with direct_warning_caplog.at_level(logging.WARNING, logger="scara_studio.psoc_direct"):
        service.advance(now=now[0])
        assert client.pending
        assert client.started[-1][1] == struct.pack(">BHH", 6, 0, 2500)
        now[0] = 20.500
        service.advance(now=now[0])
    assert not client.pending
    assert "last_transport=" in direct_warning_caplog.records[0].getMessage()
    assert "last_exchange=[unavailable]" in direct_warning_caplog.records[0].getMessage()

    assert not client.connected
    assert not service.enabled
    events = service.drain_events()
    assert any(name == "action_finished" and item[0] == "ao-pending" and not item[1]
               for name, item in events)


def test_async_watchdog_expiry_logs_pending_exchange_before_clearing_state(direct_warning_caplog):
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), (1000, 2000, 12000, 16000), 20.0,
        fc04_elapsed_ms=41.2, fc03_elapsed_ms=None,
        safety_fc04_elapsed_ms=41.2, safety_received_monotonic_s=20.0,
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    service._last_armed_safety_read_ms = 41.2
    service._watchdog_current_fc04_ms = 41.2
    service._last_heartbeat_rtt_ms = 4.5
    service._heartbeat_response_budget_ms = 14.5
    client.last_exchange = SimpleNamespace(
        transaction_id=8,
        function=16,
        total_ms=12.3,
        sendall_ms=1.2,
        response_ms=10.0,
        response_header_wait_ms=3.0,
        response_body_wait_ms=6.0,
        failed=False,
    )
    assert service.queue_action("write_ao", 0, 2500, token="ao-expiry")

    with direct_warning_caplog.at_level(logging.WARNING, logger="scara_studio.psoc_direct"):
        service.advance(now=now[0])
        assert service._pending_tid == 1
        now[0] = 20.500
        service.advance(now=now[0])

    warning = next(record.getMessage() for record in direct_warning_caplog.records)
    assert "keepalive=fc04" in warning
    assert "lease=500.0 ms/500 ms" in warning
    assert "pending_tid=1 function=FC06" in warning
    assert "flow=action action=write_ao token=ao-expiry" in warning
    assert "request_elapsed=500.0 ms" in warning
    assert "deadline=21.000000 s remaining=500.0 ms" in warning
    assert "interest=read" in warning
    assert "last_FC04_duration=41.2 ms" in warning
    assert "last_transport=" in warning and "HR48_RTT=4.5 ms" in warning
    assert "last_exchange=[tid=8 function=FC16 total=12.3 ms send=1.2 ms" in warning
    assert not client.connected
    assert not service.enabled
    assert service.command_status == "uncertain"
    assert service._pending_tid is None
    assert service._pending_request is None
    events = service.drain_events()
    assert any(name == "error" and warning in payload for name, payload in events)
    assert any(name == "action_finished" and item[0] == "ao-expiry" and not item[1]
               for name, item in events)


def test_motion_safety_closure_logs_selected_axis_feedback_ages(direct_warning_caplog):
    service, _client, now = make_async_armed_service()
    service._busy = True
    service._active_command = "jog_plus"
    service._active_axis_mask = 0x0002
    service._active_sequence = 41
    service._command_status = "executing"
    now[0] = 20.600

    with direct_warning_caplog.at_level(logging.WARNING, logger="scara_studio.psoc_direct"):
        service._fail_closed_motion_state("stale_status")

    warning = next(record.getMessage() for record in direct_warning_caplog.records)
    assert "reason=stale_status state=0 fault=0x0000" in warning
    assert "axes=J2" in warning
    assert "status_source_age=620.0 ms status_received_age=600.0 ms" in warning
    assert "position_source_age=635.0 ms position_received_age=600.0 ms" in warning
    assert not service.enabled
    assert not service.busy
    assert service.command_status == "stale_status"


def test_async_new_session_drops_connection_bound_keepalive_mode():
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = now[0]
    service._last_heartbeat_s = now[0]

    client.connection_generation += 1
    service.advance(now=now[0])

    assert not service.enabled
    assert service._keepalive_mode == ""


def test_async_failed_preempted_write_cancels_queued_stop_when_connection_closes():
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), (1000, 2000, 12000, 16000), now[0]
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = now[0]
    service._last_heartbeat_s = now[0]

    assert service.queue_action("write_ao", 0, 2500, token="ao-in-flight")
    service.advance(now=now[0])
    ao_request = client.started[-1][1]
    assert service.queue_action("stop", token="stop-canceled")
    client.fail_next_pump = True
    client.complete(ao_request)
    service.advance(now=now[0], io_ready=True)

    events = service.drain_events()
    assert not client.connected
    assert not service.enabled
    assert service.next_deadline_s is None
    assert any(name == "action_finished" and item[0] == "ao-in-flight" and not item[1]
               for name, item in events)
    assert any(name == "action_finished" and item[0] == "stop-canceled" and not item[1]
               and "connection is closed" in item[2] for name, item in events)


def test_async_cmd8_caches_home_config_from_matching_done_fc04_then_submits_cmd10():
    service, client, now = make_async_armed_service()

    assert service.queue_action("submit", "read_home_config", 0, token="cmd8")
    service.advance(now=now[0])
    cmd8_request = client.started[-1][1]
    assert cmd8_request[0] == 16
    cmd8_words = struct.unpack(">16H", cmd8_request[6:])
    assert cmd8_words[1] == CMD_READ_HOME_CONFIG
    cmd8_sequence = cmd8_words[0]
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    assert service.busy and service.command_status == "awaiting_acceptance"

    client.words[96] = cmd8_sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    client.words[121:125] = [0, 0b111, 0b111, 0]
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert not service.busy
    assert service.home_config_masks == (0, 0b111, 0b111, 0)
    assert service.home_config_axis == 0
    assert service.home_config_sequence == cmd8_sequence
    assert service.home_config_session == client.connection_generation
    assert not any(request[1][0] == 3 for request in client.started)

    assert service.queue_action("submit", "home_offset", 0, 12345, token="cmd10")
    service.advance(now=now[0])
    cmd10_request = client.started[-1][1]
    assert cmd10_request[0] == 16
    cmd10_words = struct.unpack(">16H", cmd10_request[6:])
    assert cmd10_words[1] == CMD_HOME_OFFSET
    assert cmd10_words[0] != cmd8_sequence
    assert struct.unpack(">i", struct.pack(">HH", *cmd10_words[4:6]))[0] == 12345
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)
    assert service.busy and service._active_command == "home_offset"
    assert any(
        name == "action_finished" and item[0] == "cmd10" and item[1]
        for name, item in service.drain_events()
    )
    assert service.home_config_session == client.connection_generation
    client.connection_generation += 1
    assert service.home_config_session is None


def test_async_cmd8_wrong_done_identity_never_starts_home_config_fc03():
    service, client, now = make_async_armed_service()
    assert service.queue_action("submit", "read_home_config", 0, token="cmd8")
    service.advance(now=now[0])
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)

    client.words[96] = 0x1234
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert not any(request[1][0] == 3 for request in client.started)
    assert service.busy
    assert service.command_status == "awaiting_acceptance"


@pytest.mark.parametrize(
    ("masks", "expected_status", "expected_error"),
    (
        ((0, 0, 0, 0), "home_config_invalid", "matching fresh HOME CONFIG"),
        ((0, 1, 0, 1), "done", "noLimit homing"),
    ),
)
def test_async_home_offset_failure_gate_reports_config_without_cmd10(
    masks, expected_status, expected_error
):
    service, client, now = make_async_armed_service()
    assert service.queue_action("submit", "read_home_config", 0, token="cmd8")
    service.advance(now=now[0])
    cmd8_request = client.started[-1][1]
    cmd8_sequence = struct.unpack(">16H", cmd8_request[6:])[0]
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)

    client.words[96] = cmd8_sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    client.words[121:125] = list(masks)
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert service.command_status == expected_status
    assert not any(request[1][0] == 3 for request in client.started)
    assert service.queue_action("submit", "home_offset", 0, 12345, token="cmd10")
    service.advance(now=now[0])

    events = service.drain_events()
    assert any(
        name == "action_finished" and item[0] == "cmd10"
        and not item[1] and expected_error in item[2]
        for name, item in events
    ), events
    assert service.command_status == expected_status
    assert not any(
        request[1][0] == 16
        and struct.unpack(">16H", request[1][6:])[1] == CMD_HOME_OFFSET
        for request in client.started
    )


def test_async_cmd8_cache_does_not_add_a_separate_fc03_request():
    service, client, now = make_async_armed_service()
    service._heartbeat_response_budget_ms = 80.0

    assert service.queue_action("submit", "read_home_config", 0, token="cmd8-budget")
    service.advance(now=now[0])
    cmd8_request = client.started[-1][1]
    cmd8_sequence = struct.unpack(">16H", cmd8_request[6:])[0]
    client.complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    service.advance(now=now[0], io_ready=True)

    client.words[96] = cmd8_sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_READ_HOME_CONFIG
    client.words[121:125] = [0, 1, 0, 0]
    now[0] = 20.030
    service._next_poll_s = now[0]
    service.advance(now=now[0])
    now[0] = 20.060  # The full FC04 took 30 ms from the request start.
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert service.command_status == "done"
    assert service.home_config_masks == (0, 1, 0, 0)
    assert not any(request[1][0] == 3 for request in client.started)


def test_async_correlated_fault_at_deadline_precedes_timeout_stop():
    service, client, now = make_async_armed_service()
    deadline = now[0] + 0.100
    service._busy = True
    service._active_command = "jog_plus"
    service._active_sequence = 41
    service._active_axis_mask = 1
    service._active_started_s = now[0]
    service._active_deadline_s = deadline
    words = list(service.snapshot.words)
    words[96] = 41
    words[97] = MOTION_FAULT
    words[98] = MOTION_FAULT_RTU
    snapshot = replace(
        service.snapshot,
        words=tuple(words),
        received_monotonic_s=deadline,
        input_word_received_monotonic_s=(deadline,) * DIRECT_INPUT_WORDS,
        safety_received_monotonic_s=deadline,
    )

    flow = service._advance_command_async(snapshot, deadline)
    with pytest.raises(StopIteration):
        next(flow)

    assert service.command_status == "fault"
    assert not service.busy
    assert not service._armed
    assert client.started == []


def test_async_nonhome_done_at_deadline_completes_without_timeout_stop():
    service, client, now = make_async_armed_service()
    deadline = now[0] + 0.100
    service._busy = True
    service._active_command = "enable"
    service._active_sequence = 41
    service._active_axis_mask = 1
    service._active_started_s = now[0]
    service._active_deadline_s = deadline
    words = list(service.snapshot.words)
    words[96] = 41
    words[97] = MOTION_DONE
    words[98] = 0
    words[113] = CMD_ENABLE
    snapshot = replace(
        service.snapshot,
        words=tuple(words),
        received_monotonic_s=deadline,
        input_word_received_monotonic_s=(deadline,) * DIRECT_INPUT_WORDS,
        safety_received_monotonic_s=deadline,
    )

    flow = service._advance_command_async(snapshot, deadline)
    with pytest.raises(StopIteration):
        next(flow)

    assert service.command_status == "done"
    assert not service.busy
    assert service.enabled_mask == 1
    assert service._armed
    assert client.started == []


def test_async_enable_done_updates_command_mask_before_jog_plus_and_minus():
    now = [20.0]
    client = IncrementalDirectClient()
    words = valid_words()
    words[81] = 0x0020
    words[96] = 40
    client.words = words
    service = DirectPsocAsyncService(client, clock=lambda: now[0])

    def complete(response: bytes) -> None:
        client.complete(response)
        service.advance(now=now[0], io_ready=True)

    service.advance(now=now[0])
    complete(IncrementalDirectClient.read_response(4, client.words))
    complete(IncrementalDirectClient.read_response(3, client.ao_commands))
    assert service.snapshot is not None and service.snapshot.map_supported

    assert service.queue_action("arm", token="arm")
    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 3, MOTION_BASE_HR, 1)
    complete(IncrementalDirectClient.read_response(3, (900,)))
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    complete(IncrementalDirectClient.read_response(4, client.words))
    assert client.started[-1][1] == struct.pack(">BHH", 6, 95, 0x4B41)
    complete(struct.pack(">BHH", 6, 95, 0x4B41))
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    complete(IncrementalDirectClient.read_response(4, client.words))
    assert service.enabled and service._keepalive_mode == "fc04"

    assert service.queue_action("submit", "enable", 0, token="enable-j1")
    service.advance(now=now[0])
    enable_request = client.started[-1][1]
    enable_words = struct.unpack(">16H", enable_request[6:])
    assert enable_words[1] == CMD_ENABLE
    enable_sequence = enable_words[0]
    client.words[96] = enable_sequence
    client.words[97] = MOTION_DONE
    client.words[98] = 0
    client.words[113] = CMD_ENABLE
    now[0] = 20.100
    complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    complete(IncrementalDirectClient.read_response(4, client.words))
    assert service.enabled_mask == 1
    assert service.enable_known_mask == 1
    assert service.command_status == "done"

    for command in ("jog_plus", "jog_minus"):
        assert service.queue_action("submit", command, 0, 1, token=command)
        service.advance(now=now[0])
        if client.started[-1][1][0] == 4:
            # The connection-bound owner polls after every validated FC04;
            # let that telemetry edge run before the queued action.
            complete(IncrementalDirectClient.read_response(4, client.words))
        jog_request = client.started[-1][1]
        assert jog_request[0] == 16
        jog_words = struct.unpack(">16H", jog_request[6:])
        assert jog_words[1] == CMD_MOVE_J
        assert jog_words[12] == 1
        assert jog_words[0] != enable_sequence
        client.words[96] = jog_words[0]
        client.words[97] = MOTION_DONE
        client.words[98] = 0
        client.words[113] = CMD_MOVE_J
        complete(struct.pack(">BHH", 16, MOTION_BASE_HR, 16))


def test_async_arm_falls_back_to_legacy_hr48_when_capability_is_absent():
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    client.complete(IncrementalDirectClient.read_response(3, client.ao_commands))
    service.advance(now=now[0], io_ready=True)

    assert service.queue_action("arm", token="legacy-arm")
    service.advance(now=now[0])
    assert service._arm_in_progress
    assert not service.enabled
    assert not service.queue_action("arm", token="duplicate-pending")
    assert not service.queue_action("write_ao", 0, 2500, token="too-early")
    assert client.started[-1][1] == struct.pack(">BHH", 3, MOTION_BASE_HR, 1)
    client.complete(IncrementalDirectClient.read_response(3, (900,)))
    service.advance(now=now[0], io_ready=True)
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    heartbeat_request = client.started[-1][1]
    assert heartbeat_request[0] == 6
    assert struct.unpack(">H", heartbeat_request[1:3])[0] == PLC_WATCHDOG_HEARTBEAT_HR
    client.complete(heartbeat_request)
    service.advance(now=now[0], io_ready=True)

    assert service.enabled
    assert service._keepalive_mode == "legacy"
    assert not service._arm_in_progress
    assert not service.queue_action("arm", token="duplicate-arm")
    assert service.enabled
    assert any(
        name == "action_finished" and item[0] == "legacy-arm" and item[1]
        and "legacy HR48" in item[2]
        for name, item in service.drain_events()
    )
    assert not any(request[1] == struct.pack(">BHH", 6, 95, 0x4B41)
                   for request in client.started)


def test_async_damaged_do_rejects_without_starting_a_coil_exchange():
    client = IncrementalDirectClient()
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service._next_poll_s = now[0] + 10.0
    damaged_channel = 0
    service.set_damaged_do_channels((damaged_channel + 1,))

    assert service.queue_action("write_do", damaged_channel, True, token="damaged-do")
    service.advance(now=now[0])

    assert client.started == []
    assert not client.pending
    events = service.drain_events()
    assert any(
        name == "action_finished" and item[0] == "damaged-do" and not item[1]
        and "marked damaged" in item[2]
        for name, item in events
    )


def test_async_confirmed_owner_write_references_new_lease_then_full_fc04_refreshes_again():
    client = IncrementalDirectClient()
    now = [20.150]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(valid_words()), (1000, 2000, 12000, 16000), now[0]
    )
    service._armed = True
    service._async_arm_confirmed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    assert service.queue_action("write_ao", 0, 2500, token="ao-write")

    service.advance(now=now[0])
    ao_request = client.started[-1][1]
    assert ao_request == struct.pack(">BHH", 6, 0, 2500)
    now[0] = 20.200
    client.complete(ao_request)
    service.advance(now=now[0], io_ready=True)
    assert service._last_heartbeat_s == 20.150

    # Confirmation of the FC06 gives the owner a new conservative reference;
    # the next lease renewal is still a complete full-map FC04 read.
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    now[0] = 20.240
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert service._last_heartbeat_s == 20.200
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)


def test_async_arm_feature_detects_capability_and_uses_ka_then_full_fc04():
    client = IncrementalDirectClient()
    client.words[81] = 0x0020
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    client.complete(IncrementalDirectClient.read_response(3, client.ao_commands))
    service.advance(now=now[0], io_ready=True)
    assert service.snapshot is not None and service.snapshot.map_supported

    assert service.queue_action("arm", token="arm-feature")
    service.advance(now=now[0])
    assert service._arm_in_progress
    assert not service.enabled
    assert not service.queue_action("write_ao", 0, 2500, token="too-early")
    assert client.started[-1][1] == struct.pack(">BHH", 3, MOTION_BASE_HR, 1)
    client.complete(IncrementalDirectClient.read_response(3, (900,)))
    service.advance(now=now[0], io_ready=True)
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    ka_request = struct.pack(">BHH", 6, 95, 0x4B41)
    assert client.started[-1][1] == ka_request
    client.complete(ka_request)
    service.advance(now=now[0], io_ready=True)
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    assert not service.enabled
    assert not service.queue_action("submit", "enable", 0, token="too-early-enable")
    assert client.started[-1][3] is not None and client.started[-1][3] < 0.500
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert service.enabled
    assert service._keepalive_mode == "fc04"
    assert not service._arm_in_progress
    assert not service.queue_action("arm", token="duplicate-arm")
    assert service.enabled
    assert not any(request[1] == struct.pack(">BHH", 6, PLC_WATCHDOG_HEARTBEAT_HR, 1)
                   for request in client.started)
    events = service.drain_events()
    assert any(
        name == "action_finished" and item[0] == "arm-feature" and item[1]
        and f"FC04 connection-bound keepalive ({PLC_WATCHDOG_TIMEOUT_MS} ms lease)" in item[2]
        for name, item in events
    )


def test_async_unarmed_capability_disarm_is_explicit_and_connect_does_not_write():
    client = IncrementalDirectClient()
    client.words[81] = 0x0020
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])

    service.advance(now=now[0])
    assert client.started == [(1, struct.pack(">BHH", 4, 0, 125), 4, None)]
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    client.complete(IncrementalDirectClient.read_response(3, client.ao_commands))
    service.advance(now=now[0], io_ready=True)
    assert not any(request[1][0] in (5, 6, 16) for request in client.started)

    assert service.queue_action("disarm", token="release-owner")
    service.advance(now=now[0])
    kd_request = struct.pack(">BHH", 6, 95, 0x4B44)
    assert client.started[-1][1] == kd_request
    client.complete(kd_request)
    service.advance(now=now[0], io_ready=True)

    assert not service.enabled
    events = service.drain_events()
    assert any(
        name == "action_finished" and item[0] == "release-owner" and item[1]
        and "FC04 keepalive released" in item[2]
        for name, item in events
    )


def test_async_stop_at_ka_ack_cancels_arm_continuation_and_starts_stop_next():
    client = IncrementalDirectClient()
    client.words[81] = 0x0020
    now = [20.0]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    client.complete(IncrementalDirectClient.read_response(3, client.ao_commands))
    service.advance(now=now[0], io_ready=True)
    service.queue_action("arm", token="arm-canceled")
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(3, (900,)))
    service.advance(now=now[0], io_ready=True)
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)
    assert client.started[-1][1] == struct.pack(">BHH", 6, 95, 0x4B41)

    assert service.queue_action("stop", token="stop-priority")
    client.complete(client.started[-1][1])
    service.advance(now=now[0], io_ready=True)

    stop_request = client.started[-1][1]
    assert stop_request[0] == 16
    assert struct.unpack(">H", stop_request[8:10])[0] == CMD_STOP
    assert not service.enabled
    assert service._armed and not service._async_arm_confirmed
    events = service.drain_events()
    assert any(name == "action_finished" and item[0] == "arm-canceled" and not item[1]
               and item[2] == "Canceled by STOP" for name, item in events)


def test_async_timeout_processes_completed_fc04_lease_before_timeout_stop():
    client = IncrementalDirectClient()
    now = [20.100]
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    service.snapshot = DirectPsocSnapshot(
        tuple(client.words), client.ao_commands, 20.0
    )
    service._armed = True
    service._keepalive_mode = "fc04"
    service._armed_since_s = 20.0
    service._last_heartbeat_s = 20.0
    service._sequence_seeded = True
    service._sequence = 40
    service._busy = True
    service._active_command = "jog_plus"
    service._active_sequence = 41
    service._active_axis_mask = 1
    service._active_started_s = 20.0
    service._active_deadline_s = 20.150

    service.advance(now=now[0])
    assert client.started[-1][1] == struct.pack(">BHH", 4, 0, 125)
    now[0] = 20.160
    service.advance(now=now[0])
    client.complete(IncrementalDirectClient.read_response(4, client.words))
    service.advance(now=now[0], io_ready=True)

    assert service._last_heartbeat_s == 20.100
    stop_request = client.started[-1][1]
    assert stop_request[0] == 16
    assert struct.unpack(">H", stop_request[8:10])[0] == CMD_STOP


@pytest.mark.parametrize(
    ("channel", "do_name"),
    ((0, "DO1"), (1, "DO2"), (2, "DO3"), (3, "DO4")),
)
@pytest.mark.parametrize("value", (False, True))
def test_write_do_rejects_damaged_channels_without_output_or_heartbeat(
    channel, do_name, value
):
    service, client, _now = make_service()
    service.set_damaged_do_channels((channel + 1,))
    service.poll()
    service.arm()
    register_writes_before = list(client.register_writes)

    with pytest.raises(
        DirectPsocSafetyError,
        match=rf"{do_name} is disabled because the channel is marked damaged",
    ):
        service.write_do(channel, value)

    assert client.coil_writes == []
    assert client.register_writes == register_writes_before
    assert client.command_writes == []


@pytest.mark.parametrize("channel", (-1, *range(4, 16)))
def test_write_do_rejects_nonphysical_channels_without_output_or_heartbeat(channel):
    service, client, _now = make_service()

    with pytest.raises(ValueError, match="physical channel offset 0..3"):
        service.write_do(channel, True)

    assert client.coil_writes == []
    assert client.register_writes == []
    assert client.command_writes == []


@pytest.mark.parametrize(
    "channel", range(4)
)
@pytest.mark.parametrize("value", (False, True))
def test_write_do_preserves_commanding_for_healthy_physical_channels(channel, value):
    service, client, _now = make_service()
    assert service.damaged_do_channels == frozenset()
    client.words[81] |= DO_RELAY_SYNC_READY
    service.poll()
    service.arm()
    register_writes_before = list(client.register_writes)

    service.write_do(channel, value)

    assert client.coil_writes == [(channel, value)]
    assert client.register_writes == register_writes_before
    assert client.command_writes == []


def complete_command(service, client, sequence, *, state=MOTION_DONE, fault=0):
    client.accepted_sequence = sequence
    client.motion_state = state
    client.motion_fault = fault
    service.poll()


def test_snapshot_decodes_direct_io_quality_and_signed_words():
    words = valid_words()
    words[4] = 0xA55A
    words[5] = 0x0055
    put_u32(words, 16, 0x0001_0203)
    put_i32(words, 32, -123456)
    words[38:41] = [5000, 5100, 5200]
    put_u32(words, 41, 1_234_567)
    put_u32(words, 48, 9000)
    words[64] = 0x0005
    words[83] = 10
    words[68] = 0x0001
    words[87] = 500
    words[71] = 0x0001
    words[90] = 15
    snapshot = DirectPsocSnapshot(tuple(words), (1000, 2000, 12000, 16000), 1.0)

    assert snapshot.digital_inputs == 0xA55A
    assert snapshot.digital_outputs == 0x0055
    assert snapshot.ai_engineering[0] == 0x0001_0203
    assert snapshot.ina_current_ma_x1000[0] == -123456
    assert snapshot.ina_bus_mv == (5000, 5100, 5200)
    assert snapshot.ina_power_uw[0] == 1_234_567
    assert snapshot.ao_applied[0] == 9000
    assert snapshot.ai_quality[0].valid is True
    assert snapshot.ai_quality[0].calibrated is True
    assert snapshot.ina_quality[0].fresh is False
    assert snapshot.digital_input_quality.fresh is True
    assert snapshot.map_supported
    assert _i32(words, 100) == -12345


@pytest.mark.parametrize(("age_ms", "fresh"), ((699, True), (700, False), (701, False)))
def test_direct_di_quality_uses_the_strict_700ms_freshness_limit(age_ms, fresh):
    words = valid_words()
    words[71] = 0x0001
    words[90] = age_ms

    snapshot = DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), 1.0)

    assert snapshot.digital_input_quality.fresh is fresh


def test_phased_ai_quality_age_advances_from_later_age_block_receipt():
    words = valid_words()
    words[64] = 0x0001
    words[83] = 40
    received_times: list[float | None] = [None] * 125
    received_times[64:96] = [2.0] * 32
    received_times[96:121] = [1.0] * 25
    snapshot = DirectPsocSnapshot(
        tuple(words),
        (1000, 2000, 12000, 16000),
        2.5,
        input_word_received_monotonic_s=tuple(received_times),
    )

    # The motion block arrived at 1.0 s; the AI quality and age block arrived
    # later at 2.0 s. Its 40 ms source age advances from the latter receipt.
    quality_age = snapshot.ai_quality[0].sample_age_ms
    assert quality_age is not None
    assert math.isfinite(quality_age)
    assert quality_age == 540


def test_read_snapshot_reads_125_input_words_and_four_ao_commands_only():
    class ReadSpy(DirectPsocClient):
        def __init__(self):
            self.now = [123.0]
            super().__init__("127.0.0.1", clock=lambda: self.now[0])
            self.calls = []

        def read_input_registers(self, offset, count):
            self.calls.append(("fc04", offset, count))
            self.now[0] += 0.011
            return tuple(valid_words())

        def read_holding_registers(self, offset, count):
            self.calls.append(("fc03", offset, count))
            self.now[0] += 0.025
            return (11, 22, 4000, 8000)

    client = ReadSpy()
    snapshot = client.read_snapshot()
    assert client.calls == [("fc04", 0, 125), ("fc03", 0, 4)]
    assert snapshot.ao_commands == (11, 22, 4000, 8000)
    assert snapshot.received_monotonic_s == 123.011
    assert snapshot.fc04_elapsed_ms == pytest.approx(11.0)
    assert snapshot.fc03_elapsed_ms == pytest.approx(25.0)
    assert client.now[0] == 123.036
    assert snapshot.input_word_received_monotonic_s == (123.011,) * 125
    assert snapshot.input_word_fresh(0, now_monotonic_s=123.011)
    assert not snapshot.input_word_fresh(120, now_monotonic_s=123.712)


def test_read_snapshot_can_skip_fc03_with_an_explicit_cached_ao_image():
    class ReadSpy(DirectPsocClient):
        def __init__(self):
            self.now = [123.0]
            super().__init__("127.0.0.1", clock=lambda: self.now[0])
            self.calls = []

        def read_input_registers(self, offset, count):
            self.calls.append(("fc04", offset, count))
            self.now[0] += 0.125
            return tuple(valid_words())

        def read_holding_registers(self, offset, count):
            self.calls.append(("fc03", offset, count))
            raise AssertionError("FC03 must be skipped for this poll")

    client = ReadSpy()
    snapshot = client.read_snapshot(
        include_ao_commands=False,
        cached_ao_commands=(11, 22, 4000, 8000),
    )
    assert client.calls == [("fc04", 0, 125)]
    assert snapshot.ao_commands == (11, 22, 4000, 8000)
    assert snapshot.ao_commands_fresh is False
    assert snapshot.fc04_elapsed_ms == pytest.approx(125.0)
    assert snapshot.fc03_elapsed_ms is None
    assert client.now[0] == 123.125


def test_armed_safety_read_refreshes_full_ir_image_and_keeps_ao_cache():
    class ReadSpy(DirectPsocClient):
        def __init__(self):
            self.now = [123.0]
            super().__init__("127.0.0.1", clock=lambda: self.now[0])
            self.calls = []
            self.write_calls = []
            self.words = valid_words()
            self.words[0] = 321

        def read_input_registers(self, offset, count):
            self.calls.append(("fc04", offset, count))
            self.now[0] += 0.094
            return tuple(self.words[offset:offset + count])

        def read_holding_registers(self, offset, count):
            self.calls.append(("fc03", offset, count))
            raise AssertionError("FC03 must be skipped for an armed poll")

        def write_single_register(self, address, value):
            self.write_calls.append(("fc06", address, value))

        def write_coil(self, address, enabled):
            self.write_calls.append(("fc05", address, enabled))

        def write_multiple_registers(self, offset, words):
            self.write_calls.append(("fc16", offset, tuple(words)))

    client = ReadSpy()
    previous_words = valid_words()
    previous_words[0] = 123
    previous = DirectPsocSnapshot(
        tuple(previous_words),
        (11, 22, 4000, 8000),
        122.0,
        141.0,
        12.0,
        True,
        (122.0,) * 125,
        122.0,
    )

    snapshot = client.read_armed_snapshot(previous)

    assert client.calls == [("fc04", 0, 125)]
    assert snapshot.words == tuple(client.words)
    assert snapshot.words[0] == 321
    assert snapshot.input_word_received_monotonic_s == (123.094,) * 125
    assert snapshot.received_monotonic_s == pytest.approx(123.094)
    assert snapshot.fc04_elapsed_ms == pytest.approx(94.0)
    assert snapshot.fc03_elapsed_ms is None
    assert snapshot.ao_commands_fresh is False
    assert snapshot.safety_fc04_elapsed_ms == pytest.approx(94.0)
    assert snapshot.safety_received_monotonic_s == pytest.approx(123.094)
    assert snapshot.ao_commands_received_monotonic_s == 122.0
    assert snapshot.ao_commands == previous.ao_commands
    assert client.write_calls == []


def test_read_snapshot_requires_cached_ao_image_when_fc03_is_skipped():
    client = DirectPsocClient("127.0.0.1")
    with pytest.raises(ValueError, match="requires a cached AO command image"):
        client.read_snapshot(include_ao_commands=False)


def test_direct_client_timeout_defaults_to_one_second_without_connecting():
    client = DirectPsocClient("127.0.0.1")
    assert client.timeout_s == 1.0
    assert not client.connected


@pytest.mark.parametrize(
    ("failed_stage", "message"),
    (("fc04", "FC04 input-image read failed"), ("fc03", "FC03 AO-command read failed")),
)
def test_snapshot_read_errors_identify_failed_modbus_stage(failed_stage, message):
    class FailingReadClient(DirectPsocClient):
        def __init__(self):
            self.now = [5.0]
            super().__init__("127.0.0.1", clock=lambda: self.now[0])

        def read_input_registers(self, offset, count):
            assert (offset, count) == (0, 125)
            self.now[0] += 0.037
            if failed_stage == "fc04":
                raise TimeoutError("simulated delayed input image")
            return tuple(valid_words())

        def read_holding_registers(self, offset, count):
            assert (offset, count) == (0, 4)
            self.now[0] += 0.012
            if failed_stage == "fc03":
                raise TimeoutError("simulated delayed AO commands")
            return (1000, 2000, 4000, 8000)

    expected_elapsed = "37.0 ms" if failed_stage == "fc04" else "12.0 ms"
    with pytest.raises(ModbusTcpError, match=f"{message} after {expected_elapsed}"):
        FailingReadClient().read_snapshot()


class MonitorReadSpy(DirectPsocClient):
    """In-memory Modbus reader for the staggered read-only monitor image."""

    def __init__(self, *, map_version=7):
        self.now = [10.0]
        super().__init__("127.0.0.1", clock=lambda: self.now[0])
        self.words = valid_words()
        self.words[80] = map_version
        self.calls = []
        self.input_receive_times = []
        self.holding_receive_times = []
        self.snapshot_read_options = []
        self.ao_commands = (1100, 2200, 12300, 16400)
        self.mailbox_sequence = 900
        self.register_writes = []

    @property
    def connected(self):
        return True

    def read_input_registers(self, offset, count):
        self.calls.append(("fc04", offset, count))
        self.now[0] += 0.010
        self.input_receive_times.append((offset, count, self.now[0]))
        return tuple(self.words[offset:offset + count])

    def read_snapshot(
        self,
        *,
        include_ao_commands=True,
        cached_ao_commands=None,
        cached_ao_commands_received_monotonic_s=None,
    ):
        self.snapshot_read_options.append(
            (
                include_ao_commands,
                cached_ao_commands,
                cached_ao_commands_received_monotonic_s,
            )
        )
        return super().read_snapshot(
            include_ao_commands=include_ao_commands,
            cached_ao_commands=cached_ao_commands,
            cached_ao_commands_received_monotonic_s=cached_ao_commands_received_monotonic_s,
        )

    def read_holding_registers(self, offset, count):
        self.calls.append(("fc03", offset, count))
        self.now[0] += 0.020
        self.holding_receive_times.append((offset, count, self.now[0]))
        if (offset, count) == (0, 4):
            return self.ao_commands
        assert (offset, count) == (96, 1)
        return (self.mailbox_sequence,)

    def write_single_register(self, address, value):
        self.register_writes.append((address, value))

    def write_multiple_registers(self, offset, words):
        self.calls.append(("fc16", offset, tuple(words)))


def test_monitor_snapshot_reads_complete_image_and_fresh_ao_commands_each_poll():
    client = MonitorReadSpy()
    snapshots = [client.read_monitor_snapshot() for _ in range(2)]

    assert client.calls == [
        ("fc04", 0, 125), ("fc03", 0, 4),
        ("fc04", 0, 125), ("fc03", 0, 4),
    ]
    assert all(len(snapshot.words) == 125 for snapshot in snapshots)
    for snapshot, input_read, holding_read in zip(
        snapshots, client.input_receive_times, client.holding_receive_times
    ):
        assert snapshot.words == tuple(client.words)
        assert snapshot.input_word_received_monotonic_s == (input_read[2],) * 125
        assert snapshot.received_monotonic_s == input_read[2]
        assert snapshot.ao_commands == client.ao_commands
        assert snapshot.ao_commands_received_monotonic_s == holding_read[2]
        assert snapshot.ao_commands_fresh is True
        assert snapshot.ao_commands_fresh_at(now_monotonic_s=client.now[0])
        assert snapshot.fc04_elapsed_ms == pytest.approx(10.0)
        assert snapshot.fc03_elapsed_ms == pytest.approx(20.0)


def test_monitor_snapshot_helpers_use_full_image_receive_time_for_all_words():
    client = MonitorReadSpy()
    snapshot = replace(
        client.read_monitor_snapshot(),
        received_monotonic_s=1.0,
        input_word_received_monotonic_s=(1.0,) * DIRECT_INPUT_WORDS,
        ao_commands_received_monotonic_s=1.0,
    )
    word_time = 1.0
    assert snapshot.map_supported
    assert all(received_s == word_time for received_s in snapshot.input_word_received_monotonic_s)
    assert snapshot.input_word_fresh(91, now_monotonic_s=word_time + 0.699)
    assert not snapshot.input_word_fresh(91, now_monotonic_s=word_time + 0.700)
    assert not snapshot.input_word_fresh(91, now_monotonic_s=word_time + 0.701)
    assert snapshot.effective_source_age_ms(
        91, now_monotonic_s=word_time + 1.0
    ) == 1020


@pytest.mark.parametrize("map_version", (7, 8))
def test_disarmed_full_snapshot_immediately_validates_supported_map(map_version):
    client = MonitorReadSpy(map_version=map_version)
    service = DirectPsocService(client, clock=lambda: client.now[0])
    supported = service.poll()
    assert supported.words[80] == map_version
    assert supported.map_supported
    assert supported.ao_commands_fresh
    service.arm()
    assert service.enabled
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]


@pytest.mark.parametrize("map_version", (0, 6, 9))
def test_disarmed_unsupported_map_fails_closed_without_heartbeat(map_version):
    bad_client = MonitorReadSpy(map_version=map_version)
    bad_service = DirectPsocService(bad_client, clock=lambda: bad_client.now[0])
    unsupported = bad_service.poll()
    assert unsupported.words[80] == map_version
    assert not unsupported.map_supported
    assert bad_service.command_status == "map_mismatch"
    assert bad_client.register_writes == []
    with pytest.raises(DirectPsocSafetyError, match="supported Unit-100 map snapshot"):
        bad_service.arm()
    assert not bad_service.enabled
    assert bad_client.register_writes == []


def test_armed_service_refreshes_full_image_each_poll_without_fc03():
    client = MonitorReadSpy()
    service = DirectPsocService(
        client,
        clock=lambda: client.now[0],
        sleeper=lambda duration: client.now.__setitem__(0, client.now[0] + duration),
    )

    snapshot = service.poll()
    assert client.calls == [("fc04", 0, 125), ("fc03", 0, 4)]
    assert client.snapshot_read_options == [(True, None, None)]
    assert snapshot.map_supported
    assert snapshot.ao_commands_fresh
    assert service.snapshot.ao_commands_fresh_at(now_monotonic_s=client.now[0])
    assert client.register_writes == []
    assert not any(call[0] == "fc16" for call in client.calls)
    service.arm()

    cached_ao_commands = service.snapshot.ao_commands
    cached_ao_received_s = service.snapshot.ao_commands_received_monotonic_s
    client.calls.clear()
    client.snapshot_read_options.clear()
    put_i32(client.words, 32, 1_234_000)
    first_armed_snapshot = service.poll()
    first_image_received_s = first_armed_snapshot.input_word_received_monotonic_s[0]
    put_i32(client.words, 32, -2_345_000)
    second_armed_snapshot = service.poll()
    assert client.calls == [
        ("fc04", 0, 125),
        ("fc04", 0, 125),
    ]
    assert client.snapshot_read_options == []
    assert first_armed_snapshot.ina_current_ma_x1000[0] == 1_234_000
    assert second_armed_snapshot.ina_current_ma_x1000[0] == -2_345_000
    assert first_armed_snapshot.received_monotonic_s == first_image_received_s
    assert first_image_received_s < second_armed_snapshot.received_monotonic_s
    assert first_armed_snapshot.input_word_received_monotonic_s == (
        first_image_received_s,
    ) * 125
    assert second_armed_snapshot.input_word_received_monotonic_s == (
        second_armed_snapshot.received_monotonic_s,
    ) * 125
    for snapshot in (first_armed_snapshot, second_armed_snapshot):
        assert snapshot.fc04_elapsed_ms == pytest.approx(10.0)
        assert snapshot.safety_fc04_elapsed_ms == snapshot.fc04_elapsed_ms
        assert snapshot.safety_received_monotonic_s == snapshot.received_monotonic_s
        assert not snapshot.ao_commands_fresh
        assert snapshot.fc03_elapsed_ms is None
        assert snapshot.ao_commands_fresh_at(now_monotonic_s=client.now[0])
        assert len(snapshot.words) == 125
        assert snapshot.ao_commands == cached_ao_commands
        assert snapshot.ao_commands_received_monotonic_s == cached_ao_received_s


def test_unarmed_poll_is_read_only_and_arm_seeds_from_mailbox_hr96():
    service, client, now = make_service()
    service.poll()
    assert client.command_writes == []
    assert client.register_writes == []
    service.arm()
    assert service.enabled
    assert service._sequence == 900  # HR96 mailbox, not accepted-sequence IR96 (40).
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]
    service.poll()
    assert client.register_writes == [(48, 1)]
    now[0] += 0.05
    service.poll()
    assert len(client.register_writes) == 1
    now[0] += 0.051
    service.poll()
    assert len(client.register_writes) == 2
    assert client.snapshot_reads[0][0] is True
    assert all(read_ao for read_ao, _cache in client.snapshot_reads[1:]) is False


def make_fault_service():
    service, client, now = make_service()
    client.motion_state = MOTION_FAULT
    client.motion_fault = 0x0004
    service.poll()
    assert service.snapshot.motion_state == MOTION_FAULT
    assert service.snapshot.motion_fault == 0x0004
    return service, client, now


@pytest.mark.parametrize(
    "blocked_state",
    (
        "disconnected", "stale", "no_fault", "fault_zero_bits",
        "fault_bits_without_state", "unsupported_map", "armed", "busy",
    ),
)
def test_reset_fault_rejects_unsafe_preconditions_without_writes(blocked_state):
    if blocked_state in ("no_fault", "fault_zero_bits", "fault_bits_without_state"):
        service, client, now = make_service()
        if blocked_state == "fault_zero_bits":
            client.motion_state = MOTION_FAULT
        elif blocked_state == "fault_bits_without_state":
            client.motion_fault = 0x0004
        service.poll()
    else:
        service, client, now = make_fault_service()

    if blocked_state == "disconnected":
        client.connected = False
    elif blocked_state == "stale":
        now[0] += 0.701
    elif blocked_state == "unsupported_map":
        client.words[80] = 5
        service.poll()
    elif blocked_state == "armed":
        service._armed = True
    elif blocked_state == "busy":
        service._busy = True

    with pytest.raises(DirectPsocSafetyError):
        service.reset_fault()

    assert client.register_writes == []
    assert client.coil_writes == []
    assert client.command_writes == []


def test_reset_fault_revalidates_fresh_fault_snapshot_after_sequence_seed():
    service, client, now = make_fault_service()
    seed_sequence = service._seed_sequence

    def slow_seed():
        seed_sequence()
        now[0] += 0.701

    service._seed_sequence = slow_seed

    with pytest.raises(DirectPsocSafetyError, match="fresh supported Unit-100 map snapshot"):
        service.reset_fault()

    assert client.command_writes == []
    assert client.register_writes == []
    assert client.coil_writes == []


def test_reset_fault_requires_matching_acceptance_and_idle_fault_clear_terminal_state():
    service, client, _now = make_fault_service()
    service._enabled_mask = 0x0007

    sequence = service.reset_fault()
    offset, packet = client.command_writes[-1]
    assert sequence == 901
    assert offset == 96
    assert len(packet) == 16
    assert packet[0] == sequence
    assert packet[1] == CMD_RESET_FAULT
    assert packet[2:12] == [0] * 10
    assert packet[12] == 0x0007
    assert packet[13:16] == [0, 0, 0]
    assert service.busy
    assert not service.enabled

    client.accepted_sequence = sequence - 1
    client.motion_state = MOTION_IDLE
    client.motion_fault = 0
    service.poll()
    assert service.busy
    assert service.command_status == "awaiting_acceptance"
    assert service.enabled_mask == 0x0007

    client.accepted_sequence = sequence
    service.poll()
    assert not service.busy
    assert service.command_status == "done"
    assert service.enabled_mask == 0
    assert not service.enabled
    assert len(client.command_writes) == 1
    assert client.register_writes == []
    assert client.coil_writes == []


def test_reset_fault_reports_correlated_retained_fault_as_failure():
    service, client, _now = make_fault_service()
    service._enabled_mask = 0x0007

    sequence = service.reset_fault()
    client.accepted_sequence = sequence
    client.motion_state = MOTION_FAULT
    client.motion_fault = 0x0004
    service.poll()

    assert not service.busy
    assert service.command_status == "fault"
    assert service.enabled_mask == 0
    assert not service.enabled
    assert len(client.command_writes) == 1
    assert client.register_writes == []
    assert client.coil_writes == []


def test_armed_poll_skips_secondary_fc03_and_preserves_heartbeat_margin():
    service, client, now = make_service()
    service.poll()
    service.arm()
    client.fc04_elapsed_ms = 125.0
    client.fc03_elapsed_ms = 78.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.125)
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.045)

    first = service.poll()
    second = service.poll()

    assert client.snapshot_reads == [
        (True, None),
        (False, (1000, 2000, 12000, 16000)),
        (False, (1000, 2000, 12000, 16000)),
        (False, (1000, 2000, 12000, 16000)),
    ]
    assert first.safety_fc04_elapsed_ms == 125.0
    assert first.fc03_elapsed_ms is None
    assert first.ao_commands_fresh is False
    assert second.fc03_elapsed_ms is None
    assert service.enabled
    assert client.register_writes == [(48, 1), (48, 2), (48, 3)]


def test_due_heartbeat_follows_fc04_when_remaining_lease_allows_the_read():
    service, client, now = make_service()
    client.fc04_elapsed_ms = 94.0
    service.poll()
    service.arm()
    service.poll()
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]

    # At 250 ms elapsed, this 94 ms read still fits the 500 ms lease. The
    # ordinary heartbeat follows the read because the 100 ms interval is due.
    now[0] += 0.156
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.094)
    client.fc04_elapsed_ms = 94.0

    snapshot = service.poll()

    assert snapshot.map_supported
    assert service.enabled
    assert client.events[-2:] == [("snapshot", False), ("heartbeat", 2)]
    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
        (PLC_WATCHDOG_HEARTBEAT_HR, 2),
    ]


def test_due_heartbeat_response_must_return_before_previous_lease_deadline():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service._keepalive_mode = "legacy"
    service._last_heartbeat_s = 20.0
    service._armed_since_s = 20.0
    service._last_armed_safety_read_ms = 94.0
    service._heartbeat_response_budget_ms = 50.0
    now[0] = 20.400
    service.snapshot = client.read_monitor_snapshot()
    initial_writes = len(client.register_writes)
    # The fake accepts/logs the request before delaying the FC06 echo. This
    # response lands exactly on the request-start lease deadline.
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.100)

    with pytest.raises(
        DirectPsocSafetyError,
        match=(
            r"HR48 heartbeat response returned after the previous output watchdog lease elapsed"
            r" \(500\.0 ms\)"
        ),
    ):
        service.poll()

    assert len(client.register_writes) == initial_writes + 1
    assert client.events[-1] == ("heartbeat", 2)
    assert not service.enabled
    assert service.snapshot is None


def test_rearm_late_heartbeat_reports_fresh_arm_fc04_not_prior_poll():
    service, client, now = make_service()
    service.poll()
    service.arm()
    client.fc04_elapsed_ms = 94.0
    service.poll()
    assert service._watchdog_current_fc04_ms == pytest.approx(94.0)

    service.disarm()
    assert service._watchdog_current_fc04_ms == pytest.approx(94.0)
    service.snapshot = client.read_monitor_snapshot()
    client.fc04_elapsed_ms = 73.0
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.500)

    with pytest.raises(
        DirectPsocSafetyError,
        match=(
            r"HR48 heartbeat response returned after the previous output watchdog lease elapsed"
            r" \(500\.0 ms\); controls disarmed without another write; timing \["
            r"previous HR48 RTT=0\.0 ms, response budget=50\.0 ms, "
            r"pre-read elapsed=unavailable, pre-write elapsed=0\.0 ms, "
            r"pre-write budget=50\.0 ms, last completed FC04=73\.0 ms, "
            r"current FC04=73\.0 ms, current HR48 RTT=500\.0 ms\]"
        ),
    ):
        service.arm()

    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
        (PLC_WATCHDOG_HEARTBEAT_HR, 2),
    ]
    assert not service.enabled


def test_pre_poll_heartbeat_is_skipped_when_snapshot_stale_before_lease_forecast():
    service, client, now = make_service()
    service.poll()
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.070)
    service.arm()
    assert service._heartbeat_response_budget_ms == pytest.approx(80.0)
    initial_writes = len(client.register_writes)
    initial_reads = len(client.snapshot_reads)

    # Lease time remains at 431 ms, but cached safety telemetry is older than
    # its unchanged 250 ms limit. Refuse before FC04 or an HR48 write.
    now[0] += 0.361
    with pytest.raises(
        DirectPsocSafetyError,
        match="Armed poll refused",
    ):
        service.poll()

    assert len(client.register_writes) == initial_writes
    assert len(client.snapshot_reads) == initial_reads
    assert not service.enabled
    assert service.command_status == "uncertain"
    assert service.snapshot is None


def test_arm_starts_watchdog_lease_immediately_after_final_revalidation():
    service, client, now = make_service()
    service.poll()
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.040)

    service.arm()

    assert service.enabled
    assert client.events[-1] == ("heartbeat", 1)
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]
    assert service._armed_since_s == pytest.approx(20.0)
    assert service._last_heartbeat_s == pytest.approx(20.0)
    assert now[0] == pytest.approx(20.040)
    with pytest.raises(DirectPsocSafetyError, match="already armed"):
        service.arm()
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]


@pytest.mark.parametrize("response_ms", (500, 501, 531))
def test_arm_rejects_hr48_response_at_or_after_previous_lease_deadline(response_ms):
    service, client, now = make_service()
    service.poll()
    client.after_heartbeat_return = lambda: now.__setitem__(
        0, now[0] + response_ms / 1000.0
    )

    with pytest.raises(
        DirectPsocSafetyError,
        match=r"HR48 heartbeat response returned after the previous output watchdog lease elapsed",
    ):
        service.arm()

    # The fake records the attempted request, but a late FC06 response never
    # installs a lease or leaves the service armed.
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]
    assert not service.enabled
    assert service.snapshot is None
    assert service._last_heartbeat_s is None


def test_fc06_response_budget_schedules_heartbeat_after_fc04_within_lease():
    service, client, now = make_service()
    client.fc04_elapsed_ms = 75.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.075)
    service.poll()  # Establish a measured 75 ms FC04 cost.
    service.arm()

    now[0] += 0.100  # Respect the minimum heartbeat spacing.
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.020)
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.075)

    snapshot = service.poll()

    assert PRE_POLL_HEARTBEAT_RESPONSE_BUDGET_MS == 50
    assert snapshot.map_supported
    assert service.enabled
    assert client.events[-2:] == [("snapshot", False), ("heartbeat", 2)]
    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
        (PLC_WATCHDOG_HEARTBEAT_HR, 2),
    ]
    # The FC04 refresh fits inside the lease, then one 20 ms FC06 refresh is
    # sent because the 100 ms heartbeat interval elapsed during the read.
    assert now[0] - service._last_heartbeat_s == pytest.approx(0.020)


def test_observed_fc06_rtt_expands_budget_and_preserves_next_heartbeat_cadence():
    service, client, now = make_service()
    client.fc04_elapsed_ms = 40.0
    service.poll()
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.070)

    service.arm()

    assert service._heartbeat_response_budget_ms == pytest.approx(80.0)
    now[0] += 0.030  # Reach the 100 ms minimum from the Arm heartbeat start.
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.040)

    snapshot = service.poll()

    assert snapshot.map_supported
    assert service.enabled
    assert client.events[-2:] == [("snapshot", False), ("heartbeat", 2)]
    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
        (PLC_WATCHDOG_HEARTBEAT_HR, 2),
    ]
    # The next successful, faster FC06 response does not reduce the observed
    # high-water RTT budget.
    assert service._heartbeat_response_budget_ms == pytest.approx(80.0)


@pytest.mark.parametrize("safety_read_ms", (334.0, 335.0))
def test_arm_disarms_when_safety_read_and_measured_hr48_rtt_cannot_fit_lease(
    safety_read_ms,
):
    service, client, now = make_service()
    service.poll()
    client.fc04_elapsed_ms = safety_read_ms
    client.before_snapshot_return = lambda: now.__setitem__(
        0, now[0] + safety_read_ms / 1000.0
    )
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.078)

    with pytest.raises(
        DirectPsocSafetyError,
        match=(
            rf"HR48 accepted: armed safety FC04 \({safety_read_ms:.1f} ms\) plus "
            r"HR48 response budget \(88\.0 ms\) cannot fit a renewal inside the "
            r"500 ms request-start watchdog lease"
        ),
    ):
        service.arm()

    # One arming heartbeat may be acknowledged, but the service refuses to
    # continue when its observed read/response budgets cannot renew the lease.
    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]
    assert not service.enabled
    assert service.snapshot is None
    assert service.command_status == "uncertain"


def test_short_armed_reads_renew_across_worker_100ms_ticks_without_lease_drift():
    now = [20.0]
    client = FakeDirectClient(lambda: now[0])

    def delay_heartbeat_response():
        now[0] += 0.078
        client.after_heartbeat_return = delay_heartbeat_response

    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.010)
    service = DirectPsocService(
        client,
        clock=lambda: now[0],
        sleeper=lambda duration: now.__setitem__(0, now[0] + duration),
    )
    service.poll()
    client.after_heartbeat_return = delay_heartbeat_response
    service.arm()
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)

    # Match DirectPsocPanel's absolute 100 ms scheduler: after each poll,
    # next_poll = max(next_poll + 100 ms, now).
    next_poll = now[0] + 0.012
    for _ in range(20):
        if now[0] < next_poll:
            now[0] = next_poll
        service.poll()
        next_poll = max(next_poll + 0.100, now[0])
        assert service.enabled

    assert len(client.heartbeat_write_times) == 21
    intervals_ms = [
        (later - earlier) * 1000.0
        for earlier, later in zip(
            client.heartbeat_write_times, client.heartbeat_write_times[1:]
        )
    ]
    assert intervals_ms == pytest.approx([100.0] * 20)
    assert service._last_armed_safety_read_ms == pytest.approx(10.0)


def test_rearm_uses_observed_heartbeat_rtt_without_charging_a_phantom_prior_cycle():
    now = [20.0]
    client = FakeDirectClient(lambda: now[0])
    service = DirectPsocService(
        client,
        clock=lambda: now[0],
        sleeper=lambda duration: now.__setitem__(0, now[0] + duration),
    )
    service.poll()

    def delay_safety_read():
        now[0] += 0.078

    def delay_heartbeat_response():
        now[0] += 0.078
        client.after_heartbeat_return = delay_heartbeat_response

    client.fc04_elapsed_ms = 78.0
    client.before_snapshot_return = delay_safety_read
    client.after_heartbeat_return = delay_heartbeat_response

    service.arm()
    assert service.enabled
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)

    service.disarm()
    assert not service.enabled
    # The full arming FC04 leaves the AO mirror explicitly cached; refresh it
    # from FC03 before starting the next arm attempt.
    client.before_snapshot_return = None
    service.poll()
    client.before_snapshot_return = delay_safety_read
    service.arm()

    # Re-arming after the 78 ms RTT was learned must use the immediate
    # request-start lease for the first HR48, then forecast the next cycle
    # from the completed 78 ms response: 78 + 78 + 88 = 244 ms.
    assert service.enabled
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)
    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
        (PLC_WATCHDOG_HEARTBEAT_HR, 2),
    ]
    assert client.heartbeat_write_times == pytest.approx([20.078, 20.234])


def test_78ms_read_and_heartbeat_response_sustain_worker_cadence_with_guard():
    now = [20.0]
    client = FakeDirectClient(lambda: now[0])
    service = DirectPsocService(
        client,
        clock=lambda: now[0],
        sleeper=lambda duration: now.__setitem__(0, now[0] + duration),
    )
    service.poll()

    def delay_safety_read():
        now[0] += 0.078

    def delay_heartbeat_response():
        now[0] += 0.078
        client.after_heartbeat_return = delay_heartbeat_response

    client.fc04_elapsed_ms = 78.0
    client.before_snapshot_return = delay_safety_read
    client.after_heartbeat_return = delay_heartbeat_response
    service.arm()
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)

    # The worker's absolute deadline was scheduled 100 ms after the preceding
    # poll. Arm blocked past that deadline, so the first worker poll runs as
    # soon as Arm returns and subsequent cycles run immediately when late.
    next_poll = 20.100
    for _ in range(20):
        if now[0] < next_poll:
            now[0] = next_poll
        service.poll()
        next_poll = max(next_poll + 0.100, now[0])
        assert service.enabled

    assert len(client.heartbeat_write_times) == 21
    intervals_ms = [
        (later - earlier) * 1000.0
        for earlier, later in zip(
            client.heartbeat_write_times, client.heartbeat_write_times[1:]
        )
    ]
    assert intervals_ms == pytest.approx([156.0] * 20)
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)
    assert service._last_armed_safety_read_ms == pytest.approx(78.0)


@pytest.mark.parametrize("expected_read_ms", (334.0, 335.0))
def test_completed_78ms_heartbeat_projects_read_and_reply_without_double_budget(
    expected_read_ms,
):
    service, client, now = make_service()
    service.poll()
    client.fc04_elapsed_ms = 78.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.078)
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.078)
    service.arm()

    assert service.enabled
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)
    # Exercise the forecast using a previously measured read duration. At 334
    # ms the projected 78 + 334 + 88 equals the lease and must fail strictly.
    service._last_armed_safety_read_ms = expected_read_ms
    reads_before = len(client.snapshot_reads)
    writes_before = len(client.register_writes)

    with pytest.raises(DirectPsocSafetyError, match="Armed poll refused"):
        service.poll()

    assert len(client.snapshot_reads) == reads_before
    assert len(client.register_writes) == writes_before
    assert not service.enabled


@pytest.mark.parametrize("unexpected_read_ms", (334.0, 335.0))
def test_unexpected_slow_safety_read_never_sends_late_heartbeat(unexpected_read_ms):
    service, client, now = make_service()
    service.poll()
    client.fc04_elapsed_ms = 78.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.078)
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.078)
    service.arm()
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)
    writes_before = len(client.register_writes)

    client.fc04_elapsed_ms = unexpected_read_ms
    client.before_snapshot_return = lambda: now.__setitem__(
        0, now[0] + unexpected_read_ms / 1000.0
    )
    with pytest.raises(
        DirectPsocSafetyError,
        match=r"HR48 heartbeat not sent: remaining output watchdog lease .*response budget 88\.0 ms",
    ):
        service.poll()

    assert len(client.register_writes) == writes_before
    assert client.events[-1] == ("snapshot", False)
    assert not service.enabled
    assert service.snapshot is None


def test_heartbeat_request_start_refuses_exact_response_budget_headroom():
    service, client, now = make_service()
    service.poll()
    client.fc04_elapsed_ms = 78.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.078)
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.078)
    service.arm()
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)
    writes_before = len(client.register_writes)

    # The request-start lease has 88 ms remaining, exactly the measured
    # response budget. Equality is insufficient for a safe early write.
    service._last_heartbeat_s = 20.0
    now[0] = 20.412
    with pytest.raises(
        DirectPsocSafetyError,
        match=r"HR48 heartbeat not sent: remaining output watchdog lease 88\.0 ms",
    ):
        service._begin_watchdog_write(
            "HR48 heartbeat", minimum_response_window_ms=88.0
        )

    assert len(client.register_writes) == writes_before
    assert not service.enabled


@pytest.mark.parametrize("worker_jitter_ms", (249.0, 250.0))
def test_heartbeat_poll_refreshes_snapshot_at_249_and_250ms_worker_jitter(
    worker_jitter_ms,
):
    service, client, now = make_service()
    service.poll()
    client.fc04_elapsed_ms = 78.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.078)

    def delay_heartbeat_response():
        now[0] += 0.078
        client.after_heartbeat_return = delay_heartbeat_response

    client.after_heartbeat_return = delay_heartbeat_response
    service.arm()
    assert service._heartbeat_response_budget_ms == pytest.approx(88.0)
    writes_before = len(client.register_writes)
    reads_before = len(client.snapshot_reads)

    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.078)
    now[0] += worker_jitter_ms / 1000.0

    snapshot = service.poll()
    assert snapshot.map_supported
    assert service.enabled
    assert len(client.register_writes) == writes_before + 1
    assert len(client.snapshot_reads) == reads_before + 1


def test_poll_without_renewal_headroom_refuses_before_read_or_write():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()
    initial_writes = len(client.register_writes)
    now[0] += 0.451
    client.fc04_elapsed_ms = 50.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.050)

    with pytest.raises(DirectPsocSafetyError, match="Armed poll refused"):
        service.poll()

    assert len(client.register_writes) == initial_writes
    assert client.events[-1] == ("snapshot", False)
    assert not service.enabled


def test_successful_ao_write_updates_cached_command_mirror():
    service, client, _now = make_service()
    service.poll()
    service.arm()

    service.write_ao(0, 4321)

    assert service.snapshot.ao_commands == (4321, 2000, 12000, 16000)
    assert service.snapshot.ao_commands_fresh is False


def test_ao_write_then_disarm_requires_a_later_fc03_read_before_rearm():
    service, client, now = make_service()
    service.poll()
    service.arm()

    service.write_ao(0, 4321)
    service.disarm()
    now[0] += 0.050

    assert service.snapshot.ao_commands == (4321, 2000, 12000, 16000)
    assert service.snapshot.ao_commands_fresh is False
    assert service.snapshot.ao_commands_fresh_at(now[0])
    writes_before_blocked_arm = (
        list(client.register_writes),
        list(client.coil_writes),
        list(client.command_writes),
    )

    with pytest.raises(DirectPsocSafetyError, match="fresh"):
        service.arm()

    assert not service.enabled
    assert (
        client.register_writes,
        client.coil_writes,
        client.command_writes,
    ) == writes_before_blocked_arm

    # A disarmed monitor poll reads FC03 again and refreshes the command mirror.
    refreshed = service.poll()
    assert client.snapshot_reads[-1][0] is True
    assert refreshed.ao_commands == (4321, 2000, 12000, 16000)
    assert refreshed.ao_commands_fresh is True
    assert refreshed.ao_commands_fresh_at(now[0])

    writes_before_rearm = (
        list(client.register_writes),
        list(client.coil_writes),
        list(client.command_writes),
    )
    service.arm()
    assert service.enabled
    assert (
        client.register_writes,
        client.coil_writes,
        client.command_writes,
    ) == (
        writes_before_rearm[0] + [(PLC_WATCHDOG_HEARTBEAT_HR, 2)],
        writes_before_rearm[1],
        writes_before_rearm[2],
    )


def test_arm_revalidates_freshness_after_slow_sequence_seed():
    service, client, now = make_service()
    service.poll()

    def slow_sequence_seed():
        now[0] += 0.701

    service._seed_sequence = slow_sequence_seed

    with pytest.raises(DirectPsocSafetyError):
        service.arm()

    assert not service.enabled
    assert client.register_writes == []
    assert client.coil_writes == []
    assert client.command_writes == []


def test_successful_poll_after_watchdog_deadline_disarms_without_heartbeat():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()
    enabled_sequence = service.submit("enable", axis=0)
    complete_command(service, client, enabled_sequence)
    assert service.enabled_mask == 1
    now[0] += 0.1
    service.poll()
    service.submit("enable", axis=1)
    assert service.busy
    heartbeat_count = len(client.register_writes)
    command_count = len(client.command_writes)

    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.500)
    with pytest.raises(DirectPsocSafetyError, match="Output watchdog lease expired before heartbeat refresh"):
        service.poll()

    assert not service.enabled
    assert service.enabled_mask == 0
    assert not service.busy
    assert service.command_status == "uncertain"
    assert service.snapshot is None
    assert len(client.command_writes) == command_count
    assert len(client.register_writes) == heartbeat_count


def test_expired_watchdog_lease_is_not_revived_before_poll():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()
    heartbeat_count = len(client.register_writes)
    now[0] += 0.500

    with pytest.raises(
        DirectPsocSafetyError,
        match="Output watchdog lease expired before heartbeat refresh",
    ):
        service.poll()

    assert len(client.register_writes) == heartbeat_count
    assert not service.enabled


def test_successful_poll_with_measured_response_headroom_can_heartbeat():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()
    assert len(client.register_writes) == 1

    # The 449 ms safety read leaves 51 ms for the next HR48 response, which
    # fits strictly inside the 500 ms request-start lease.
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.449)
    snapshot = service.poll()

    assert snapshot.map_supported
    assert service.enabled
    assert len(client.register_writes) == 2


def test_slow_first_poll_after_arm_disarms_without_heartbeat():
    service, client, now = make_service()
    service.poll()
    service.arm()
    client.fc04_elapsed_ms = 180.0
    client.fc03_elapsed_ms = 80.0
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.500)

    with pytest.raises(
        DirectPsocSafetyError,
        match=(
            r"Output watchdog lease expired before heartbeat refresh; elapsed since "
            r"last heartbeat/arm 500\.0 ms.*FC04 180\.0 ms, "
            r"FC03 not polled \(AO command cached\), poll total 500\.0 ms"
        ),
    ):
        service.poll()

    assert client.register_writes == [(PLC_WATCHDOG_HEARTBEAT_HR, 1)]
    assert client.command_writes == []
    assert not service.enabled
    assert service.enabled_mask == 0
    assert not service.busy
    assert service.command_status == "uncertain"
    assert service.snapshot is None


def test_first_poll_within_deadline_but_without_response_headroom_sends_nothing():
    service, client, now = make_service()
    service.poll()
    service.arm()
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.499)

    with pytest.raises(
        DirectPsocSafetyError,
        match=(
            r"HR48 heartbeat not sent: remaining output watchdog lease 1\.0 ms "
            r"is not greater than the measured response budget 50\.0 ms"
        ),
    ):
        service.poll()

    assert not service.enabled
    assert service.command_status == "uncertain"
    assert service.snapshot is None
    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
    ]


def test_sync_219ms_read_after_31ms_delay_stays_within_500ms_lease():
    service, client, now = make_service()
    service.poll()
    service.arm()
    heartbeat_count = len(client.register_writes)
    now[0] += 0.031
    client.before_snapshot_return = lambda: now.__setitem__(0, now[0] + 0.219)

    snapshot = service.poll()

    assert snapshot.map_supported
    assert now[0] == pytest.approx(20.250)
    assert service.enabled
    assert len(client.register_writes) == heartbeat_count + 1
    assert client.heartbeat_write_times[-1] == pytest.approx(20.250)


def test_slow_heartbeat_response_fails_before_command_advancement():
    service, client, now = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("enable", axis=0)
    client.accepted_sequence = sequence
    client.motion_state = MOTION_DONE
    now[0] += 0.101
    client.after_heartbeat_return = lambda: now.__setitem__(0, now[0] + 0.399)

    with pytest.raises(
        DirectPsocSafetyError,
        match="HR48 heartbeat response returned after the previous output watchdog lease elapsed",
    ):
        service.poll()

    assert client.register_writes == [
        (PLC_WATCHDOG_HEARTBEAT_HR, 1),
        (PLC_WATCHDOG_HEARTBEAT_HR, 2),
    ]
    assert len(client.command_writes) == 1
    assert service.command_status == "uncertain"
    assert not service.enabled
    assert service.enabled_mask == 0
    assert not service.busy
    assert service.snapshot is None


def test_arm_rejects_stale_wrong_map_and_active_motion():
    service, client, now = make_service()
    service.poll()
    client.words[80] = 5
    service.snapshot = client.read_snapshot()
    with pytest.raises(DirectPsocSafetyError, match="fresh supported Unit-100 map snapshot"):
        service.arm()
    client.words[80] = 7
    client.motion_state = MOTION_EXECUTING
    service.snapshot = client.read_snapshot()
    with pytest.raises(DirectPsocSafetyError, match="active"):
        service.arm()
    client.motion_state = 0
    service.snapshot = client.read_snapshot()
    now[0] += 0.701
    with pytest.raises(DirectPsocSafetyError, match="fresh"):
        service.arm()


def test_arm_rejects_unknown_motion_state():
    service, client, _ = make_service()
    client.motion_state = 6
    service.poll()
    with pytest.raises(DirectPsocSafetyError, match="unknown or not safe"):
        service.arm()
    assert not service.enabled
    assert client.command_writes == []
    assert client.register_writes == []


def test_arm_fault_error_includes_raw_state_and_fault_reason_without_writing():
    service, client, _now = make_service()
    client.motion_state = MOTION_FAULT
    client.motion_fault = 0x0002
    service.poll()

    with pytest.raises(
        DirectPsocSafetyError,
        match=r"state=4, fault=0x0002 \(RTU error\)",
    ):
        service.arm()

    assert not service.enabled
    assert client.register_writes == []
    assert client.command_writes == []


@pytest.mark.parametrize(
    ("motion_state", "motion_fault"),
    ((MOTION_IDLE, 1), (MOTION_FAULT, 0)),
)
def test_armed_idle_fault_disarms_and_stops_hr48(motion_state, motion_fault):
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()
    enable_sequence = service.submit("enable", axis=0)
    complete_command(service, client, enable_sequence)
    assert service.enabled_mask == 1
    heartbeat_count = len(client.register_writes)

    client.motion_state = motion_state
    client.motion_fault = motion_fault
    now[0] += 0.101
    snapshot = service.poll()

    assert snapshot.motion_state == motion_state
    assert snapshot.motion_fault == motion_fault
    assert service.command_status == "fault"
    assert not service.enabled
    assert service.enabled_mask == 0
    assert not service.busy
    assert len(client.register_writes) == heartbeat_count


def test_armed_idle_unknown_motion_state_disarms_before_heartbeat():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()
    enable_sequence = service.submit("enable", axis=0)
    complete_command(service, client, enable_sequence)
    assert service.enabled_mask == 1
    heartbeat_count = len(client.register_writes)
    client.motion_state = 6
    now[0] += 0.101

    snapshot = service.poll()

    assert snapshot.motion_state == 6
    assert service.command_status == "motion_state_unknown"
    assert not service.enabled
    assert service.enabled_mask == 0
    assert len(client.register_writes) == heartbeat_count


@pytest.mark.parametrize(
    "motion_state",
    (MOTION_IDLE, MOTION_DISPATCHING, MOTION_EXECUTING, MOTION_DONE, MOTION_STOPPING),
)
def test_busy_command_waits_for_sequence_match_across_known_motion_states(motion_state):
    service, client, now = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("enable", axis=0)
    client.accepted_sequence = sequence - 1
    client.motion_state = motion_state
    now[0] += 0.101

    service.poll()

    assert service.enabled
    assert service.busy
    assert service.enabled_mask == 0
    assert service.command_status == "awaiting_acceptance"
    assert len(client.register_writes) == 2


def test_map_change_while_armed_stops_hr48_and_disarms_even_when_idle():
    service, client, _ = make_service()
    service.poll()
    service.arm()
    service.poll()
    assert len(client.register_writes) == 1
    client.words[80] = 5
    service.poll()
    assert not service.enabled
    assert service.command_status == "map_mismatch"
    assert len(client.register_writes) == 1


def test_stop_requires_previously_verified_map_and_is_available_when_unarmed():
    service, client, _ = make_service()
    with pytest.raises(
        DirectPsocSafetyError,
        match="previously verified supported Unit-100 map snapshot",
    ):
        service.submit("stop")
    assert client.command_writes == []

    service.poll()
    sequence = service.submit("stop")
    packet = client.command_writes[-1][1]
    assert sequence == 901
    assert packet[1] == CMD_STOP
    assert packet[12] == 0x0007
    assert not service.enabled


def test_stop_rejects_a_confirmed_wrong_map_without_writing():
    service, client, _ = make_service()
    service.poll()
    client.words[80] = 5
    service.poll()
    with pytest.raises(
        DirectPsocSafetyError,
        match="previously verified supported Unit-100 map snapshot",
    ):
        service.submit("stop")
    assert client.command_writes == []


def test_stop_is_allowed_with_stale_previously_verified_map():
    service, client, now = make_service()
    service.poll()
    now[0] += 0.701
    sequence = service.submit("stop")
    packet = client.command_writes[-1][1]
    assert sequence == 901
    assert packet[1] == CMD_STOP
    assert packet[12] == 0x0007
    assert not service.enabled


def test_fc16_echo_does_not_complete_enable_until_matching_sequence_and_done():
    service, client, _ = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("enable", axis=0)
    offset, packet = client.command_writes[-1]
    assert offset == 96
    assert len(packet) == 16
    assert (packet[0], packet[1], packet[12]) == (901, CMD_ENABLE, 1)
    assert service.command_status == "awaiting_acceptance"
    assert service.busy
    assert service.enabled_mask == 0

    complete_command(service, client, sequence, state=MOTION_DISPATCHING)
    assert service.command_status == "executing"
    assert service.busy
    assert service.enabled_mask == 0

    complete_command(service, client, sequence)
    assert service.command_status == "done"
    assert not service.busy
    assert service.enabled_mask == 1
    assert service.enable_known_mask == 1


def read_home_config(service, client, *, axis=0, masks=(0, 1, 0, 0)):
    client.home_config_words = masks
    sequence = service.submit("read_home_config", axis)
    packet = client.command_writes[-1][1]
    assert (packet[0], packet[1], packet[12]) == (
        sequence, CMD_READ_HOME_CONFIG, 1 << axis
    )
    complete_command(service, client, sequence)
    assert service.busy
    service.poll()  # Consume the correlated masks from the next FC04 image.
    return sequence


def test_read_home_config_waits_for_correlated_done_then_uses_fc04_mirror():
    service, client, _now = make_service()
    service.poll()
    with pytest.raises(DirectPsocSafetyError, match="Arm"):
        service.submit("read_home_config", 0)

    service.arm()
    client.home_config_words = (0b010, 0b010, 0b010, 0)
    sequence = service.submit("read_home_config", 1)
    assert client.command_writes[-1][1][1] == CMD_READ_HOME_CONFIG
    assert (112, 4) not in client.holding_register_reads

    complete_command(service, client, sequence - 1)
    assert service.busy
    assert (112, 4) not in client.holding_register_reads

    complete_command(service, client, sequence)
    assert service.busy
    assert (112, 4) not in client.holding_register_reads
    service.poll()

    assert not service.busy
    assert service.command_status == "done"
    assert client.holding_register_reads.count((112, 4)) == 0
    assert service.home_config_masks == (0b010, 0b010, 0b010, 0)
    assert service.home_config_axis == 1
    assert service.home_config_sequence == sequence


def test_home_offset_encodes_signed_absolute_count_and_matching_timeout():
    service, client, now = make_service()
    service.poll()
    service.arm()
    read_home_config(service, client, axis=1, masks=(0b010, 0b010, 0b010, 0))

    target = -0x1234567
    sequence = service.submit("home_offset", 1, target, 135, 42)
    packet = client.command_writes[-1][1]

    assert packet[0] == sequence
    assert packet[1] == CMD_HOME_OFFSET
    assert packet[12] == 0b010
    assert _i32(packet, 6) == target
    assert _i32(packet, 4) == 0
    assert _i32(packet, 8) == 0
    assert packet[2:4] == [42, 135]
    assert packet[10:12] == [0, 60_000]
    assert packet[13:16] == [135, 135, 135]
    assert service._active_deadline_s == now[0] + 60.0
    assert [entry[1][1] for entry in client.command_writes] == [
        CMD_READ_HOME_CONFIG, CMD_HOME_OFFSET
    ]

    complete_command(service, client, sequence)
    assert service.enabled_mask == 0b010
    assert service.enable_known_mask == 0b010


@pytest.mark.parametrize("timeout_ms", (1, 25_000, 0xFFFF_FFFF))
def test_home_offset_timeout_argument_matches_mailbox_and_service_deadline(timeout_ms):
    service, client, now = make_service()
    service.poll()
    service.arm()
    read_home_config(service, client)

    service.submit("home_offset", 0, -200, 77, 20, timeout_ms)
    packet = client.command_writes[-1][1]
    encoded_timeout_ms = (packet[10] << 16) | packet[11]
    assert encoded_timeout_ms == timeout_ms
    assert service._active_deadline_s == now[0] + timeout_ms / 1000.0


def test_home_offset_requires_fresh_matching_config_and_rejects_no_limit_mode():
    service, client, now = make_service()
    service.poll()
    service.arm()

    with pytest.raises(DirectPsocSafetyError, match="matching.*HOME CONFIG"):
        service.submit("home_offset", 0, 100, 50, 10)
    assert client.command_writes == []

    read_home_config(service, client, axis=0, masks=(0, 1, 0, 0b001))
    with pytest.raises(DirectPsocSafetyError, match="noLimit"):
        service.submit("home_offset", 0, 100, 50, 10)
    assert len(client.command_writes) == 1

    now[0] += 10.0
    assert service.home_config_masks is None
    service.snapshot = client.read_snapshot()
    with pytest.raises(DirectPsocSafetyError, match="matching.*HOME CONFIG"):
        service.submit("home_offset", 0, 100, 50, 10)


def test_home_config_fc04_cache_is_available_without_a_separate_guarded_read():
    service, client, _now = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("read_home_config", 0)
    complete_command(service, client, sequence)

    # Restrictive legacy FC03 budget values no longer block CMD8 cache consume.
    client.fc04_elapsed_ms = 100.0
    service._heartbeat_response_budget_ms = 100.0
    client.home_config_words = (0, 1, 0, 0)
    service.poll()

    assert (112, 4) not in client.holding_register_reads
    assert service.enabled
    assert service.command_status == "done"
    assert service.home_config_masks == (0, 1, 0, 0)


def test_home_config_read_requires_its_done_identity_and_valid_axis_mask():
    service, client, _now = make_service()
    service.poll()
    service.arm()
    client.home_config_words = (0, 0b001, 0, 0)
    sequence = service.submit("read_home_config", 0)

    client.active_command = CMD_HOME_OFFSET
    complete_command(service, client, sequence)
    assert service.busy
    assert (112, 4) not in client.holding_register_reads

    client.active_command = CMD_READ_HOME_CONFIG
    complete_command(service, client, sequence)
    service.poll()
    assert service.home_config_masks is None
    assert service.busy
    assert service.command_status == "awaiting_acceptance"
    with pytest.raises(DirectPsocSafetyError, match="correlated command result"):
        service.submit("home_offset", 0, 10, 20, 10)


@pytest.mark.parametrize("command", ("read_home_config", "home_offset"))
def test_wrong_done_command_identity_times_out_to_one_stop(command):
    service, client, now = make_service()
    service.poll()
    service.arm()
    config_reads_before = client.holding_register_reads.count((112, 4))
    if command == "home_offset":
        read_home_config(service, client)
        config_reads_before = client.holding_register_reads.count((112, 4))
        sequence = service.submit("home_offset", 0, 1234, 80, 20, 200)
        wrong_command = CMD_READ_HOME_CONFIG
        expected_timeout_s = 0.2
    else:
        sequence = service.submit("read_home_config", 0)
        wrong_command = CMD_HOME_OFFSET
        expected_timeout_s = 8.0

    client.active_command = wrong_command
    client.accepted_sequence = sequence
    client.motion_state = MOTION_DONE
    service.poll()
    assert service.busy
    assert service.command_status == "awaiting_acceptance"

    # Continue healthy polls so the watchdog remains renewed while the
    # command-specific deadline expires.
    for _ in range(int(expected_timeout_s * 10) + 2):
        if service._active_command == "stop":
            break
        now[0] += 0.1
        service.poll()

    assert service._active_command == "stop"
    assert service.busy
    assert service.command_status == "timeout_stopping"
    assert not service.enabled
    assert client.command_writes[-1][1][1] == CMD_STOP
    assert sum(packet[1] == CMD_STOP for _offset, packet in client.command_writes) == 1
    assert client.holding_register_reads.count((112, 4)) == config_reads_before
    assert service.home_config_masks is None

    stop_sequence = client.command_writes[-1][1][0]
    complete_command(service, client, sequence)  # The old DONE cannot complete STOP.
    assert service.busy
    complete_command(service, client, stop_sequence)
    assert not service.busy
    assert service.command_status == "timeout"
    assert service.enable_known_mask == 0
    assert not service.enabled
    assert sum(packet[1] == CMD_STOP for _offset, packet in client.command_writes) == 1


@pytest.mark.parametrize("command", ("read_home_config", "home_offset"))
@pytest.mark.parametrize("late_s", (0.0, 0.001), ids=("deadline", "late"))
def test_matching_done_at_or_after_deadline_is_stopped_without_completion(command, late_s):
    service, client, now = make_service()
    service.poll()
    service.arm()
    config_reads_before = client.holding_register_reads.count((112, 4))
    if command == "home_offset":
        read_home_config(service, client)
        config_reads_before = client.holding_register_reads.count((112, 4))
        sequence = service.submit("home_offset", 0, -4321, 95, 25, 200)
        expected_active_command = CMD_HOME_OFFSET
    else:
        sequence = service.submit("read_home_config", 0)
        expected_active_command = CMD_READ_HOME_CONFIG

    deadline = service._active_deadline_s
    while now[0] + 0.1 < deadline:
        now[0] += 0.1
        service.poll()
    now[0] = deadline + late_s
    client.accepted_sequence = sequence
    client.active_command = expected_active_command
    client.motion_state = MOTION_DONE
    service.poll()

    assert service._active_command == "stop"
    assert service.command_status == "timeout_stopping"
    assert service.busy
    assert not service.enabled
    assert service.enabled_mask == 0
    assert service.enable_known_mask == 0
    assert client.command_writes[-1][1][1] == CMD_STOP
    assert client.holding_register_reads.count((112, 4)) == config_reads_before
    assert service.home_config_masks is None

    stop_sequence = client.command_writes[-1][1][0]
    complete_command(service, client, sequence)
    assert service.busy
    complete_command(service, client, stop_sequence)
    assert not service.busy
    assert service.command_status == "timeout"
    assert service.enable_known_mask == 0
    assert not service.enabled
    assert sum(packet[1] == CMD_STOP for _offset, packet in client.command_writes) == 1


@pytest.mark.parametrize("command", ("read_home_config", "home_offset"))
def test_correlated_fault_at_home_deadline_takes_fault_path_without_timeout_stop(command):
    service, client, now = make_service()
    service.poll()
    service.arm()
    enable_sequence = service.submit("enable", axis=2)
    complete_command(service, client, enable_sequence)
    assert service.enable_known_mask == 0b100
    if command == "home_offset":
        read_home_config(service, client, masks=(0, 0b001, 0, 0))
        config_reads_before = client.holding_register_reads.count((112, 4))
        sequence = service.submit("home_offset", 0, 123, 50, 10, 200)
        expected_active_command = CMD_HOME_OFFSET
    else:
        config_reads_before = client.holding_register_reads.count((112, 4))
        sequence = service.submit("read_home_config", 0)
        expected_active_command = CMD_READ_HOME_CONFIG

    deadline = service._active_deadline_s
    while now[0] + 0.1 < deadline:
        now[0] += 0.1
        service.poll()
    now[0] = deadline
    client.accepted_sequence = sequence
    client.active_command = expected_active_command
    client.motion_state = MOTION_FAULT
    client.motion_fault = 0x0004
    service.poll()

    assert not service.busy
    assert service.command_status == "fault"
    assert not service.enabled
    assert service.enabled_mask == 0
    assert service.enable_known_mask == 0
    assert sum(packet[1] == CMD_STOP for _offset, packet in client.command_writes) == 0
    assert client.holding_register_reads.count((112, 4)) == config_reads_before
    assert service.home_config_masks is None


def test_pending_home_config_deadline_sends_stop_before_fc03():
    service, client, now = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("read_home_config", 0)
    deadline = service._active_deadline_s
    done_time = deadline - 0.1
    while now[0] + 0.05 < done_time:
        now[0] += 0.05
        service.poll()
    now[0] = done_time
    client.accepted_sequence = sequence
    client.active_command = CMD_READ_HOME_CONFIG
    client.motion_state = MOTION_DONE
    service.poll()
    assert service.command_status == "reading_home_config"
    assert (112, 4) not in client.holding_register_reads

    service._write_watchdog_heartbeat()
    now[0] = deadline
    service.poll()
    assert service._active_command == "stop"
    assert service.command_status == "timeout_stopping"
    assert client.holding_register_reads.count((112, 4)) == 0
    assert service.home_config_masks is None

    stop_sequence = client.command_writes[-1][1][0]
    complete_command(service, client, sequence)
    assert service.busy
    complete_command(service, client, stop_sequence)
    assert not service.busy
    assert service.command_status == "timeout"


def test_correlated_fc04_home_config_cache_completes_without_fc03():
    service, client, now = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("read_home_config", 0)
    deadline = service._active_deadline_s
    done_time = deadline - 0.1
    while now[0] + 0.1 < done_time:
        now[0] += 0.1
        service.poll()
    now[0] = done_time
    client.accepted_sequence = sequence
    client.active_command = CMD_READ_HOME_CONFIG
    client.motion_state = MOTION_DONE
    client.home_config_words = (0, 1, 0, 0)
    service.poll()
    assert service.command_status == "reading_home_config"

    service.poll()

    assert client.holding_register_reads.count((112, 4)) == 0
    assert service.home_config_masks == (0, 1, 0, 0)
    assert service.command_status == "done"
    assert not service.busy
    assert service.enabled


def test_home_config_read_rejects_invalid_axis_mask():
    service, client, _now = make_service()
    service.poll()
    service.arm()
    client.home_config_words = (0, 0, 0, 0)
    sequence = service.submit("read_home_config", 0)
    complete_command(service, client, sequence)
    service.poll()
    assert service.home_config_masks is None
    assert service.command_status == "home_config_invalid"
    with pytest.raises(DirectPsocSafetyError, match="matching.*HOME CONFIG"):
        service.submit("home_offset", 0, 10, 20, 10)


def test_unrelated_submit_stop_and_new_session_clear_home_config_and_enable_knowledge():
    service, client, _now = make_service()
    service.poll()
    service.arm()
    read_home_config(service, client)
    enable_sequence = service.submit("enable", axis=0)
    assert service.home_config_masks is None
    complete_command(service, client, enable_sequence)
    assert service.enable_known_mask == 1

    read_home_config(service, client, axis=1, masks=(0b010, 0b010, 0, 0))
    service.submit("stop")
    assert service.home_config_masks is None
    assert service.enable_known_mask == 0

    # STOP never turns an unknown drive state into a known disabled state.
    complete_command(service, client, client.command_writes[-1][1][0])
    assert service.enable_known_mask == 0

    read_home_config(service, client)
    client.connection_generation += 1
    service.poll()
    assert service.home_config_masks is None
    assert service.enable_known_mask == 0
    assert not service.enabled



@pytest.mark.parametrize(
    ("feedback_age_ms", "status_age_ms", "elapsed_s", "accepted"),
    (
        (650, 20, 0.100, False),
        (20, 650, 0.100, False),
        (700, 20, 0.000, False),
        (20, 700, 0.000, False),
        (650, 20, 0.049, True),
    ),
)
def test_jog_uses_effective_feedback_and_axis_status_age(
    feedback_age_ms, status_age_ms, elapsed_s, accepted
):
    service, client, now = make_service()
    service.poll()
    service.arm()
    enable_sequence = service.submit("enable", axis=0)
    complete_command(service, client, enable_sequence)

    words = list(client.read_snapshot().words)
    words[120] = feedback_age_ms
    words[91] = status_age_ms
    service.snapshot = DirectPsocSnapshot(
        tuple(words), client.ao_commands, now[0] - elapsed_s
    )
    writes_before = len(client.command_writes)

    if accepted:
        service.submit("jog_plus", axis=0, step_counts=1)
        assert service.busy
        assert len(client.command_writes) == writes_before + 1
    else:
        expected_message = "fresh encoder" if feedback_age_ms + elapsed_s * 1000 >= 700 else "online/status"
        with pytest.raises(DirectPsocSafetyError, match=expected_message):
            service.submit("jog_plus", axis=0, step_counts=1)
        assert not service.busy
        assert len(client.command_writes) == writes_before


@pytest.mark.parametrize(
    ("received_time", "now"),
    ((1.0, 0.999), (float("nan"), 1.0), (float("inf"), 2.0), (1.0, float("nan"))),
)
def test_received_fresh_rejects_negative_or_nonfinite_elapsed(received_time, now):
    snapshot = DirectPsocSnapshot(tuple(valid_words()), (0, 0, 4000, 4000), received_time)
    assert not snapshot.received_fresh(now)
    assert not snapshot.motion_fresh(axis=0, now_monotonic_s=now)


@pytest.mark.parametrize("command", ("enable", "disable"))
def test_enable_disable_reject_effectively_stale_axis_status(command):
    service, client, now = make_service()
    service.poll()
    service.arm()
    words = list(client.read_snapshot().words)
    words[91] = 650
    service.snapshot = DirectPsocSnapshot(
        tuple(words), client.ao_commands, now[0] - 0.100
    )

    with pytest.raises(DirectPsocSafetyError, match="online/status data is stale"):
        service.submit(command, axis=0)
    assert client.command_writes == []


def test_step_jog_uses_fresh_signed_counts_and_bounded_movej_mailbox():
    service, client, now = make_service()
    service.poll()
    service.arm()
    enable_seq = service.submit("enable", axis=0)
    complete_command(service, client, enable_seq)

    sequence = service.submit("jog_plus", axis=0, step_counts=100)
    packet = client.command_writes[-1][1]
    assert (packet[0], packet[1], packet[12]) == (902, CMD_MOVE_J, 1)
    assert _i32(packet, 4) == -12245
    assert packet[2:4] == [10, 10]
    assert packet[10:12] == [0, 8000]
    assert packet[13:16] == [10, 10, 10]
    complete_command(service, client, sequence)

    with pytest.raises(ValueError, match="1..1000"):
        service.submit("jog_minus", axis=0, step_counts=1001)

    client.words[120] = FEEDBACK_MAX_AGE_MS
    service.poll()
    with pytest.raises(DirectPsocSafetyError, match="fresh encoder"):
        service.submit("jog_minus", axis=0, step_counts=1)
    assert len(client.command_writes) == 2


def test_stop_preempts_busy_command_and_always_targets_all_axes():
    service, client, _ = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("enable", axis=0)
    assert service.busy
    stop_sequence = service.submit("stop")
    assert stop_sequence == sequence + 1
    assert client.command_writes[-1][0] == 96
    packet = client.command_writes[-1][1]
    assert packet[1] == CMD_STOP
    assert packet[12] == 0x0007
    assert service.busy


def test_delayed_stop_write_response_disarms_without_replay():
    service, client, now = make_service()
    service.poll()
    service.arm()
    service.poll()  # Start HR48 watchdog heartbeat.
    assert service.enabled
    client.after_command_return = lambda: now.__setitem__(0, now[0] + 0.501)

    with pytest.raises(
        DirectPsocSafetyError,
        match="STOP write response returned after the previous output watchdog lease elapsed",
    ):
        service.submit("stop")

    assert len(client.command_writes) == 1
    assert client.command_writes[0][1][1] == CMD_STOP
    assert not service.enabled
    assert service.enabled_mask == 0
    assert not service.busy
    assert service.command_status == "uncertain"


def test_motion_timeout_sends_one_stop_then_disarms_without_heartbeat():
    service, client, now = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("enable", axis=0)
    # Keep the watchdog lease refreshed while the independent 8 s motion
    # deadline elapses; a single 8 s polling gap must fail closed instead.
    for _ in range(81):
        now[0] += 0.1
        service.poll()
    assert len(client.command_writes) == 2
    assert client.command_writes[0][1][1] == CMD_ENABLE
    assert client.command_writes[1][1][1] == CMD_STOP
    stop_sequence = client.command_writes[1][1][0]
    assert client.command_writes[1][1][12] == 0x0007
    assert service.command_status == "timeout_stopping"
    assert not service.enabled

    now[0] += 0.1
    complete_command(service, client, stop_sequence)
    assert service.command_status == "timeout"
    assert not service.busy
    assert len(client.command_writes) == 2
    assert all(address == PLC_WATCHDOG_HEARTBEAT_HR for address, _ in client.register_writes)


def test_uncertain_command_or_heartbeat_is_never_replayed_and_disarms():
    service, client, now = make_service()
    service.poll()
    service.arm()
    client.fail_next_command_write = True
    with pytest.raises(DirectPsocSafetyError, match="not replayed"):
        service.submit("enable", axis=0)
    assert len(client.command_writes) == 1
    assert not service.enabled
    assert service.enabled_mask == 0

    # Explicit re-arm after a fresh read is needed; a failed HR48 exchange is
    # likewise not retried and cannot leave the service armed.
    client.connected = True
    service.poll()
    service.arm()
    client.fail_next_heartbeat = True
    now[0] += 0.101
    with pytest.raises(TimeoutError, match="HR48 timeout"):
        service.poll()
    assert not service.enabled
    assert len(client.register_writes) == 2


def test_jog_rejects_target_overflow_without_transmitting():
    service, client, _ = make_service()
    put_i32(client.words, 100, (1 << 31) - 1)
    service.poll()
    service.arm()
    enable_seq = service.submit("enable", axis=0)
    complete_command(service, client, enable_seq)
    with pytest.raises(ValueError, match="out of range"):
        service.submit("jog_plus", axis=0, step_counts=1)
    assert len(client.command_writes) == 1


def test_disconnected_poll_disarms_forgets_enable_and_does_not_issue_stop():
    service, client, _ = make_service()
    service.poll()
    service.arm()
    sequence = service.submit("enable", axis=0)
    complete_command(service, client, sequence)
    assert service.enabled_mask == 1
    client.connected = False
    before = len(client.command_writes)
    with pytest.raises(DirectPsocSafetyError, match="connection is closed"):
        service.poll()
    assert not service.enabled
    assert service.enabled_mask == 0
    assert len(client.command_writes) == before

