from __future__ import annotations

import pytest
from scara_studio.psoc_direct import (
    CMD_SET_HOME_SPEED,
    CMD_STOP,
    COMMAND_TIMEOUT_S,
    DIRECT_INPUT_WORDS,
    MOTION_DONE,
    MOTION_EXECUTING,
    MOTION_FAULT,
    MOTION_IDLE,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
)


class _Clock:
    def __init__(self, now: float = 20.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Client:
    connected = True
    connection_generation = 7
    timeout_s = 1.0

    def __init__(self):
        self.mailbox_sequence = 40
        self.command_writes: list[tuple[int, list[int]]] = []
        self.write_attempts = 0
        self.fail_next_command_write = False

    def read_holding_registers(self, offset: int, count: int):
        if (offset, count) == (96, 1):
            return (self.mailbox_sequence,)
        raise AssertionError(f"Unexpected FC03 read {offset}:{count}")

    def write_multiple_registers(self, offset: int, words):
        self.write_attempts += 1
        if self.fail_next_command_write:
            self.fail_next_command_write = False
            self.connected = False
            raise TimeoutError("simulated command write timeout")
        self.command_writes.append((offset, list(words)))
        self.mailbox_sequence = words[0]


def _snapshot(
    now: float,
    *,
    sequence: int = 40,
    state: int = MOTION_IDLE,
    fault: int = 0,
    active_command: int = 0,
    online_mask: int = 0b111,
    axis_status: tuple[int, int, int] = (1, 1, 1),
    received_at: float | None = None,
) -> DirectPsocSnapshot:
    words = [0] * DIRECT_INPUT_WORDS
    words[80] = 7
    words[91:94] = [10, 10, 10]
    words[96:99] = [sequence, state, fault]
    words[113] = active_command
    words[99] = online_mask
    words[106:109] = axis_status
    words[120] = 10
    sample_time = now if received_at is None else received_at
    return DirectPsocSnapshot(tuple(words), (1000, 2000, 12000, 16000), sample_time)


def _service(*, asynchronous: bool = False, now: float = 20.0):
    clock = _Clock(now)
    client = _Client()
    service_type = DirectPsocAsyncService if asynchronous else DirectPsocService
    service = service_type(client, clock=clock)
    service.snapshot = _snapshot(now)
    service._armed = True
    if asynchronous:
        service._async_arm_confirmed = True
        service._keepalive_mode = "legacy"
    service._sequence_seeded = True
    service._sequence = 40
    service._armed_since_s = now
    service._last_heartbeat_s = now
    service._last_armed_safety_read_ms = 1.0
    service._watchdog_current_fc04_ms = 1.0
    service._heartbeat_response_budget_ms = 5.0
    service._referenced_axis_mask = 0b111
    service._enabled_mask = 0b111
    service._enable_known_mask = 0b111
    for axis in range(3):
        service._store_home_config((0b101, 0b111, 0b101, 0), axis, 39, 7, now)
    return service, client, clock


def _finish_generator(generator):
    while True:
        try:
            next(generator)
        except StopIteration as stopped:
            return stopped.value


def _async_submit(service, *args, **kwargs):
    now = service._clock()

    def publish(words, command, axis_mask, *, timeout_ms=None, timed_out=False):
        service._test_published_words = tuple(words)
        service._record_motion_identity(words, axis_mask)
        service._mark_command_published(
            words,
            command,
            axis_mask,
            now,
            timeout_ms=timeout_ms,
            timed_out=timed_out,
        )
        if False:
            yield None
        return now, now

    service._write_command_async = publish
    return _finish_generator(service._submit_async(*args, **kwargs))


@pytest.mark.parametrize("axis", (0, 1, 2))
def test_set_home_speed_packs_cmd11_with_one_axis_and_unsigned_rpm(axis):
    service, client, now = _service()
    rpm = (1, 654, 3000)[axis]

    sequence = service.submit(
        "set_home_speed", axis=axis, speed_rpm=rpm, acceleration=0
    )

    offset, words = client.command_writes[-1]
    assert offset == 96
    assert sequence == 41
    assert words[0:4] == [41, CMD_SET_HOME_SPEED, 0, rpm]
    assert words[4:12] == [0] * 8
    assert words[12] == 1 << axis
    assert words[13:16] == [rpm if index == axis else 0 for index in range(3)]
    assert service._active_command == "set_home_speed"
    assert service._active_sequence == sequence
    assert service._active_axis_mask == 1 << axis
    assert service._active_deadline_s == now.now + COMMAND_TIMEOUT_S
    assert service.referenced_axis_mask == 0b111
    assert service.enabled_mask == 0b111


def test_async_set_home_speed_uses_the_same_cmd11_mailbox_contract():
    service, _client, now = _service(asynchronous=True)

    sequence = _async_submit(
        service, "set_home_speed", axis=2, speed_rpm=275, acceleration=0
    )

    assert sequence == 41
    identity = service.active_motion_identity
    assert identity is not None
    assert identity.command_code == CMD_SET_HOME_SPEED
    assert identity.axis_mask == 0b100
    words = service._test_published_words
    assert words[0:4] == (41, CMD_SET_HOME_SPEED, 0, 275)
    assert words[12] == 0b100
    assert words[13:16] == (0, 0, 275)
    assert service._active_command == "set_home_speed"
    assert service._active_deadline_s == now.now + COMMAND_TIMEOUT_S


@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_set_home_speed_requires_armed_idle_fresh_online_axis_and_matching_config(asynchronous):
    service, client, now = _service(asynchronous=asynchronous)
    service._armed = False
    with pytest.raises(DirectPsocSafetyError, match="Arm"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    assert client.write_attempts == 0

    service._armed = True
    service._busy = True
    with pytest.raises(DirectPsocSafetyError, match="Wait for the correlated"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    service._busy = False

    service.snapshot = _snapshot(now.now, received_at=now.now - 0.8)
    with pytest.raises(DirectPsocSafetyError, match="snapshot"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    service.snapshot = _snapshot(now.now)

    service.snapshot = _snapshot(now.now, online_mask=0b001)
    with pytest.raises(DirectPsocSafetyError, match="not reported online"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    service.snapshot = _snapshot(now.now, axis_status=(1, 0, 1))
    with pytest.raises(DirectPsocSafetyError, match="not stopped"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    service.snapshot = _snapshot(now.now)

    service._store_home_config((0b101, 0b111, 0b101, 0), 1, 39, 6, now.now)
    with pytest.raises(DirectPsocSafetyError, match="matching fresh HOME CONFIG"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    assert client.write_attempts == 0


@pytest.mark.parametrize("rpm", (0, 3001, -1, True))
@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_set_home_speed_rejects_invalid_rpm_without_writing(asynchronous, rpm):
    service, client, _now = _service(asynchronous=asynchronous)

    with pytest.raises(ValueError, match="Motion speed"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=rpm, acceleration=0)

    assert client.write_attempts == 0


@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_set_home_speed_rejects_stale_or_unsupported_home_config(asynchronous):
    service, client, now = _service(asynchronous=asynchronous)
    service._store_home_config((0, 0b111, 0, 0), 1, 39, 7, now.now - 9.1)
    with pytest.raises(DirectPsocSafetyError, match="matching fresh HOME CONFIG"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)

    service._store_home_config((0, 0b101, 0, 0), 1, 39, 7, now.now)
    with pytest.raises(DirectPsocSafetyError, match="not valid"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)

    service._store_home_config((0, 0b111, 0, 0b010), 1, 39, 7, now.now)
    with pytest.raises(DirectPsocSafetyError, match="noLimit"):
        _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=40, acceleration=0)
    assert client.write_attempts == 0


def _submit(service, asynchronous: bool, *args, **kwargs):
    if asynchronous:
        return _async_submit(service, *args, **kwargs)
    return service.submit(*args, **kwargs)


def test_set_home_speed_requires_single_axis_and_keeps_config_readback_non_numeric():
    service, client, _now = _service()

    with pytest.raises(ValueError, match="axis_mask is only supported"):
        service.submit(
            "set_home_speed", axis=1, speed_rpm=40, acceleration=0, axis_mask=0b110
        )

    # Map v7 reports masks and correlated identity only; it has no numeric
    # HmSpeed readback to expose as an actual-value property.
    assert service.home_config_for_axis(1) == ((0b101, 0b111, 0b101, 0), 1, 39, 7)
    assert not hasattr(service, "home_speed_rpm")
    assert client.write_attempts == 0


@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_set_home_speed_completes_only_on_exact_cmd11_sequence_and_done(asynchronous):
    service, _client, now = _service(asynchronous=asynchronous)
    sequence = _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=80, acceleration=0)
    if asynchronous:
        service._active_sequence = sequence

    accepted = _snapshot(
        now.now, sequence=sequence, state=MOTION_EXECUTING, active_command=CMD_SET_HOME_SPEED
    )
    _advance(service, asynchronous, accepted, now.now)
    assert service.busy
    assert service.command_status == "executing"

    wrong_sequence_done = _snapshot(
        now.now, sequence=(sequence - 1) & 0xFFFF,
        state=MOTION_DONE, active_command=CMD_SET_HOME_SPEED,
    )
    _advance(service, asynchronous, wrong_sequence_done, now.now)
    assert service.busy

    wrong_command_done = _snapshot(
        now.now, sequence=sequence, state=MOTION_DONE, active_command=10
    )
    _advance(service, asynchronous, wrong_command_done, now.now)
    assert service.busy
    assert service.command_status == "awaiting_acceptance"

    exact_done = _snapshot(
        now.now, sequence=sequence, state=MOTION_DONE, active_command=CMD_SET_HOME_SPEED
    )
    _advance(service, asynchronous, exact_done, now.now)
    assert not service.busy
    assert service.command_status == "done"
    assert service.referenced_axis_mask == 0b111


def test_stop_preempts_home_speed_and_late_home_done_cannot_finish_stop():
    service, client, now = _service()
    home_sequence = service.submit(
        "set_home_speed", axis=1, speed_rpm=80, acceleration=0
    )

    stop_sequence = service.submit("stop")

    assert stop_sequence != home_sequence
    assert service._active_command == "stop"
    assert service._active_sequence == stop_sequence
    assert client.command_writes[-1][1][1] == CMD_STOP
    assert service.referenced_axis_mask == 0

    _advance(
        service,
        False,
        _snapshot(
            now.now, sequence=home_sequence, state=MOTION_DONE,
            active_command=CMD_SET_HOME_SPEED,
        ),
        now.now,
    )
    assert service._active_command == "stop"
    assert service._active_sequence == stop_sequence
    assert service.busy


@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_set_home_speed_fault_is_not_done(asynchronous):
    service, _client, now = _service(asynchronous=asynchronous)
    sequence = _submit(service, asynchronous, "set_home_speed", axis=1, speed_rpm=80, acceleration=0)
    fault = _snapshot(
        now.now, sequence=sequence, state=MOTION_FAULT, fault=1, active_command=CMD_SET_HOME_SPEED
    )

    _advance(service, asynchronous, fault, now.now)

    assert not service.busy
    assert service.command_status == "fault"
    assert not service.enabled


def test_set_home_speed_deadline_sends_one_priority_stop_and_late_done_cannot_finish_it():
    service, client, now = _service()
    sequence = service.submit("set_home_speed", axis=1, speed_rpm=80, acceleration=0)
    now.now = service._active_deadline_s
    # A fresh watchdog lease allows the timeout path to issue its one priority STOP.
    service._last_heartbeat_s = now.now

    _advance(service, False, _snapshot(now.now), now.now)

    assert service._active_command == "stop"
    assert service.command_status == "timeout_stopping"
    stop_sequence = client.command_writes[-1][1][0]
    assert client.command_writes[-1][1][1] == CMD_STOP
    assert sum(words[1] == CMD_STOP for _offset, words in client.command_writes) == 1

    _advance(
        service,
        False,
        _snapshot(now.now, sequence=sequence, state=MOTION_DONE, active_command=CMD_SET_HOME_SPEED),
        now.now,
    )
    assert service._active_command == "stop"
    assert service._active_sequence == stop_sequence
    assert service.busy


def test_set_home_speed_timeout_emits_correlated_home_diagnostic(monkeypatch):
    service, _client, now = _service()
    service._busy = True
    service._active_command = "set_home_speed"
    service._active_sequence = 41
    service._active_axis_mask = 0b100
    service._active_started_s = now.now
    service._active_deadline_s = now.now + COMMAND_TIMEOUT_S
    messages = []
    # Other UI tests configure process logging; capture the diagnostic boundary
    # so this assertion does not depend on global logger handlers or propagation.
    monkeypatch.setattr("scara_studio.psoc_direct._log_diagnostic_warning", messages.append)

    service._log_home_command_timeout(service._active_deadline_s)

    assert len(messages) == 1
    assert "command=set_home_speed" in messages[0]
    assert "sequence=41" in messages[0]
    assert "axis_mask=0x04" in messages[0]


@pytest.mark.parametrize(
    ("mailbox_sequence", "accepted_sequence", "expected_sequence"),
    (
        (0, 1, 2),
        (0xFFFF, 1, 2),
        (41, 40, 42),
    ),
)
@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_home_command_sequence_skips_zero_and_current_accepted_token(
    mailbox_sequence, accepted_sequence, expected_sequence, asynchronous
):
    service, client, now = _service(asynchronous=asynchronous)
    client.mailbox_sequence = mailbox_sequence
    service._sequence = mailbox_sequence
    service._sequence_seeded = True
    service.snapshot = _snapshot(
        now.now,
        sequence=accepted_sequence,
        state=MOTION_DONE,
        active_command=CMD_STOP,
    )

    sequence = _submit(service, asynchronous, "read_home_config", axis=0)

    assert sequence == expected_sequence
    if asynchronous:
        assert service._test_published_words[0] == expected_sequence
    else:
        assert client.command_writes[-1][1][0] == expected_sequence


@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_stop_sequence_skips_current_accepted_token(asynchronous):
    service, client, now = _service(asynchronous=asynchronous)
    client.mailbox_sequence = 0
    service._sequence = 0
    service._sequence_seeded = True
    service.snapshot = _snapshot(
        now.now, sequence=1, state=MOTION_DONE, active_command=CMD_STOP
    )

    sequence = _submit(service, asynchronous, "stop")

    assert sequence == 2
    if asynchronous:
        assert service._test_published_words[0] == 2
    else:
        assert client.command_writes[-1][1][0] == 2


@pytest.mark.parametrize("asynchronous", (False, True), ids=("blocking", "async"))
def test_late_previous_stop_done_does_not_complete_home_config(asynchronous):
    service, _client, now = _service(asynchronous=asynchronous)
    service._sequence = 0
    service._sequence_seeded = True
    service.snapshot = _snapshot(
        now.now, sequence=1, state=MOTION_DONE, active_command=CMD_STOP
    )

    sequence = _submit(service, asynchronous, "read_home_config", axis=0)
    old_stop_done = _snapshot(
        now.now, sequence=1, state=MOTION_DONE, active_command=CMD_STOP
    )
    _advance(service, asynchronous, old_stop_done, now.now)

    assert sequence == 2
    assert service.busy
    assert service._active_command == "read_home_config"
    assert service._active_sequence == sequence


def test_set_home_speed_blocking_transport_failure_is_uncertain_and_never_replayed():
    service, client, _now = _service()
    client.fail_next_command_write = True

    with pytest.raises(DirectPsocSafetyError, match="outcome is uncertain"):
        service.submit("set_home_speed", axis=1, speed_rpm=80, acceleration=0)

    assert client.write_attempts == 1
    assert not client.connected
    assert not service.enabled
    assert not service.busy


def test_set_home_speed_async_disconnect_is_uncertain_and_not_replayed():
    service, client, _now = _service(asynchronous=True)
    sequence = _async_submit(
        service, "set_home_speed", axis=1, speed_rpm=80, acceleration=0
    )
    assert service.active_motion_identity is not None
    assert service.active_motion_identity.sequence == sequence

    # Model the async exchange failing after the mailbox write may have landed.
    client.command_writes.append((96, list(service._test_published_words)))
    client.write_attempts = 1
    client.connected = False
    service._flow_kind = "action"
    service._flow_token = "home-speed"
    service._flow_action_kind = "submit"
    service._handle_async_error(TimeoutError("simulated lost FC16 response"))

    assert client.write_attempts == 1
    assert not service.enabled
    assert not service.busy
    assert service.command_status == "disconnected"
    assert service.active_motion_identity is None


def _advance(service, asynchronous: bool, snapshot: DirectPsocSnapshot, now: float) -> None:
    service.snapshot = snapshot
    if asynchronous:
        _finish_generator(service._advance_command_async(snapshot, now))
    else:
        service._advance_command(snapshot, now)
