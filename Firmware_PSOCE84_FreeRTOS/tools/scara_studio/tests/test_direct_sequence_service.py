import struct

import pytest

from scara_studio.psoc_direct import (
    CMD_MOVE_J,
    DO_GROUP_MASKED_WRITE_HR,
    DO_GROUP_MASKED_WRITE_CAPABILITY,
    DO_RELAY_SYNC_READY,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
    MOTION_DONE,
    MOTION_IDLE,
)


def fresh_snapshot(now: float, *, capability: bool = True, sequence: int = 40,
                   state: int = MOTION_IDLE, fault: int = 0) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[81] = DO_GROUP_MASKED_WRITE_CAPABILITY if capability else 0
    words[96] = sequence
    words[97] = state
    words[98] = fault
    words[99] = 0x0007
    words[91:94] = [10, 10, 10]
    words[120] = 10
    return DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), now)


def fresh_do_ready_snapshot(now: float, *, capability: bool = True) -> DirectPsocSnapshot:
    snapshot = fresh_snapshot(now, capability=capability)
    words = list(snapshot.words)
    words[81] |= DO_RELAY_SYNC_READY
    return DirectPsocSnapshot(tuple(words), snapshot.ao_commands, now)


class RecordingClient:
    def __init__(self) -> None:
        self.connected = True
        self.connection_generation = 7
        self.register_writes: list[tuple[int, tuple[int, ...]]] = []
        self.coil_writes: list[tuple[int, bool]] = []

    def write_multiple_registers(self, offset: int, words) -> None:
        self.register_writes.append((offset, tuple(words)))

    def write_single_coil(self, address: int, value: bool) -> None:
        self.coil_writes.append((address, value))


class IncrementalClient:
    def __init__(self) -> None:
        self.connected = True
        self.connection_generation = 7
        self._pending = None
        self._response = None
        self._blocked = True
        self.started: list[tuple[int, bytes, int, float | None]] = []
        self._tid = 0

    @property
    def pending(self) -> bool:
        return self._pending is not None

    @property
    def pending_deadline_s(self) -> None:
        return None

    def begin_exchange(self, pdu: bytes, expected_function: int,
                       timeout_s: float | None = None) -> int:
        self._tid += 1
        self._pending = (self._tid, bytes(pdu), expected_function)
        self.started.append((self._tid, bytes(pdu), expected_function, timeout_s))
        return self._tid

    def pump_exchange(self):
        if self._blocked:
            return None
        self._blocked = True
        self._pending = None
        response, self._response = self._response, None
        return response

    def complete(self, response: bytes) -> None:
        self._response = bytes(response)
        self._blocked = False

    def close(self) -> None:
        self.connected = False
        self._pending = None
        self._response = None
        self.connection_generation += 1


def arm_for_write(service, snapshot: DirectPsocSnapshot, now: float,
                  enabled_mask: int = 0) -> None:
    service.snapshot = snapshot
    service._armed = True
    service._armed_since_s = now
    service._last_heartbeat_s = now
    service._enabled_mask = enabled_mask
    if isinstance(service, DirectPsocAsyncService):
        service._async_arm_confirmed = True
        service._keepalive_mode = "fc04"
        service._next_poll_s = now + 10.0


def test_write_do_group_uses_one_mask_value_fc16_and_never_fc05():
    now = 20.0
    client = RecordingClient()
    service = DirectPsocService(client, clock=lambda: now)
    arm_for_write(service, fresh_do_ready_snapshot(now), now)
    channels = (0, 1, 2, 3)

    service.write_do_group(channels, True)

    assert client.register_writes == [(DO_GROUP_MASKED_WRITE_HR, (0x000F, 0x000F))]
    assert client.coil_writes == []


def test_write_do_group_fails_closed_without_capability_or_for_damaged_channels():
    now = 20.0
    no_capability_client = RecordingClient()
    no_capability_service = DirectPsocService(
        no_capability_client, clock=lambda: now
    )
    arm_for_write(
        no_capability_service, fresh_do_ready_snapshot(now, capability=False), now
    )
    with pytest.raises(DirectPsocSafetyError, match="masked DO"):
        no_capability_service.write_do_group((0, 1), True)
    assert no_capability_client.register_writes == []
    assert no_capability_client.coil_writes == []

    damaged_client = RecordingClient()
    damaged_service = DirectPsocService(damaged_client, clock=lambda: now)
    damaged_service.set_damaged_do_channels((1,))
    arm_for_write(damaged_service, fresh_do_ready_snapshot(now), now)
    with pytest.raises(DirectPsocSafetyError, match="damaged"):
        damaged_service.write_do_group((0, 1), True)
    assert damaged_client.register_writes == []
    assert damaged_client.coil_writes == []


def test_move_counts_publishes_signed_absolute_targets_and_retains_identity_through_done():
    now = 20.0
    client = RecordingClient()
    service = DirectPsocService(client, clock=lambda: now)
    arm_for_write(service, fresh_snapshot(now, sequence=0xFFFF), now, enabled_mask=0b011)

    sequence = service.move_counts(
        0b011, (-123456789, 0x12345678, -2), 50, 10, 600000
    )

    assert sequence == 1
    offset, words = client.register_writes[0]
    assert offset == 96
    assert len(words) == 16
    assert words[:4] == (1, CMD_MOVE_J, 10, 50)
    assert words[4:10] == (0xF8A4, 0x32EB, 0x1234, 0x5678, 0xFFFF, 0xFFFE)
    assert words[10:13] == (0x0009, 0x27C0, 0b011)
    assert words[13:16] == (20, 50, 50)
    identity = service.active_motion_identity
    assert identity.sequence == sequence
    assert identity.command_code == CMD_MOVE_J
    assert identity.axis_mask == 0b011
    assert identity.session_generation == client.connection_generation

    terminal = list(fresh_snapshot(now, sequence=sequence, state=MOTION_DONE).words)
    terminal[113] = CMD_MOVE_J
    service._advance_command(DirectPsocSnapshot(tuple(terminal), (0, 0, 0, 0), now), now)
    assert not service.busy
    assert service.active_motion_identity == identity

    client.connection_generation += 1
    service._sync_client_session()
    assert service.active_motion_identity is None


def test_move_counts_requires_confirmed_enable_for_every_selected_axis():
    now = 20.0
    client = RecordingClient()
    service = DirectPsocService(client, clock=lambda: now)
    arm_for_write(service, fresh_snapshot(now), now, enabled_mask=0b001)

    with pytest.raises(DirectPsocSafetyError, match="confirmed enable"):
        service.move_counts(0b011, (1, 2, 3), 10, 1, 1000)
    assert client.register_writes == []


def test_async_write_do_group_sends_one_fc16_mask_value_request():
    now = [20.0]
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    arm_for_write(service, fresh_do_ready_snapshot(now[0]), now[0])
    channels = (0, 1, 2, 3)

    assert service.queue_action("write_do_group", channels, True, token="do-group")
    service.advance(now=now[0])
    tid, request, function, _timeout = client.started[-1]
    assert function == 16
    assert request == struct.pack(">BHHBHH", 16, DO_GROUP_MASKED_WRITE_HR, 2, 4,
                                  0x000F, 0x000F)

    client.complete(struct.pack(">BHH", 16, DO_GROUP_MASKED_WRITE_HR, 2))
    service.advance(now=now[0], io_ready=True)
    assert not client.pending
    assert ("action_finished", ("do-group", True, "DO group written", "write_do_group")) in service.drain_events()


def test_async_move_counts_assigns_identity_only_after_fc16_echo():
    now = [20.0]
    client = IncrementalClient()
    service = DirectPsocAsyncService(client, clock=lambda: now[0])
    arm_for_write(service, fresh_snapshot(now[0], sequence=41), now[0], enabled_mask=0b100)

    assert service.queue_action(
        "move_counts", 0b100, (100, 200, -300), 30, 8, 5000, token="move-j3"
    )
    service.advance(now=now[0])
    _tid, request, function, _timeout = client.started[-1]
    assert function == 16
    assert request[0] == 16
    assert struct.unpack(">HH", request[1:5]) == (96, 16)
    assert service.active_motion_identity is None

    client.complete(struct.pack(">BHH", 16, 96, 16))
    service.advance(now=now[0], io_ready=True)
    identity = service.active_motion_identity
    assert identity is not None
    assert identity.sequence == 42
    assert identity.command_code == CMD_MOVE_J
    assert identity.axis_mask == 0b100
    assert identity.session_generation == client.connection_generation

