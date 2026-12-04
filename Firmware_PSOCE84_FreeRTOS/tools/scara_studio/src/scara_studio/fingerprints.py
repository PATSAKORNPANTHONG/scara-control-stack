"""Canonical installation fingerprints for the visual-programming protocol.

These helpers are pure codecs.  A computed value proves only the identity of
the supplied parameters; it does not prove that they came from a live PLC.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from .protocol import crc32_words

CALIBRATION_ENCODING_VERSION = 1
TOOL_ENCODING_VERSION = 1
PLANNER_CONTRACT_VERSION = 1
CALIBRATION_WORDS = 56
TOOL_WORDS = 66


def _decimal_value(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError(f"{name} must be a finite number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return result


def round_half_away_from_zero(value: Any, *, scale: int = 1, name: str = "value") -> int:
    """Quantize a number with the protocol's cross-language tie rule."""
    if type(scale) is not int or scale <= 0:
        raise ValueError("scale must be a positive integer")
    scaled = _decimal_value(value, name) * scale
    return int(scaled.to_integral_value(rounding=ROUND_HALF_UP))


def _int(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return value


def _bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _u32_words(value: int, name: str) -> tuple[int, int]:
    value = _int(value, name, 0, 0xFFFFFFFF)
    return (value >> 16, value & 0xFFFF)


def _i32_words(value: Any, name: str) -> tuple[int, int]:
    value = _int(value, name, -(1 << 31), (1 << 31) - 1)
    bits = value & 0xFFFFFFFF
    return (bits >> 16, bits & 0xFFFF)


def _scaled_u32(value: Any, scale: int, name: str) -> tuple[int, int]:
    return _u32_words(round_half_away_from_zero(value, scale=scale, name=name), name)


def calibration_words(config: Mapping[str, Any]) -> tuple[int, ...]:
    """Encode the live-retained calibration fields as the canonical 56 WORDs.

    Mapping keys are snake_case versions of the retained PLC names, e.g.
    ``link1_cm`` and ``home_offset_counts``.  This deliberately does not add
    machine identity or a ``verified_at`` timestamp.
    """
    if not isinstance(config, Mapping):
        raise ValueError("calibration config must be a mapping")
    words: list[int] = [CALIBRATION_ENCODING_VERSION, 0]
    words.extend(_scaled_u32(config["link1_cm"], 10_000, "link1_cm"))
    words.extend(_scaled_u32(config["link2_cm"], 10_000, "link2_cm"))
    words.extend(_scaled_u32(config["motor_counts_per_rev"], 1_000, "motor_counts_per_rev"))
    words.extend(_scaled_u32(config["gear_j1"], 1_000_000, "gear_j1"))
    words.extend(_scaled_u32(config["gear_j2"], 1_000_000, "gear_j2"))
    for key in ("zero_j1_count", "zero_j2_count"):
        words.extend(_i32_words(config[key], key))
    for key in ("j1_count_sign", "j2_count_sign"):
        sign = _int(config[key], key, -128, 127)
        if sign not in (-1, 1):
            raise ValueError(f"{key} must be -1 or 1")
        words.append(sign & 0xFFFF)
    for key in ("j1_min_deg", "j1_max_deg", "j2_min_deg", "j2_max_deg"):
        words.extend(_i32_words(round_half_away_from_zero(config[key], scale=1_000, name=key), key))
    words.append(1 if _bool(config["j2_comp_enabled"], "j2_comp_enabled") else 0)
    words.append(0)
    j1_comp_reference_count = config["j1_comp_reference_count"]
    if j1_comp_reference_count == 0:
        raise ValueError("j1_comp_reference_count must be nonzero")
    words.extend(_i32_words(j1_comp_reference_count, "j1_comp_reference_count"))
    words.extend(_i32_words(config["j2_compensation_count"], "j2_compensation_count"))
    words.extend(_scaled_u32(config["z_pitch_mm"], 1_000, "z_pitch_mm"))
    words.extend(_scaled_u32(config["z_gear"], 1_000_000, "z_gear"))
    words.extend(_i32_words(config["z_zero_count"], "z_zero_count"))
    sign = _int(config["z_count_sign"], "z_count_sign", -128, 127)
    if sign not in (-1, 1):
        raise ValueError("z_count_sign must be -1 or 1")
    words.extend((sign & 0xFFFF, 0))
    for key in ("z_min_count", "z_max_count"):
        words.extend(_i32_words(config[key], key))
    offsets = config["home_offset_counts"]
    if not isinstance(offsets, Sequence) or isinstance(offsets, (str, bytes)) or len(offsets) != 3:
        raise ValueError("home_offset_counts must contain exactly three DINT values")
    for index, value in enumerate(offsets):
        words.extend(_i32_words(value, f"home_offset_counts[{index}]"))
    words.append(1 if _bool(config["synchronized_arrival"], "synchronized_arrival") else 0)
    words.append(PLANNER_CONTRACT_VERSION)
    words.extend((0, 0, 0, 0))
    if len(words) != CALIBRATION_WORDS:
        raise AssertionError(f"calibration vector has {len(words)} WORDs, expected {CALIBRATION_WORDS}")
    return tuple(words)


def calibration_fingerprint(config: Mapping[str, Any]) -> int:
    """Return the IEEE CRC-32 of a canonical calibration WORD vector."""
    return crc32_words(calibration_words(config))


def calibration_config_from_words(words: Sequence[int]) -> dict[str, Any]:
    """Decode and validate a canonical calibration vector into normalized values.

    Decimal-valued fields are returned as decimal strings so a JSON installation
    profile can round-trip the exact quantized values without binary-float drift.
    This is a decoder for PLC-published canonical values, not evidence that an
    arbitrary vector came from a live controller; the coherent snapshot/CRC
    checks are performed by the protocol layer.
    """
    if not isinstance(words, Sequence) or isinstance(words, (str, bytes)):
        raise ValueError("calibration vector must be a WORD sequence")
    values = tuple(words)
    if len(values) != CALIBRATION_WORDS:
        raise ValueError(f"calibration vector must contain {CALIBRATION_WORDS} WORDs")
    # words_to_bytes is the shared strict WORD type/range check.
    from .protocol import words_to_bytes
    words_to_bytes(values)
    if values[0] != CALIBRATION_ENCODING_VERSION:
        raise ValueError("unsupported calibration encoding version")
    if any(values[index] != 0 for index in (1, 27, 39, 52, 53, 54, 55)):
        raise ValueError("calibration vector reserved fields must be zero")
    if values[51] != PLANNER_CONTRACT_VERSION:
        raise ValueError("unsupported motion planner contract version")
    if values[26] not in (0, 1) or values[50] not in (0, 1):
        raise ValueError("calibration BOOL fields must be zero or one")

    def u32(index: int) -> int:
        return (values[index] << 16) | values[index + 1]

    def i32(index: int) -> int:
        result = u32(index)
        return result - 0x1_0000_0000 if result & 0x8000_0000 else result

    def signed_word(index: int, name: str) -> int:
        result = values[index]
        result = result - 0x1_0000 if result & 0x8000 else result
        if result not in (-1, 1):
            raise ValueError(f"{name} must be -1 or 1")
        return result

    def decimal_text(value: int, scale: int) -> str:
        return format(Decimal(value) / Decimal(scale), "f")

    config: dict[str, Any] = {
        "link1_cm": decimal_text(u32(2), 10_000),
        "link2_cm": decimal_text(u32(4), 10_000),
        "motor_counts_per_rev": decimal_text(u32(6), 1_000),
        "gear_j1": decimal_text(u32(8), 1_000_000),
        "gear_j2": decimal_text(u32(10), 1_000_000),
        "zero_j1_count": i32(12),
        "zero_j2_count": i32(14),
        "j1_count_sign": signed_word(16, "j1_count_sign"),
        "j2_count_sign": signed_word(17, "j2_count_sign"),
        "j1_min_deg": decimal_text(i32(18), 1_000),
        "j1_max_deg": decimal_text(i32(20), 1_000),
        "j2_min_deg": decimal_text(i32(22), 1_000),
        "j2_max_deg": decimal_text(i32(24), 1_000),
        "j2_comp_enabled": bool(values[26]),
        "j1_comp_reference_count": i32(28),
        "j2_compensation_count": i32(30),
        "z_pitch_mm": decimal_text(u32(32), 1_000),
        "z_gear": decimal_text(u32(34), 1_000_000),
        "z_zero_count": i32(36),
        "z_count_sign": signed_word(38, "z_count_sign"),
        "z_min_count": i32(40),
        "z_max_count": i32(42),
        "home_offset_counts": [i32(44), i32(46), i32(48)],
        "synchronized_arrival": bool(values[50]),
    }
    if config["j1_comp_reference_count"] == 0:
        raise ValueError("j1_comp_reference_count must be nonzero")
    # Mirror the controller's accepted retained-configuration domain, not only
    # the integer representability of the transport vector.
    if not Decimal("0.001") <= Decimal(config["link1_cm"]) <= Decimal("100"):
        raise ValueError("link1_cm is outside the controller domain")
    if not Decimal("0.001") <= Decimal(config["link2_cm"]) <= Decimal("100"):
        raise ValueError("link2_cm is outside the controller domain")
    if not Decimal("1") <= Decimal(config["motor_counts_per_rev"]) <= Decimal("10000000"):
        raise ValueError("motor_counts_per_rev is outside the controller domain")
    for key in ("gear_j1", "gear_j2", "z_gear"):
        if not Decimal("0.001") <= Decimal(config[key]) <= Decimal("1000"):
            raise ValueError(f"{key} is outside the controller domain")
    for low_key, high_key in (("j1_min_deg", "j1_max_deg"), ("j2_min_deg", "j2_max_deg")):
        low, high = Decimal(config[low_key]), Decimal(config[high_key])
        if not Decimal("-360") <= low <= Decimal("360") or not Decimal("-360") <= high <= Decimal("360"):
            raise ValueError(f"{low_key}/{high_key} is outside the controller domain")
        if low >= high:
            raise ValueError(f"{low_key} must be less than {high_key}")
    if not Decimal("0.001") <= Decimal(config["z_pitch_mm"]) <= Decimal("1000"):
        raise ValueError("z_pitch_mm is outside the controller domain")
    if config["z_min_count"] >= config["z_max_count"]:
        raise ValueError("z_min_count must be less than z_max_count")
    if calibration_words(config) != values:
        raise ValueError("calibration vector does not round-trip canonically")
    return config


def tool_words(rows: Sequence[Mapping[str, Any] | None]) -> tuple[int, ...]:
    """Encode all sixteen installed physical DO channels as 66 canonical WORDs.

    ``rows[n]`` represents physical DO channel n+1.  Use ``None`` or
    ``{"role": "unmapped"}`` for an unassigned channel.
    """
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or len(rows) != 16:
        raise ValueError("tool rows must contain exactly sixteen physical DO channels")
    words = [TOOL_ENCODING_VERSION, 0]
    for channel, row in enumerate(rows, 1):
        if row is not None and not isinstance(row, Mapping):
            raise ValueError(f"DO{channel} row must be a mapping or None")
        if row is None or row.get("role", "unmapped") == "unmapped":
            if row is not None and any(
                row.get(key) not in (None, False, 0, "hold_last")
                for key in ("on_level", "vacuum_ok_di", "vacuum_ok_level", "fault_output_policy")
            ):
                raise ValueError(f"unmapped DO{channel} must have zero/default fields")
            words.extend((0, 0, 0, 0))
            continue
        if row.get("role") != "vacuum":
            raise ValueError(f"DO{channel} role must be 'unmapped' or 'vacuum'")
        on_level = _bool(row["on_level"], f"DO{channel}.on_level")
        vacuum_ok_level = _bool(row["vacuum_ok_level"], f"DO{channel}.vacuum_ok_level")
        vacuum_ok_di = row["vacuum_ok_di"]
        if vacuum_ok_di is not None:
            vacuum_ok_di = _int(vacuum_ok_di, f"DO{channel}.vacuum_ok_di", 1, 16)
        policy = row["fault_output_policy"]
        if policy not in ("hold_last", "set_off"):
            raise ValueError(f"DO{channel}.fault_output_policy must be 'hold_last' or 'set_off'")
        flags = int(on_level) | (int(vacuum_ok_level) << 1) | (int(policy == "set_off") << 2)
        words.extend((1, flags, vacuum_ok_di or 0, 0))
    if len(words) != TOOL_WORDS:
        raise AssertionError(f"tool vector has {len(words)} WORDs, expected {TOOL_WORDS}")
    return tuple(words)


def tool_fingerprint(rows: Sequence[Mapping[str, Any] | None]) -> int:
    """Return the IEEE CRC-32 of the complete installed tool vector."""
    return crc32_words(tool_words(rows))


def fingerprint_hex(value: int) -> str:
    """Format a protocol U32 fingerprint for program-document JSON."""
    return f"{_int(value, 'fingerprint', 0, 0xFFFFFFFF):08X}"
