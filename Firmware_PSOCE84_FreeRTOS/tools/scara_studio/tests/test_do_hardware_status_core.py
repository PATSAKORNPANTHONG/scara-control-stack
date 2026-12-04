from __future__ import annotations

import json

import pytest
from scara_studio.domain import validate_execution_mode
from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.psoc_direct import (
    DO_GROUP_MASKED_WRITE_CAPABILITY,
    DO_GROUP_MASKED_WRITE_HR,
    DO_RELAY_SYNC_READY,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocService,
    DirectPsocSnapshot,
)
from scara_studio.settings import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    DEFAULT_OPCUA_ENDPOINT,
    DEFAULT_UNIT_ID,
    SETTINGS_SCHEMA_VERSION,
    AppPreferences,
    load_preferences,
    save_preferences,
)

_LEGACY_SAVED_DAMAGED = (1, 2, 3, 4, 5, 6, 7, 8, 11, 14)


class _Client:
    connected = True
    connection_generation = 1
    pending = False

    def __init__(self):
        self.coil_writes = []
        self.register_writes = []

    def write_single_coil(self, channel, value):
        self.coil_writes.append((channel, value))

    def write_multiple_registers(self, address, values):
        self.register_writes.append((address, tuple(values)))


def _document(channel: int):
    return {
        "schema_version": 1,
        "document_id": "do_status_test",
        "name": "DO status test",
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
        "execution_mode": "direct_psoc",
        "blocks": [{
            "id": "set_do",
            "type": "set_do",
            "channel": channel,
            "value": True,
            "timeout_ms": 1000,
        }],
    }


def _runner():
    queued = []
    session = object()
    runner = DirectPsocSequenceRunner(
        queue_action=lambda kind, *args, token="": queued.append((kind, args, token)) or True,
        snapshot_supplier=lambda: None,
        precondition=lambda **_kwargs: None,
        stop_allowed=lambda: True,
        disarm_allowed=lambda: True,
        session_supplier=lambda: session,
        motion_identity_supplier=lambda: None,
        armed_supplier=lambda: True,
        status_changed=lambda _status: None,
    )
    return runner, queued


def _snapshot(now: float, status: int) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[81] = status
    return DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), now)


def test_damaged_channel_defaults_are_empty_and_preferences_persist(tmp_path):
    assert DEFAULT_DAMAGED_DO_CHANNELS == frozenset()
    assert isinstance(DEFAULT_DAMAGED_DO_CHANNELS, frozenset)
    assert AppPreferences().damaged_do_channels == ()

    path = tmp_path / "preferences.json"
    preferences = AppPreferences(damaged_do_channels=(2, 16))
    save_preferences(preferences, path)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == SETTINGS_SCHEMA_VERSION
    assert payload["preferences"]["damaged_do_channels"] == [2, 16]
    assert load_preferences(path).preferences.damaged_do_channels == (2, 16)


def test_legacy_preferences_migrate_defaults_and_preserve_user_annotations(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({
        "schema_version": 2,
        "preferences": {
            "language": "th",
            "monitor_host": "old-controller.local",
            "extension_port": 1503,
            "unit_id": 7,
            "codesys_transport": "modbus_tcp",
            "damaged_do_channels": list(_LEGACY_SAVED_DAMAGED),
        },
    }), encoding="utf-8")

    loaded = load_preferences(path)
    assert loaded.preferences.language == "th"
    assert loaded.preferences.unit_id == DEFAULT_UNIT_ID
    assert loaded.preferences.codesys_transport == "opcua"
    assert loaded.preferences.opcua_endpoint == DEFAULT_OPCUA_ENDPOINT
    # This exact old inferred status is migrated to today's healthy default.
    assert loaded.preferences.damaged_do_channels == ()

    custom_legacy_path = tmp_path / "legacy_custom.json"
    custom_legacy_path.write_text(json.dumps({
        "schema_version": 2,
        "preferences": {
            "language": "th",
            "damaged_do_channels": [5, 16],
        },
    }), encoding="utf-8")
    custom_loaded = load_preferences(custom_legacy_path)
    # User annotations for uninstalled outputs remain persisted data.
    assert custom_loaded.preferences.damaged_do_channels == (5, 16)
    save_preferences(custom_loaded.preferences, custom_legacy_path)
    assert load_preferences(custom_legacy_path).preferences.damaged_do_channels == (5, 16)

    save_preferences(AppPreferences(
        language="th",
        unit_id=7,
        codesys_transport="opcua",
        monitor_host="old-controller.local",
        extension_port=1503,
        damaged_do_channels=(),
    ), path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == SETTINGS_SCHEMA_VERSION == 5
    assert set(saved["preferences"]) == {"language", "damaged_do_channels", "opcua_endpoint"}
    assert saved["preferences"]["damaged_do_channels"] == []
    assert load_preferences(path).preferences.damaged_do_channels == ()
    assert load_preferences(path).preferences.unit_id == DEFAULT_UNIT_ID

    with pytest.raises(ValueError, match="invalid values"):
        save_preferences(AppPreferences(codesys_transport="modbus_tcp"), path)


@pytest.mark.parametrize("channels", [
    (0,), (17,), (True,), (1, 1), "1", None,
])
def test_malformed_persisted_damaged_channels_fall_back_and_invalid_saves_fail(tmp_path, channels):
    path = tmp_path / "malformed.json"
    path.write_text(json.dumps({
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "preferences": {"damaged_do_channels": channels},
    }), encoding="utf-8")

    assert load_preferences(path).preferences.damaged_do_channels == tuple(
        sorted(DEFAULT_DAMAGED_DO_CHANNELS)
    )
    with pytest.raises(ValueError):
        save_preferences(AppPreferences(damaged_do_channels=channels), tmp_path / "save.json")


def test_domain_validator_uses_configured_one_based_channels():
    damaged = _document(1)
    damaged["blocks"][0]["id"] = "do1"

    assert validate_execution_mode(damaged) == []
    assert validate_execution_mode(damaged, damaged_do_channels=()) == []
    assert any(
        "DO1" in error
        for error in validate_execution_mode(damaged, damaged_do_channels=(1,))
    )


def test_service_setter_is_per_instance_and_rejects_invalid_or_live_changes():
    first = DirectPsocService(_Client())
    second = DirectPsocService(_Client())
    first.set_damaged_do_channels((16,))

    assert first.damaged_do_channels == frozenset((16,))
    assert second.damaged_do_channels == DEFAULT_DAMAGED_DO_CHANNELS
    with pytest.raises(ValueError):
        first.set_damaged_do_channels((0,))
    first._armed = True
    with pytest.raises(DirectPsocSafetyError):
        first.set_damaged_do_channels((10,))


def test_service_single_and_group_writes_use_configured_damaged_channels():
    now = 20.0
    client = _Client()
    service = DirectPsocService(client, clock=lambda: now)
    service.set_damaged_do_channels((1, 16))
    snapshot = _snapshot(
        now, DO_GROUP_MASKED_WRITE_CAPABILITY | DO_RELAY_SYNC_READY
    )
    service.snapshot = snapshot
    service._armed = True
    service._armed_since_s = now
    service._last_heartbeat_s = now

    with pytest.raises(DirectPsocSafetyError, match="DO1"):
        service.write_do(0, True)
    assert client.coil_writes == []

    with pytest.raises(DirectPsocSafetyError, match="DO1"):
        service.write_do_group((0, 3), True)
    assert client.register_writes == []

    unarmed_client = _Client()
    unarmed = DirectPsocService(unarmed_client, clock=lambda: now)
    unarmed.snapshot = snapshot
    with pytest.raises(DirectPsocSafetyError, match="Arm"):
        unarmed.write_do(3, True)
    assert unarmed_client.coil_writes == []
    assert unarmed_client.register_writes == []

    service.snapshot = _snapshot(now, DO_GROUP_MASKED_WRITE_CAPABILITY)
    with pytest.raises(DirectPsocSafetyError, match="relay"):
        service.write_do(3, True)
    assert client.coil_writes == []

    service.snapshot = _snapshot(now, DO_RELAY_SYNC_READY)
    with pytest.raises(DirectPsocSafetyError, match="masked DO group capability"):
        service.write_do_group((1, 2, 3), True)
    assert client.register_writes == []

    service.snapshot = snapshot  # Fresh local IR81.7 sync and masked-write capability.
    service.write_do(3, True)
    service.write_do_group((1, 2, 3), True)
    assert client.coil_writes == [(3, True)]
    assert client.register_writes == [(DO_GROUP_MASKED_WRITE_HR, (0x000E, 0x000E))]
    with pytest.raises(ValueError, match="0..3"):
        service.write_do_group((3, 4), True)
    assert client.register_writes == [(DO_GROUP_MASKED_WRITE_HR, (0x000E, 0x000E))]


def test_async_dispatch_uses_configured_status_before_starting_transport():
    client = _Client()
    service = DirectPsocAsyncService(client)
    service.set_damaged_do_channels((1, 16))

    with pytest.raises(DirectPsocSafetyError, match="DO1"):
        next(service._write_do_async(0, True))
    with pytest.raises(DirectPsocSafetyError, match="DO1"):
        next(service._write_do_group_async((0, 3), True))
    assert client.coil_writes == []
    assert client.register_writes == []


def test_async_setter_rejects_queued_or_transport_pending_changes():
    client = _Client()
    service = DirectPsocAsyncService(client)
    service._actions.append(("write_do", (3, True), "pending"))
    with pytest.raises(DirectPsocSafetyError):
        service.set_damaged_do_channels((10,))
    service._actions.clear()
    client.pending = True
    with pytest.raises(DirectPsocSafetyError):
        service.set_damaged_do_channels((10,))


def test_service_setter_rejects_busy_changes():
    service = DirectPsocService(_Client())
    service._busy = True
    with pytest.raises(DirectPsocSafetyError):
        service.set_damaged_do_channels((10,))


def test_runner_configuration_restores_outputs_and_is_locked_during_a_run():
    runner, queued = _runner()
    runner.set_damaged_do_channels((1,))
    assert not runner.start(_document(1), confirmed_exclusive_control=True)

    runner.set_damaged_do_channels(())
    assert runner.start(_document(1), confirmed_exclusive_control=True)
    assert queued[0][:2] == ("write_do", (0, True))
    with pytest.raises(ValueError):
        runner.set_damaged_do_channels((9,))

    other, other_queue = _runner()
    other.set_damaged_do_channels((1,))
    assert not other.start(_document(1), confirmed_exclusive_control=True)
    assert other_queue == []
