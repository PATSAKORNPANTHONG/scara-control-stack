"""Versioned, per-user preferences for SCARA Studio.

Presentation, endpoints and user-reported DO availability are stored here.
Session IDs, PLC identity, bindings and command/output state are excluded.
"""

from __future__ import annotations

import ipaddress
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import QStandardPaths

from .hardware_status import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    LEGACY_DEFAULT_DAMAGED_DO_CHANNELS,
    normalize_damaged_do_channels,
)

SETTINGS_SCHEMA_VERSION = 5
_SUPPORTED_SETTINGS_SCHEMA_VERSIONS = frozenset((1, 2, 3, 4, SETTINGS_SCHEMA_VERSION))
DEFAULT_LANGUAGE = "en"
DEFAULT_MONITOR_HOST = "127.0.0.1"
DEFAULT_EXTENSION_PORT = 1503
DEFAULT_CODESYS_TRANSPORT = "opcua"
OPCUA_CODESYS_TRANSPORT = "opcua"
DEFAULT_OPCUA_ENDPOINT = "opc.tcp://127.0.0.1:4840"
# Legacy defaults retained for preference API compatibility, not networking.
DEFAULT_UNIT_ID = 255


@dataclass(frozen=True)
class AppPreferences:
    language: str = DEFAULT_LANGUAGE
    # Compatibility fields for callers of older preference versions only.
    # They are not restored or saved, and never select a CODESYS connection.
    monitor_host: str = DEFAULT_MONITOR_HOST
    extension_port: int = DEFAULT_EXTENSION_PORT
    unit_id: int = DEFAULT_UNIT_ID
    damaged_do_channels: tuple[int, ...] = tuple(sorted(DEFAULT_DAMAGED_DO_CHANNELS))
    codesys_transport: str = DEFAULT_CODESYS_TRANSPORT
    opcua_endpoint: str = DEFAULT_OPCUA_ENDPOINT


@dataclass(frozen=True)
class PreferencesLoad:
    preferences: AppPreferences
    can_persist: bool = True


def default_settings_path() -> Path:
    """Return a stable Qt per-user configuration path, never an install path."""
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    if not location:
        raise OSError("Windows did not provide a per-user application configuration location")
    return Path(location) / "preferences.json"


def _validated_opcua_endpoint(value: Any) -> str | None:
    """Accept only anonymous OPC TCP URLs addressed to the local machine."""
    if not isinstance(value, str):
        return None
    endpoint = value.strip()
    if not endpoint or len(endpoint) > 512 or any(character.isspace() for character in endpoint):
        return None
    try:
        parsed = urlsplit(endpoint)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.lower() != "opc.tcp"
        or not hostname
        or port is None
        or not 1 <= port <= 65535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or "%" in hostname
    ):
        return None
    if hostname.lower() == "localhost":
        return endpoint
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return None
    return endpoint if address.is_loopback else None


def validate_opcua_endpoint(value: Any) -> str:
    """Return a validated loopback OPC UA endpoint or raise ``ValueError``."""
    endpoint = _validated_opcua_endpoint(value)
    if endpoint is None:
        raise ValueError(
            "Use an anonymous opc.tcp:// endpoint on localhost or a loopback IP, "
            "with an explicit port and no credentials."
        )
    return endpoint


def load_preferences(path: str | Path | None = None) -> PreferencesLoad:
    """Load preferences; malformed or unsupported data never enables a session."""
    try:
        settings_path = Path(path) if path is not None else default_settings_path()
    except OSError:
        return PreferencesLoad(AppPreferences(), can_persist=False)
    try:
        payload = json.loads(settings_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return PreferencesLoad(AppPreferences())
    except (OSError, UnicodeError, json.JSONDecodeError):
        return PreferencesLoad(AppPreferences())

    if not isinstance(payload, dict):
        return PreferencesLoad(AppPreferences())
    version = payload.get("schema_version")
    if type(version) is not int or version not in _SUPPORTED_SETTINGS_SCHEMA_VERSIONS:
        # Do not overwrite a settings file from a newer or unknown schema when
        # an older executable is launched.
        return PreferencesLoad(AppPreferences(), can_persist=False)
    raw = payload.get("preferences")
    if not isinstance(raw, dict):
        return PreferencesLoad(AppPreferences())

    defaults = AppPreferences()
    language = raw.get("language")
    opcua_endpoint = _validated_opcua_endpoint(raw.get("opcua_endpoint"))
    try:
        damaged_do_channels = tuple(sorted(normalize_damaged_do_channels(
            raw.get("damaged_do_channels", defaults.damaged_do_channels)
        )))
    except ValueError:
        damaged_do_channels = defaults.damaged_do_channels
    if frozenset(damaged_do_channels) == LEGACY_DEFAULT_DAMAGED_DO_CHANNELS:
        damaged_do_channels = defaults.damaged_do_channels
    return PreferencesLoad(AppPreferences(
        language=language if language in ("en", "th") else defaults.language,
        damaged_do_channels=damaged_do_channels,
        # Old Modbus choices cannot reactivate the removed Studio PLC path.
        codesys_transport=OPCUA_CODESYS_TRANSPORT,
        opcua_endpoint=opcua_endpoint if opcua_endpoint is not None else defaults.opcua_endpoint,
    ))


def save_preferences(preferences: AppPreferences, path: str | Path | None = None) -> Path:
    """Atomically save validated user preferences to a per-user JSON file."""
    opcua_endpoint = _validated_opcua_endpoint(preferences.opcua_endpoint)
    try:
        damaged_do_channels = tuple(sorted(
            normalize_damaged_do_channels(preferences.damaged_do_channels)
        ))
    except ValueError as exc:
        raise ValueError("SCARA Studio preferences contain invalid damaged DO channels") from exc
    if (preferences.language not in ("en", "th")
            or preferences.codesys_transport != OPCUA_CODESYS_TRANSPORT
            or opcua_endpoint is None):
        raise ValueError("SCARA Studio preferences contain invalid values")

    settings_path = Path(path) if path is not None else default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "preferences": {
            "language": preferences.language,
            "damaged_do_channels": list(damaged_do_channels),
            "opcua_endpoint": opcua_endpoint,
        },
    }
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=settings_path.parent,
            prefix=f".{settings_path.name}.", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = temporary.name
            json.dump(payload, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, settings_path)
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    return settings_path
