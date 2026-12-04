from __future__ import annotations

import math
import struct
import zlib

import pytest
from scara_studio.fingerprints import (
    calibration_config_from_words,
    calibration_fingerprint,
    calibration_words,
    fingerprint_hex,
    round_half_away_from_zero,
    tool_fingerprint,
    tool_words,
)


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


def reference_crc(words: tuple[int, ...]) -> int:
    return zlib.crc32(struct.pack(f">{len(words)}H", *words)) & 0xFFFFFFFF


def test_calibration_vector_has_fixed_width_order_and_signed_encoding():
    words = calibration_words(sample_calibration())

    assert len(words) == 56
    assert words[:14] == (
        1, 0, 1, 55004, 1, 54664, 250, 0, 458, 28512,
        458, 28512, 0xFFFF, 11536,
    )
    assert words[14:18] == (3, 392, 0xFFFF, 0xFFFF)
    assert words[18:28] == (0xFFFF, 35535, 2, 48928, 0xFFFE, 11072, 1, 54464, 1, 0)
    assert words[28:34] == (0xFFFE, 8012, 0xFFFF, 44536, 0, 8000)
    assert words[34:40] == (30, 33920, 10, 44640, 1, 0)
    assert words[40:52] == (
        0, 0, 10, 44640, 0xFFFF, 11536, 3, 392, 10, 44640, 1, 1,
    )
    assert words[52:] == (0, 0, 0, 0)


def test_calibration_fingerprint_matches_big_endian_crc_fixture():
    words = calibration_words(sample_calibration())
    expected = reference_crc(words)

    assert expected == 0x780FFF66
    assert calibration_fingerprint(sample_calibration()) == expected
    assert fingerprint_hex(expected) == f"{expected:08X}"


def test_canonical_default_controller_parameters_have_fixed_oracle_fingerprint():
    config = sample_calibration()
    config["j1_min_deg"] = -30.0
    assert calibration_fingerprint(config) == 0x7D636C52


def test_calibration_decoder_round_trips_signed_and_quantized_live_values():
    words = calibration_words(sample_calibration())

    decoded = calibration_config_from_words(words)

    assert decoded["zero_j1_count"] == -54000
    assert decoded["j1_min_deg"] == "-30.001"
    assert decoded["home_offset_counts"] == [-54000, 197000, 700000]
    assert calibration_words(decoded) == words


@pytest.mark.parametrize("value", [-(1 << 31), -1, 1, (1 << 31) - 1])
def test_j1_comp_reference_accepts_every_nonzero_signed_dint(value):
    config = sample_calibration()
    config["j1_comp_reference_count"] = value

    words = calibration_words(config)
    assert calibration_config_from_words(words)["j1_comp_reference_count"] == value


def test_j1_comp_reference_rejects_zero_in_encoder_and_decoder():
    config = sample_calibration()
    config["j1_comp_reference_count"] = 0
    with pytest.raises(ValueError, match="j1_comp_reference_count must be nonzero"):
        calibration_words(config)

    malformed = list(calibration_words(sample_calibration()))
    malformed[28:30] = (0, 0)
    with pytest.raises(ValueError, match="j1_comp_reference_count must be nonzero"):
        calibration_config_from_words(malformed)


@pytest.mark.parametrize(
    ("index", "value", "message"),
    [
        (1, 1, "reserved"),
        (16, 0, "j1_count_sign"),
        (26, 2, "BOOL"),
        (51, 2, "planner contract"),
    ],
)
def test_calibration_decoder_rejects_noncanonical_or_unsupported_words(index, value, message):
    words = list(calibration_words(sample_calibration()))
    words[index] = value

    with pytest.raises(ValueError, match=message):
        calibration_config_from_words(words)


@pytest.mark.parametrize(
    ("value", "scale", "expected"),
    [(1.2345, 1000, 1235), (-1.2345, 1000, -1235), (1.2344, 1000, 1234), (-1.2344, 1000, -1234)],
)
def test_half_away_rounding_is_symmetric(value, scale, expected):
    assert round_half_away_from_zero(value, scale=scale) == expected


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, "NaN"])
def test_calibration_rejects_non_finite_dimensions(value):
    config = sample_calibration()
    config["link1_cm"] = value
    with pytest.raises(ValueError, match="finite"):
        calibration_words(config)


def test_calibration_rejects_out_of_range_and_bool_counts():
    config = sample_calibration()
    config["zero_j1_count"] = 1 << 31
    with pytest.raises(ValueError, match="integer"):
        calibration_words(config)
    config = sample_calibration()
    config["zero_j1_count"] = True
    with pytest.raises(ValueError, match="integer"):
        calibration_words(config)


def test_tool_vector_hashes_all_channels_and_encodes_polarity_sensor_and_fault_policy():
    rows: list[dict[str, object] | None] = [None] * 16
    rows[0] = {
        "role": "vacuum",
        "on_level": True,
        "vacuum_ok_di": 3,
        "vacuum_ok_level": False,
        "fault_output_policy": "set_off",
    }

    words = tool_words(rows)
    assert len(words) == 66
    assert words[:10] == (1, 0, 1, 5, 3, 0, 0, 0, 0, 0)
    assert tool_fingerprint(rows) == reference_crc(words)
    changed = [*rows]
    changed[15] = {
        "role": "vacuum",
        "on_level": False,
        "vacuum_ok_di": None,
        "vacuum_ok_level": False,
        "fault_output_policy": "hold_last",
    }
    assert tool_fingerprint(changed) != tool_fingerprint(rows)


def test_all_unmapped_tool_vector_has_a_fixed_full_map_fingerprint():
    assert tool_fingerprint([None] * 16) == 0xA76D2491


def test_tool_vector_rejects_partial_unmapped_rows_and_invalid_di():
    rows: list[dict[str, object] | None] = [None] * 16
    rows[2] = {"role": "unmapped", "on_level": True}
    with pytest.raises(ValueError, match="unmapped"):
        tool_words(rows)
    rows[2] = {
        "role": "vacuum", "on_level": True, "vacuum_ok_di": 17,
        "vacuum_ok_level": True, "fault_output_policy": "set_off",
    }
    with pytest.raises(ValueError, match="vacuum_ok_di"):
        tool_words(rows)
