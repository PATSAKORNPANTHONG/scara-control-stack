from __future__ import annotations

import pytest
from types import SimpleNamespace

from scara_studio.domain import validate_execution_mode, validate_project
from scara_studio.opcua_control import OP_DO, OpcUaControlService
from scara_studio.psoc_direct import (
    DO_GROUP_MASKED_WRITE_CAPABILITY,
    DO_GROUP_MASKED_WRITE_HR,
    DO_RELAY_SYNC_READY,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
)


class _OutputClient:
    connected = True

    def __init__(self) -> None:
        self.coil_writes: list[tuple[int, bool]] = []
        self.register_writes: list[tuple[int, tuple[int, ...]]] = []

    def write_single_coil(self, channel: int, value: bool) -> None:
        self.coil_writes.append((channel, value))

    def write_multiple_registers(self, address: int, values) -> None:
        self.register_writes.append((address, tuple(values)))


def _snapshot(now: float, status: int, *, relay_word_received_at: float | None = None):
    words = [0] * 125
    words[80] = 7
    words[81] = status
    times = [now] * 125
    if relay_word_received_at is not None:
        times[81] = relay_word_received_at
    return DirectPsocSnapshot(
        tuple(words), (0, 0, 0, 0), now,
        input_word_received_monotonic_s=tuple(times),
    )


def _armed_service(now: float, snapshot: DirectPsocSnapshot):
    client = _OutputClient()
    service = DirectPsocService(client, clock=lambda: now)
    service.set_damaged_do_channels(())
    service.snapshot = snapshot
    service._armed = True
    service._armed_since_s = now
    service._last_heartbeat_s = now
    return service, client


class _OpcUaClient:
    connected = True
    uncertain = False
    connection_generation = 1


def _armed_opcua_service(now: float, snapshot: DirectPsocSnapshot):
    service = OpcUaControlService(_OpcUaClient(), clock=lambda: now, sleeper=lambda _delay: None)
    service._owns_session = True
    service._session_id = 1
    service._armed = True
    service._snapshot = snapshot
    requests: list[tuple[int, dict[str, int]]] = []

    def submit(operation: int, **fields):
        requests.append((operation, fields))
        words = [0] * 125
        words[5] = 1 << fields["channel"]
        return SimpleNamespace(raw_words=tuple(words))

    service._submit_io = submit
    return service, requests


def _program(channel: int, *, mode: str, count_backend: bool = False):
    document = {
        "schema_version": 1,
        "document_id": f"do-{mode}-{channel}-{count_backend}",
        "name": "physical output scope",
        "revision": 1,
        "simulation_only": False,
        "machine_binding": {
            "machine_id": "unit100",
            "calibration_fingerprint": "00000000",
            "tool_fingerprint": "00000000",
            "verified_at": "2026-10-12T00:00:00Z",
        },
        "points": [],
        "tools": [],
        "execution_mode": mode,
        "blocks": [{
            "id": "set-do",
            "type": "set_do",
            "channel": channel,
            "value": True,
            "timeout_ms": 1000,
        }],
    }
    if mode == "codesys" and count_backend:
        document["codesys_execution"] = "encoder_counts"
    return document


def test_do1_to_do4_relay_gate_and_do5_rejection():
    now = 20.0
    service, client = _armed_service(
        now, _snapshot(now, DO_RELAY_SYNC_READY)
    )

    service.write_do(3, True)
    assert client.coil_writes == [(3, True)]

    with pytest.raises(ValueError, match="0..3"):
        service.write_do(4, True)
    assert client.coil_writes == [(3, True)]


@pytest.mark.parametrize(
    "snapshot",
    (
        _snapshot(20.0, 0),
        _snapshot(20.0, 0, relay_word_received_at=19.4),
    ),
    ids=("not-synchronized", "stale-relay-status"),
)
def test_do_write_requires_fresh_ir81_relay_sync(snapshot):
    service, client = _armed_service(20.0, snapshot)

    with pytest.raises(DirectPsocSafetyError, match="relay"):
        service.write_do(0, True)

    assert client.coil_writes == []
    assert client.register_writes == []


def test_codesys_manual_do_uses_ir81_gate_and_physical_four_output_limit():
    now = 20.0
    service, requests = _armed_opcua_service(now, _snapshot(now, DO_RELAY_SYNC_READY))

    service.write_do(3, True)
    assert requests == [(OP_DO, {"channel": 3, "value": 1})]
    with pytest.raises(ValueError, match="0..3"):
        service.write_do(4, True)
    assert len(requests) == 1

    for snapshot in (
        _snapshot(now, 0),
        _snapshot(now, 0, relay_word_received_at=now - 0.6),
    ):
        blocked, blocked_requests = _armed_opcua_service(now, snapshot)
        with pytest.raises(DirectPsocSafetyError, match="relay"):
            blocked.write_do(0, True)
        assert blocked_requests == []


def test_masked_do_group_uses_only_low_four_bits_and_requires_relay_sync():
    now = 20.0
    service, client = _armed_service(
        now,
        _snapshot(now, DO_GROUP_MASKED_WRITE_CAPABILITY | DO_RELAY_SYNC_READY),
    )

    service.write_do_group((0, 1, 2, 3), True)

    assert client.register_writes == [(DO_GROUP_MASKED_WRITE_HR, (0x000F, 0x000F))]
    assert client.coil_writes == []
    with pytest.raises(ValueError, match="0..3"):
        service.write_do_group((3, 4), True)

    unready_service, unready_client = _armed_service(
        now, _snapshot(now, DO_GROUP_MASKED_WRITE_CAPABILITY)
    )
    with pytest.raises(DirectPsocSafetyError, match="relay"):
        unready_service.write_do_group((0,), True)
    assert unready_client.register_writes == []


@pytest.mark.parametrize(
    ("mode", "count_backend"),
    (("direct_psoc", False), ("codesys", False), ("codesys", True)),
)
def test_physical_execution_allows_do4_and_rejects_legacy_do16(mode, count_backend):
    assert validate_execution_mode(_program(4, mode=mode, count_backend=count_backend), mode) == []

    legacy = _program(16, mode=mode, count_backend=count_backend)
    assert validate_project(legacy).data["blocks"][0]["channel"] == 16
    errors = validate_execution_mode(legacy, mode)
    assert any("DO16" in error and "DO1..DO4" in error for error in errors)


def test_di16_remains_valid_in_the_project_schema():
    document = _program(1, mode="codesys")
    document["blocks"] = [{
        "id": "wait-di16",
        "type": "wait_di",
        "channel": 16,
        "expected": True,
        "stable_ms": 50,
        "timeout_ms": 1000,
    }]

    assert validate_project(document).data["blocks"][0]["channel"] == 16


def test_simulation_only_documents_keep_generic_do_scope():
    document = _program(16, mode="codesys")
    document["simulation_only"] = True

    errors = validate_execution_mode(document, "codesys")
    assert not any("only physical DO1..DO4" in error for error in errors)
