from __future__ import annotations

import json

import pytest
import scara_studio.app as app_module
import scara_studio.settings as settings_module
from scara_studio.settings import (
    DEFAULT_CODESYS_TRANSPORT,
    DEFAULT_LANGUAGE,
    DEFAULT_OPCUA_ENDPOINT,
    DEFAULT_UNIT_ID,
    OPCUA_CODESYS_TRANSPORT,
    SETTINGS_SCHEMA_VERSION,
    AppPreferences,
    default_settings_path,
    load_preferences,
    save_preferences,
    validate_opcua_endpoint,
)
from scara_studio.simulation import ProgramState


def test_default_settings_location_uses_per_user_config_not_working_directory(
    tmp_path, monkeypatch,
):
    install_dir = tmp_path / "Program Files" / "SCARA Studio"
    install_dir.mkdir(parents=True)
    config_dir = tmp_path / "User AppData" / "SCARA Studio"
    monkeypatch.chdir(install_dir)
    monkeypatch.setattr(
        settings_module.QStandardPaths,
        "writableLocation",
        lambda _location: str(config_dir),
    )

    # Test the real path resolver, not the suite's isolated app-default stub.
    assert default_settings_path() == config_dir / "preferences.json"
    assert default_settings_path() != install_dir / "preferences.json"
    assert list(install_dir.iterdir()) == []


def test_preferences_round_trip_and_restart_from_arbitrary_install_directory(
    qtbot, tmp_path, monkeypatch,
):
    install_dir = tmp_path / "Program Files" / "SCARA Studio"
    install_dir.mkdir(parents=True)
    settings_path = tmp_path / "User AppData" / "SCARA Studio" / "preferences.json"
    monkeypatch.chdir(install_dir)

    first = app_module.MainWindow(settings_path=settings_path)
    qtbot.addWidget(first)
    assert first.monitor_worker is None
    assert not first._monitor_requested
    assert not first._legacy_telemetry_requested
    assert not first.disconnect_monitor_button.isEnabled()
    assert first.snapshot.state == ProgramState.EMPTY
    assert first.document["execution_mode"] == "direct_psoc"
    assert first.document["simulation_only"] is True

    first.language_combo.setCurrentIndex(first.language_combo.findData("th"))
    first.opcua_endpoint_edit.setText("opc.tcp://[::1]:4840")
    first.close()

    assert settings_path.is_file()
    saved_preferences = json.loads(settings_path.read_text(encoding="utf-8"))
    assert set(saved_preferences) == {"schema_version", "preferences"}
    assert set(saved_preferences["preferences"]) == {
        "language", "damaged_do_channels", "opcua_endpoint",
    }
    assert list(install_dir.iterdir()) == []

    second = app_module.MainWindow(settings_path=settings_path)
    qtbot.addWidget(second)
    assert second.language == "th"
    assert second.language_combo.currentData() == "th"
    assert not hasattr(second, "monitor_host_edit")
    assert not hasattr(second, "monitor_port_spin")
    assert not hasattr(second, "monitor_unit_spin")
    assert not hasattr(second, "codesys_transport_combo")
    assert second.opcua_endpoint_edit.text() == "opc.tcp://[::1]:4840"
    assert second.monitor_worker is None
    assert not second._monitor_requested
    assert not second._legacy_telemetry_requested
    assert second.disconnect_monitor_button.isEnabled() is False
    assert second.snapshot.state == ProgramState.EMPTY
    assert second.document["execution_mode"] == "direct_psoc"
    assert second.document["simulation_only"] is True
    assert list(install_dir.iterdir()) == []
    second.close()


def test_invalid_preference_fields_fall_back_independently(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps({
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "preferences": {
            "language": "fr",
            "monitor_host": "http://controller/path",
            "extension_port": True,
            "unit_id": 248,
        },
    }), encoding="utf-8")

    loaded = load_preferences(settings_path)

    assert loaded.preferences == AppPreferences()
    assert loaded.can_persist


def test_only_opcua_preferences_are_persisted(tmp_path):
    settings_path = tmp_path / "default-settings.json"
    save_preferences(AppPreferences(), settings_path)
    saved = json.loads(settings_path.read_text(encoding="utf-8"))["preferences"]
    assert set(saved) == {"language", "damaged_do_channels", "opcua_endpoint"}
    assert load_preferences(settings_path).preferences.codesys_transport == "opcua"


def test_schema_v1_default_unit_id_migrates_and_persists_as_current_schema(tmp_path):
    settings_path = tmp_path / "schema-v1-default.json"
    settings_path.write_text(json.dumps({
        "schema_version": 1,
        "preferences": {"unit_id": 1},
    }), encoding="utf-8")

    migrated = load_preferences(settings_path)
    assert migrated.can_persist
    assert migrated.preferences.unit_id == 255

    save_preferences(migrated.preferences, settings_path)
    persisted = json.loads(settings_path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == SETTINGS_SCHEMA_VERSION == 5
    assert "unit_id" not in persisted["preferences"]
    assert load_preferences(settings_path).preferences.unit_id == 255


@pytest.mark.parametrize("unit_id", [2, 247])
def test_schema_v1_custom_unit_ids_are_retired(tmp_path, unit_id):
    settings_path = tmp_path / f"schema-v1-custom-{unit_id}.json"
    settings_path.write_text(json.dumps({
        "schema_version": 1,
        "preferences": {"unit_id": unit_id},
    }), encoding="utf-8")

    assert load_preferences(settings_path).preferences.unit_id == DEFAULT_UNIT_ID
    assert load_preferences(settings_path).preferences.codesys_transport == "opcua"


@pytest.mark.parametrize("unit_id", [1, 247, 255])
def test_deprecated_extension_unit_ids_are_not_saved(tmp_path, unit_id):
    settings_path = tmp_path / f"settings-{unit_id}.json"

    save_preferences(AppPreferences(unit_id=unit_id), settings_path)
    loaded = load_preferences(settings_path)

    assert loaded.preferences.unit_id == DEFAULT_UNIT_ID
    assert "unit_id" not in json.loads(settings_path.read_text(encoding="utf-8"))["preferences"]


@pytest.mark.parametrize("unit_id", [0, 248, 254])
def test_unsupported_deprecated_unit_ids_cannot_affect_opcua(tmp_path, unit_id):
    settings_path = tmp_path / f"invalid-{unit_id}.json"
    settings_path.write_text(json.dumps({
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "preferences": {"unit_id": unit_id},
    }), encoding="utf-8")

    loaded = load_preferences(settings_path)
    assert loaded.preferences.unit_id == DEFAULT_UNIT_ID

    save_path = tmp_path / f"save-{unit_id}.json"
    save_preferences(AppPreferences(unit_id=unit_id), save_path)
    assert "unit_id" not in json.loads(save_path.read_text(encoding="utf-8"))["preferences"]


def test_corrupt_file_defaults_safely_and_future_schema_is_not_overwritten(tmp_path):
    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")
    corrupt = load_preferences(corrupt_path)
    assert corrupt.preferences == AppPreferences()
    assert corrupt.can_persist

    future_path = tmp_path / "future.json"
    future_bytes = b'{"schema_version":99,"preferences":{"future":"preserve"}}\n'
    future_path.write_bytes(future_bytes)
    future = load_preferences(future_path)
    assert future.preferences == AppPreferences()
    assert not future.can_persist


def test_default_preferences_stay_disconnected_direct_and_do_not_replace_future_file(
    qtbot, tmp_path,
):
    future_path = tmp_path / "future.json"
    future_bytes = b'{"schema_version":99,"preferences":{"future":"preserve"}}\n'
    future_path.write_bytes(future_bytes)

    window = app_module.MainWindow(settings_path=future_path)
    qtbot.addWidget(window)
    assert window.language == DEFAULT_LANGUAGE
    assert not hasattr(window, "monitor_host_edit")
    assert window.opcua_endpoint_edit.text() == DEFAULT_OPCUA_ENDPOINT
    assert window.monitor_worker is None
    assert not window._monitor_requested
    assert not window._legacy_telemetry_requested
    assert window.connect_monitor_button.isEnabled()
    assert not window.disconnect_monitor_button.isEnabled()
    assert window.snapshot.state == ProgramState.EMPTY
    assert window.document["execution_mode"] == "direct_psoc"
    assert window.document["simulation_only"] is True
    assert window.simulation_workspace is not None
    assert "Simulation" not in [
        window.workspace_tabs.tabText(index)
        for index in range(window.workspace_tabs.count())
    ]
    assert "simulation" not in window._menus
    window.close()

    assert future_path.read_bytes() == future_bytes


def test_failed_atomic_replace_preserves_last_preferences_and_cleans_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "preferences.json"
    save_preferences(AppPreferences(language="th"), path)
    original = path.read_bytes()

    def denied_replace(_source, _destination):
        raise PermissionError("simulated protected destination")

    monkeypatch.setattr(settings_module.os, "replace", denied_replace)
    with pytest.raises(PermissionError):
        save_preferences(AppPreferences(language="en"), path)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("endpoint", [
    "opc.tcp://127.0.0.1:4840",
    "opc.tcp://localhost:4840",
    "opc.tcp://[::1]:4840",
])
def test_opcua_endpoint_allows_only_explicit_loopback_url(endpoint):
    assert validate_opcua_endpoint(endpoint) == endpoint


@pytest.mark.parametrize("endpoint", [
    "opc.tcp://controller.example:4840",
    "opc.tcp://192.168.1.20:4840",
    "opc.tcp://user:secret@127.0.0.1:4840",
    "opc.tcp://127.0.0.1",
    "http://127.0.0.1:4840",
    "opc.tcp://127.0.0.1:4840/server/path",
])
def test_opcua_endpoint_rejects_remote_credentials_and_unsupported_urls(endpoint):
    with pytest.raises(ValueError):
        validate_opcua_endpoint(endpoint)


def test_older_preferences_migrate_to_opcua_and_invalid_ua_fields_fall_back(tmp_path):
    old_path = tmp_path / "schema-v3.json"
    old_path.write_text(json.dumps({
        "schema_version": 3,
        "preferences": {"monitor_host": "old-controller.local"},
    }), encoding="utf-8")
    loaded_old = load_preferences(old_path)
    assert loaded_old.preferences.codesys_transport == DEFAULT_CODESYS_TRANSPORT
    assert loaded_old.preferences.opcua_endpoint == DEFAULT_OPCUA_ENDPOINT

    invalid_path = tmp_path / "invalid-opcua.json"
    invalid_path.write_text(json.dumps({
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "preferences": {
            "codesys_transport": "opcua",
            "opcua_endpoint": "opc.tcp://10.0.0.5:4840",
        },
    }), encoding="utf-8")
    loaded_invalid = load_preferences(invalid_path)
    assert loaded_invalid.preferences.codesys_transport == OPCUA_CODESYS_TRANSPORT
    assert loaded_invalid.preferences.opcua_endpoint == DEFAULT_OPCUA_ENDPOINT


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_saved_modbus_choice_migrates_without_losing_user_preferences(tmp_path, version):
    path = tmp_path / f"old-{version}.json"
    path.write_text(json.dumps({
        "schema_version": version,
        "preferences": {
            "language": "th",
            "damaged_do_channels": [1, 5],
            "monitor_host": "old-plc.example",
            "extension_port": 1503,
            "unit_id": 255,
            "codesys_transport": "modbus_tcp",
            "opcua_endpoint": "opc.tcp://localhost:4841",
        },
    }), encoding="utf-8")
    migrated = load_preferences(path)
    assert migrated.can_persist
    assert migrated.preferences.codesys_transport == "opcua"
    assert migrated.preferences.language == "th"
    assert migrated.preferences.damaged_do_channels == (1, 5)
    assert migrated.preferences.opcua_endpoint == "opc.tcp://localhost:4841"
    save_preferences(migrated.preferences, path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["schema_version"] == 5
    assert set(saved["preferences"]) == {"language", "damaged_do_channels", "opcua_endpoint"}


def test_preferences_reject_invalid_transport_and_opcua_endpoint_on_save(tmp_path):
    with pytest.raises(ValueError):
        save_preferences(AppPreferences(codesys_transport="other"), tmp_path / "transport.json")
    with pytest.raises(ValueError):
        save_preferences(AppPreferences(codesys_transport="modbus_tcp"), tmp_path / "modbus.json")
    with pytest.raises(ValueError):
        save_preferences(
            AppPreferences(opcua_endpoint="opc.tcp://controller.example:4840"),
            tmp_path / "endpoint.json",
        )
