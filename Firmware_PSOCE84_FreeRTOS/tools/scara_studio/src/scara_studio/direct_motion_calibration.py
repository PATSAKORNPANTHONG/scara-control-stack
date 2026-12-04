"""Bundled, immutable calibration for direct PSoC jogs."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class DirectMotionCalibration:
    """Validated kinematic and homing values copied from the legacy profile."""

    zero_j1: int
    zero_j2: int
    z_zero_count: int
    home_speed_j1_rpm: int
    home_speed_j2_rpm: int
    home_speed_j3_rpm: int
    j1_count_sign: int
    j2_count_sign: int
    z_count_sign: int
    j2_comp_enable: int
    j2_comp_j1_ref_counts: int
    j2_comp_counts: int
    motor_counts_rev: float
    gear_j1: float
    gear_j2: float
    z_gear: float
    z_pitch_mm: float
    l1_cm: float
    l2_cm: float
    j1_min_deg: float
    j1_max_deg: float
    j2_min_deg: float
    j2_max_deg: float
    z_min_count: int
    z_max_count: int

    def __post_init__(self) -> None:
        for name in (
            "zero_j1", "zero_j2", "z_zero_count", "j2_comp_j1_ref_counts",
            "j2_comp_counts", "z_min_count", "z_max_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or not -(1 << 31) <= value <= (1 << 31) - 1:
                raise ValueError(f"{name} must be a signed 32-bit integer")
        for name in ("home_speed_j1_rpm", "home_speed_j2_rpm", "home_speed_j3_rpm"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 3000:
                raise ValueError(f"{name} must be 1..3000 RPM")
        for name in ("j1_count_sign", "j2_count_sign", "z_count_sign"):
            if type(getattr(self, name)) is not int or getattr(self, name) not in (-1, 1):
                raise ValueError(f"{name} must be -1 or 1")
        if type(self.j2_comp_enable) is not int or self.j2_comp_enable not in (0, 1):
            raise ValueError("j2_comp_enable must be 0 or 1")
        if self.j2_comp_j1_ref_counts == 0:
            raise ValueError("j2_comp_j1_ref_counts must not be zero")
        for name in (
            "motor_counts_rev", "gear_j1", "gear_j2", "z_gear", "z_pitch_mm",
            "l1_cm", "l2_cm",
        ):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive and finite")
        for name in ("j1_min_deg", "j1_max_deg", "j2_min_deg", "j2_max_deg"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
        if self.j1_min_deg >= self.j1_max_deg or self.j2_min_deg >= self.j2_max_deg:
            raise ValueError("Joint minimums must be below their maximums")
        if self.z_min_count >= self.z_max_count:
            raise ValueError("z_min_count must be below z_max_count")

    @property
    def home_offsets(self) -> tuple[int, int, int]:
        return self.zero_j1, self.zero_j2, self.z_zero_count

    @property
    def home_speeds(self) -> tuple[int, int, int]:
        return self.home_speed_j1_rpm, self.home_speed_j2_rpm, self.home_speed_j3_rpm

    def compensation_counts(self, j1_delta_counts: int) -> int:
        """Return legacy rounded J2 coupling for a raw J1 encoder displacement."""
        if type(j1_delta_counts) is not int or not -(1 << 32) < j1_delta_counts < (1 << 32):
            raise ValueError("J1 displacement must fit the difference of signed 32-bit counts")
        if not self.j2_comp_enable:
            return 0
        ratio = self.j2_comp_counts / self.j2_comp_j1_ref_counts
        return round(j1_delta_counts * ratio)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> DirectMotionCalibration:
        expected = {
            "schema_version", "gear_j1", "gear_j2", "home_speed_j1_rpm",
            "home_speed_j2_rpm", "home_speed_j3_rpm", "j1_count_sign",
            "j1_max_deg", "j1_min_deg", "j2_comp_counts", "j2_comp_enable",
            "j2_comp_j1_ref_counts", "j2_count_sign", "j2_max_deg", "j2_min_deg",
            "l1_cm", "l2_cm", "motor_counts_rev", "z_count_sign", "z_gear",
            "z_max_count", "z_min_count", "z_pitch_mm", "z_zero_count",
            "zero_j1", "zero_j2",
        }
        if (
            set(value) != expected
            or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1
        ):
            raise ValueError("Direct motion calibration has an unknown schema or field set")
        return cls(
            zero_j1=value["zero_j1"], zero_j2=value["zero_j2"],
            z_zero_count=value["z_zero_count"],
            home_speed_j1_rpm=value["home_speed_j1_rpm"],
            home_speed_j2_rpm=value["home_speed_j2_rpm"],
            home_speed_j3_rpm=value["home_speed_j3_rpm"],
            j1_count_sign=value["j1_count_sign"], j2_count_sign=value["j2_count_sign"],
            z_count_sign=value["z_count_sign"], j2_comp_enable=value["j2_comp_enable"],
            j2_comp_j1_ref_counts=value["j2_comp_j1_ref_counts"],
            j2_comp_counts=value["j2_comp_counts"],
            motor_counts_rev=value["motor_counts_rev"], gear_j1=value["gear_j1"],
            gear_j2=value["gear_j2"], z_gear=value["z_gear"],
            z_pitch_mm=value["z_pitch_mm"], l1_cm=value["l1_cm"], l2_cm=value["l2_cm"],
            j1_min_deg=value["j1_min_deg"], j1_max_deg=value["j1_max_deg"],
            j2_min_deg=value["j2_min_deg"], j2_max_deg=value["j2_max_deg"],
            z_min_count=value["z_min_count"], z_max_count=value["z_max_count"],
        )


def _load_default_calibration() -> DirectMotionCalibration:
    resource = files("scara_studio").joinpath("data/direct_motion_calibration.json")
    payload = json.loads(resource.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Bundled direct motion calibration must be a JSON object")
    return DirectMotionCalibration.from_mapping(payload)


DEFAULT_DIRECT_CALIBRATION = _load_default_calibration()
