from __future__ import annotations

import json
import zlib
from pathlib import Path

import pytest

from scara_studio.parameters import SettingsCandidate, SettingsReadIdentity, SettingsSnapshot
from scara_studio.protocol import crc32_words, split_u32

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = ROOT / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"


@pytest.fixture(scope="module")
def fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _words_forced_to_crc_zero(words: tuple[int, ...]) -> tuple[int, ...]:
    """Solve the CRC linear system using the final unrestricted Home DINT."""
    base = list(words)
    base[48:50] = (0, 0)
    base_crc = crc32_words(base)
    basis: dict[int, tuple[int, int]] = {}
    for variable_bit in range(32):
        trial = list(base)
        dint = 1 << variable_bit
        trial[48:50] = split_u32(dint)
        effect = crc32_words(trial) ^ base_crc
        combo = 1 << variable_bit
        while effect:
            pivot = effect.bit_length() - 1
            if pivot in basis:
                effect ^= basis[pivot][0]
                combo ^= basis[pivot][1]
            else:
                basis[pivot] = (effect, combo)
                break
    target = base_crc
    solution = 0
    while target:
        pivot = target.bit_length() - 1
        if pivot not in basis:
            raise AssertionError("CRC patch basis is not full rank")
        target ^= basis[pivot][0]
        solution ^= basis[pivot][1]
    base[48:50] = split_u32(solution)
    result = tuple(base)
    assert crc32_words(result) == 0
    return result


def _read_identity(fixture):
    return SettingsReadIdentity(
        session_id=0,
        program_revision=0,
        program_crc32=0,
        calibration_fingerprint=fixture["base_calibration_crc32"],
        tool_fingerprint=0,
    )


def test_retained_settings_fixture_is_the_exact_canonical_codec_vector(fixture):
    base = SettingsCandidate(
        fixture["base_parameters"],
        fixture["base_speed_rpm"],
        fixture["base_acceleration"],
        base_settings_crc32=fixture["base_settings_crc32"],
    )
    candidate = SettingsCandidate(
        fixture["edited_candidate"]["calibration"],
        fixture["edited_candidate"]["speed_rpm"],
        fixture["edited_candidate"]["acceleration"],
        base_settings_crc32=fixture["base_settings_crc32"],
    )
    assert base.to_words() == tuple(fixture["base_payload_words"])
    assert candidate.to_words() == tuple(fixture["candidate_payload_words"])
    assert crc32_words(base.to_words()) == fixture["base_settings_crc32"]
    assert crc32_words(candidate.to_words()) == fixture["candidate_settings_crc32"]
    assert candidate.calibration_words[44:50] == (65535, 11535, 3, 393, 10, 44641)
    assert candidate.calibration["home_offset_counts"] == (-54001, 197001, 700001)


def test_snapshot_codec_checks_generation_boot_crc_and_preserves_base_binding(fixture):
    snapshot = SettingsSnapshot.from_words(
        fixture["snapshot_words"],
        received_monotonic_s=123.5,
    )
    assert (snapshot.generation, snapshot.boot_id) == (42, fixture["boot_id"])
    assert snapshot.settings_crc32 == fixture["base_settings_crc32"]
    assert snapshot.parameters.base_settings_crc32 == snapshot.settings_crc32
    assert snapshot.parameters.to_words() == tuple(fixture["base_payload_words"])
    assert snapshot.received_monotonic_s == 123.5
    assert not snapshot.is_control_runtime_coherent
    assert snapshot.to_snapshot_words() == tuple(fixture["snapshot_words"])

    torn = list(fixture["snapshot_words"])
    torn[65] += 2
    with pytest.raises(ValueError, match="markers mismatch"):
        SettingsSnapshot.from_words(torn)
    for generation, message in ((0, "zero"), (43, "odd")):
        malformed = list(fixture["snapshot_words"])
        malformed[:2] = split_u32(generation)
        malformed[64:66] = split_u32(generation)
        with pytest.raises(ValueError, match=message):
            SettingsSnapshot.from_words(malformed)
    malformed = list(fixture["snapshot_words"])
    malformed[2:4] = (0, 0)
    with pytest.raises(ValueError, match="boot ID"):
        SettingsSnapshot.from_words(malformed)
    malformed = list(fixture["snapshot_words"])
    malformed[6] ^= 1
    with pytest.raises(ValueError, match="CRC mismatch"):
        SettingsSnapshot.from_words(malformed)


def test_snapshot_accepts_independent_control_runtime_generations(fixture):
    snapshot = SettingsSnapshot.from_words(
        fixture["snapshot_words"],
        control_generation=44,
        runtime_generation=46,
        control_boot_id=fixture["boot_id"],
        runtime_boot_id=fixture["boot_id"],
        read_identity=_read_identity(fixture),
    )

    assert snapshot.generation == 42
    assert snapshot.control_generation == 44
    assert snapshot.runtime_generation == 46
    assert snapshot.is_control_runtime_coherent


@pytest.mark.parametrize("generation_field", ("control_generation", "runtime_generation"))
@pytest.mark.parametrize(
    "invalid_generation",
    (0, 1, -2, 0xFFFF_FFFF, 0x1_0000_0000, True, False),
)
def test_snapshot_rejects_invalid_control_runtime_generations(
    fixture, generation_field, invalid_generation
):
    evidence = {
        "control_generation": 44,
        "runtime_generation": 46,
        "control_boot_id": fixture["boot_id"],
        "runtime_boot_id": fixture["boot_id"],
        "read_identity": _read_identity(fixture),
    }
    evidence[generation_field] = invalid_generation

    with pytest.raises(ValueError, match="generation must be a nonzero even U32"):
        SettingsSnapshot.from_words(fixture["snapshot_words"], **evidence)


@pytest.mark.parametrize("boot_field", ("control_boot_id", "runtime_boot_id"))
def test_snapshot_rejects_control_runtime_boot_id_mismatch(fixture, boot_field):
    evidence = {
        "control_generation": 44,
        "runtime_generation": 46,
        "control_boot_id": fixture["boot_id"],
        "runtime_boot_id": fixture["boot_id"],
        "read_identity": _read_identity(fixture),
    }
    evidence[boot_field] = fixture["boot_id"] + 1

    with pytest.raises(ValueError, match="boot IDs mismatch"):
        SettingsSnapshot.from_words(fixture["snapshot_words"], **evidence)


def test_snapshot_rejects_partial_control_runtime_evidence(fixture):
    with pytest.raises(ValueError, match="evidence must be complete"):
        SettingsSnapshot.from_words(
            fixture["snapshot_words"],
            control_generation=44,
            runtime_generation=46,
            control_boot_id=fixture["boot_id"],
            read_identity=_read_identity(fixture),
        )

    with pytest.raises(ValueError, match="evidence must be complete"):
        SettingsSnapshot.from_words(
            fixture["snapshot_words"],
            control_generation=44,
            runtime_generation=46,
            control_boot_id=fixture["boot_id"],
            runtime_boot_id=fixture["boot_id"],
        )


def test_candidate_rejects_domains_reserved_words_and_bad_types(fixture):
    words = list(fixture["candidate_payload_words"])
    words[1] = 1
    with pytest.raises(ValueError, match="reserved fields"):
        SettingsCandidate.from_words(words)
    words = list(fixture["candidate_payload_words"])
    words[51] = 2
    with pytest.raises(ValueError, match="planner contract"):
        SettingsCandidate.from_words(words)
    words = list(fixture["candidate_payload_words"])
    words[56] = 0
    with pytest.raises(ValueError, match="speed_rpm"):
        SettingsCandidate.from_words(words)
    words = list(fixture["candidate_payload_words"])
    words[57] = 256
    with pytest.raises(ValueError, match="acceleration"):
        SettingsCandidate.from_words(words)
    words = list(fixture["candidate_payload_words"])
    words[40:44] = (0, 0, 0, 0)
    with pytest.raises(ValueError, match="z_min_count"):
        SettingsCandidate.from_words(words)
    with pytest.raises(ValueError, match="58 WORDs"):
        SettingsCandidate.from_words(fixture["candidate_payload_words"][:-1])
    with pytest.raises(ValueError, match="U32"):
        SettingsCandidate.from_words(
            fixture["candidate_payload_words"], base_settings_crc32=True
        )


def test_settings_candidate_rejects_zero_j1_comp_reference_count(fixture):
    calibration = dict(fixture["base_parameters"])
    calibration["j1_comp_reference_count"] = 0
    with pytest.raises(ValueError, match="j1_comp_reference_count must be nonzero"):
        SettingsCandidate(calibration, fixture["base_speed_rpm"], fixture["base_acceleration"])

    words = list(fixture["candidate_payload_words"])
    words[28:30] = (0, 0)
    with pytest.raises(ValueError, match="j1_comp_reference_count must be nonzero"):
        SettingsCandidate.from_words(words)


def test_zero_scoped_crc_is_valid_when_payload_is_canonical(fixture):
    words = _words_forced_to_crc_zero(tuple(fixture["candidate_payload_words"]))
    snapshot_words = (
        *split_u32(42),
        *split_u32(fixture["boot_id"]),
        0,
        0,
        *words,
        *split_u32(42),
    )
    snapshot = SettingsSnapshot.from_words(snapshot_words)
    assert snapshot.settings_crc32 == 0
    assert zlib.crc32(b"".join(word.to_bytes(2, "big") for word in words)) & 0xFFFFFFFF == 0


def test_snapshot_candidate_copy_preserves_identity_fields(fixture):
    snapshot = SettingsSnapshot.from_words(fixture["snapshot_words"])
    edited = SettingsCandidate.from_snapshot(snapshot, speed_rpm=120, acceleration=80)
    assert edited.calibration_words[50:52] == snapshot.parameters.calibration_words[50:52] == (1, 1)
    assert edited.base_settings_crc32 == snapshot.settings_crc32

