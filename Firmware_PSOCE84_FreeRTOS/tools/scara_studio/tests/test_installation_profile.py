from __future__ import annotations

import json

import pytest

from scara_studio.fingerprints import calibration_fingerprint, calibration_words
from scara_studio.installation_profile import (
    build_installation_profile,
    load_installation_profile,
    profile_matches_live_fingerprint,
    save_installation_profile,
    validate_installation_profile,
)
from scara_studio.protocol import CalibrationProfileSnapshot


def sample_calibration() -> dict[str, object]:
    return {
        "link1_cm": 12.054,
        "link2_cm": 12.020,
        "motor_counts_per_rev": 16384.0,
        "gear_j1": 30.044,
        "gear_j2": 30.044,
        "zero_j1_count": -54000,
        "zero_j2_count": 197000,
        "j1_count_sign": -1,
        "j2_count_sign": -1,
        "j1_min_deg": -30.0005,
        "j1_max_deg": 180.0,
        "j2_min_deg": -120.0,
        "j2_max_deg": 120.0,
        "j2_comp_enabled": True,
        "j1_comp_reference_count": -123060,
        "j2_compensation_count": -21000,
        "z_pitch_mm": 8.0,
        "z_gear": 2.0,
        "z_zero_count": 700000,
        "z_count_sign": 1,
        "z_min_count": 0,
        "z_max_count": 700000,
        "home_offset_counts": [-54000, 197000, 700000],
        "synchronized_arrival": True,
    }


def sample_snapshot(generation: int = 42) -> CalibrationProfileSnapshot:
    vector = calibration_words(sample_calibration())
    return CalibrationProfileSnapshot(
        generation=generation,
        boot_id=0x12345678,
        calibration_fingerprint=calibration_fingerprint(sample_calibration()),
        calibration_words=vector,
    )


def sample_profile() -> dict[str, object]:
    return build_installation_profile(
        sample_snapshot(),
        machine_id="SCARA-LAB-01",
        captured_at_utc="2026-10-09T08:00:00Z",
    )


def test_profile_preserves_canonical_values_and_marks_tool_map_uncommissioned():
    profile = sample_profile()

    assert profile["observed_boot_id"] == "12345678"
    assert profile["snapshot_generation"] == 42
    assert profile["calibration"]["fingerprint"] == "780FFF66"
    assert profile["calibration"]["parameters"]["link1_cm"] == "12.054"
    assert profile["calibration"]["parameters"]["j1_min_deg"] == "-30.001"
    assert profile["tool_configuration"] == {
        "status": "not_commissioned",
        "fingerprint": "00000000",
    }
    assert profile_matches_live_fingerprint(profile, 0x780FFF66)
    assert not profile_matches_live_fingerprint(profile, 0x7D636C52)


def test_profile_round_trips_atomically_and_load_revalidates(tmp_path):
    destination = tmp_path / "commissioning" / "installation.json"

    saved = save_installation_profile(destination, sample_profile())

    assert load_installation_profile(destination) == saved
    assert json.loads(destination.read_text(encoding="utf-8"))["machine_id"] == "SCARA-LAB-01"
    assert list(destination.parent.glob("*.tmp")) == []


def test_profile_rejects_changed_words_fingerprint_or_parameters():
    profile = sample_profile()
    profile["calibration"]["words"][12] ^= 1
    with pytest.raises(ValueError, match="fingerprint"):
        validate_installation_profile(profile)

    profile = sample_profile()
    profile["calibration"]["parameters"]["zero_j1_count"] += 1
    with pytest.raises(ValueError, match="parameters"):
        validate_installation_profile(profile)

    snapshot = sample_snapshot()
    corrupt = CalibrationProfileSnapshot(
        generation=snapshot.generation,
        boot_id=snapshot.boot_id,
        calibration_fingerprint=snapshot.calibration_fingerprint ^ 1,
        calibration_words=snapshot.calibration_words,
    )
    with pytest.raises(ValueError, match="fingerprint"):
        build_installation_profile(corrupt, machine_id="SCARA-LAB-01")


@pytest.mark.parametrize(
    "mutation",
    [
        lambda profile: profile.update(schema_version=True),
        lambda profile: profile["calibration"].update(encoding_version=True),
        lambda profile: profile.update(observed_boot_id="00000000"),
        lambda profile: profile.update(snapshot_generation=3),
        lambda profile: profile["tool_configuration"].update(status="verified"),
        lambda profile: profile.update(captured_at_utc="2026-10-09T08:00:00"),
    ],
)
def test_profile_rejects_untrusted_or_noncanonical_metadata(mutation):
    profile = sample_profile()
    mutation(profile)
    with pytest.raises(ValueError):
        validate_installation_profile(profile)


def test_load_rejects_duplicate_json_fields(tmp_path):
    source = tmp_path / "duplicate.json"
    source.write_text('{"format":"wrong","format":"scara-installation-profile"}', encoding="utf-8")

    with pytest.raises(ValueError, match="duplicate"):
        load_installation_profile(source)


def test_invalid_profile_does_not_replace_existing_saved_file(tmp_path):
    destination = tmp_path / "installation.json"
    save_installation_profile(destination, sample_profile())
    original = destination.read_bytes()
    invalid = sample_profile()
    invalid["tool_configuration"]["status"] = "verified"

    with pytest.raises(ValueError, match="uncommissioned"):
        save_installation_profile(destination, invalid)

    assert destination.read_bytes() == original
