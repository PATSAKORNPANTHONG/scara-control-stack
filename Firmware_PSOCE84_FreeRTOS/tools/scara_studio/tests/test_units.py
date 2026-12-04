from __future__ import annotations

import pytest
from scara_studio.units import (
    legacy_xy_milli_cm_to_millimetres,
    micrometres_to_millimetres,
    millimetres_to_legacy_xy_milli_cm,
    millimetres_to_micrometres,
)


@pytest.mark.parametrize("value_mm", [-234.567, -0.005, 0.0, 12.345, 234.567])
def test_millimetres_and_micrometres_round_trip_at_protocol_precision(value_mm):
    assert micrometres_to_millimetres(millimetres_to_micrometres(value_mm)) == pytest.approx(
        value_mm, abs=0.0005
    )


@pytest.mark.parametrize("value_mm", [-240.0, -0.005, 0.0, 12.345, 240.0])
def test_mm_and_legacy_cm_times_1000_round_trip(value_mm):
    assert legacy_xy_milli_cm_to_millimetres(
        millimetres_to_legacy_xy_milli_cm(value_mm)
    ) == pytest.approx(value_mm, abs=0.005)


def test_legacy_xy_conversion_matches_cm_times_one_thousand():
    assert millimetres_to_legacy_xy_milli_cm(125.5) == 12_550
    assert legacy_xy_milli_cm_to_millimetres(-12_550) == -125.5


@pytest.mark.parametrize("convert", [millimetres_to_micrometres, millimetres_to_legacy_xy_milli_cm])
def test_coordinate_conversions_reject_non_finite(convert):
    with pytest.raises(ValueError, match="finite"):
        convert(float("nan"))
