"""Read-only export of the active PLC calibration for preview and review.

Profiles are captured from the coherent CODESYS FC04 profile window. They do
not bind a recipe by themselves: the physical tool map is deliberately marked
uncommissioned until the installed DO/DI assignment is verified separately.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from .fingerprints import calibration_config_from_words
from .protocol import CalibrationProfileSnapshot, crc32_words

PROFILE_FORMAT = "scara-installation-profile"
PROFILE_SCHEMA_VERSION = 1
PROFILE_SOURCE = "CODESYS Modbus TCP FC04 read-only snapshot"
PROFILE_TOOL_STATUS = "not_commissioned"
_FINGERPRINT_RE = re.compile(r"^[0-9A-F]{8}$")


def build_installation_profile(
    snapshot: CalibrationProfileSnapshot,
    *,
    machine_id: str,
    captured_at_utc: str | None = None,
) -> dict[str, Any]:
    """Build a JSON-compatible profile from a CRC-checked live snapshot."""
    if not isinstance(snapshot, CalibrationProfileSnapshot):
        raise ValueError("profile source must be a coherent PLC calibration snapshot")
    if not isinstance(machine_id, str):
        raise ValueError("machine_id must be a non-empty operator-provided label")
    machine_id = machine_id.strip()
    if not machine_id or len(machine_id) > 128 or not all(ch.isprintable() for ch in machine_id):
        raise ValueError("machine_id must contain 1..128 printable characters")
    vector = tuple(snapshot.calibration_words)
    config = calibration_config_from_words(vector)
    fingerprint = crc32_words(vector)
    if fingerprint != snapshot.calibration_fingerprint:
        raise ValueError("snapshot calibration fingerprint does not match its vector")
    timestamp = captured_at_utc or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    _validate_utc_timestamp(timestamp)
    profile = {
        "format": PROFILE_FORMAT,
        "schema_version": PROFILE_SCHEMA_VERSION,
        "machine_id": machine_id,
        "source": PROFILE_SOURCE,
        "captured_at_utc": timestamp,
        "observed_boot_id": f"{snapshot.boot_id:08X}",
        "snapshot_generation": snapshot.generation,
        "calibration": {
            "encoding_version": vector[0],
            "fingerprint": f"{fingerprint:08X}",
            "words": list(vector),
            "parameters": config,
        },
        "tool_configuration": {
            "status": PROFILE_TOOL_STATUS,
            "fingerprint": "00000000",
        },
    }
    return validate_installation_profile(profile)


def _validate_utc_timestamp(value: Any) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError("captured_at_utc must be an ISO-8601 UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError as exc:
        raise ValueError("captured_at_utc must be an ISO-8601 UTC timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("captured_at_utc must include a UTC timezone")


def validate_installation_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Validate schema, retained values, CRC, and explicit tool-map limitation."""
    if not isinstance(profile, Mapping):
        raise ValueError("installation profile must be an object")
    required = {
        "format", "schema_version", "machine_id", "source", "captured_at_utc",
        "observed_boot_id", "snapshot_generation", "calibration", "tool_configuration",
    }
    if set(profile) != required:
        raise ValueError("installation profile has missing or unknown top-level fields")
    if (profile["format"] != PROFILE_FORMAT
            or type(profile["schema_version"]) is not int
            or profile["schema_version"] != PROFILE_SCHEMA_VERSION):
        raise ValueError("unsupported installation profile format/version")
    machine_id = profile["machine_id"]
    if (not isinstance(machine_id, str) or not machine_id.strip() or len(machine_id) > 128
            or not all(ch.isprintable() for ch in machine_id)):
        raise ValueError("machine_id must contain 1..128 printable characters")
    if profile["source"] != PROFILE_SOURCE:
        raise ValueError("installation profile source is not a read-only CODESYS snapshot")
    _validate_utc_timestamp(profile["captured_at_utc"])
    boot_id = profile["observed_boot_id"]
    if not isinstance(boot_id, str) or not _FINGERPRINT_RE.fullmatch(boot_id) or int(boot_id, 16) == 0:
        raise ValueError("observed_boot_id must be a nonzero eight-digit hexadecimal U32")
    generation = profile["snapshot_generation"]
    if type(generation) is not int or not 2 <= generation <= 0xFFFF_FFFE or generation & 1:
        raise ValueError("snapshot_generation must be a nonzero even U32")

    calibration = profile["calibration"]
    if not isinstance(calibration, Mapping) or set(calibration) != {
        "encoding_version", "fingerprint", "words", "parameters",
    }:
        raise ValueError("calibration profile fields are incomplete or unknown")
    if type(calibration["encoding_version"]) is not int or calibration["encoding_version"] != 1:
        raise ValueError("unsupported calibration encoding version")
    fingerprint_text = calibration["fingerprint"]
    if not isinstance(fingerprint_text, str) or not _FINGERPRINT_RE.fullmatch(fingerprint_text):
        raise ValueError("calibration fingerprint must be eight uppercase hex digits")
    raw_words = calibration["words"]
    if not isinstance(raw_words, list):
        raise ValueError("calibration words must be a JSON array")
    words = tuple(raw_words)
    config = calibration_config_from_words(words)
    actual_fingerprint = crc32_words(words)
    if actual_fingerprint != int(fingerprint_text, 16):
        raise ValueError("calibration fingerprint does not match its canonical WORD vector")
    if calibration["parameters"] != config:
        raise ValueError("normalized calibration parameters do not match the canonical WORD vector")

    tool = profile["tool_configuration"]
    if tool != {"status": PROFILE_TOOL_STATUS, "fingerprint": "00000000"}:
        raise ValueError("tool configuration must remain explicitly uncommissioned")
    # Return a detached JSON-safe copy, preventing caller mutation of nested maps.
    return json.loads(json.dumps(profile, allow_nan=False))


def save_installation_profile(path: str | Path, profile: Mapping[str, Any]) -> dict[str, Any]:
    """Validate then atomically save one installation profile JSON file."""
    target = Path(path)
    validated = validate_installation_profile(profile)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(validated, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False
        ) as stream:
            temp_name = stream.name
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    except OSError:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)
        raise
    return validated


def load_installation_profile(path: str | Path) -> dict[str, Any]:
    """Read and validate a saved profile; never treats it as live PLC state."""
    source = Path(path)

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate installation-profile field: {key}")
            result[key] = value
        return result

    profile = json.loads(source.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    return validate_installation_profile(profile)


def profile_matches_live_fingerprint(profile: Mapping[str, Any], fingerprint: int) -> bool:
    """Return whether the read-only profile matches a current PLC calibration CRC."""
    validated = validate_installation_profile(profile)
    if type(fingerprint) is not int or not 0 <= fingerprint <= 0xFFFF_FFFF:
        return False
    return int(validated["calibration"]["fingerprint"], 16) == fingerprint
