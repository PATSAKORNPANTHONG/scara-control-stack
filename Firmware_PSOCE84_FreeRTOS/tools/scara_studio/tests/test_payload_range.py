import pytest

from scara_studio.payload_range import PayloadRange, classify_payload


@pytest.mark.parametrize(
    ("mass_g", "expected"),
    [
        (66.999, PayloadRange.UNDERLOAD),
        (67.0, PayloadRange.GOOD),
        (197.0, PayloadRange.GOOD),
        (197.001, PayloadRange.OVERSIZE),
        (399.999, PayloadRange.OVERSIZE),
        (400.0, PayloadRange.OVERLOAD),
        (450.0, PayloadRange.OVERLOAD),
    ],
)
def test_payload_classes_preserve_good_bounds_and_apply_inclusive_overload(mass_g, expected):
    assert classify_payload(mass_g, 132.0, 65.0, 400.0) is expected


def test_legacy_payload_classification_uses_default_overload_threshold():
    assert classify_payload(399.999, 132.0, 65.0) is PayloadRange.OVERSIZE
    assert classify_payload(400.0, 132.0, 65.0) is PayloadRange.OVERLOAD


@pytest.mark.parametrize("overload_g", [197.0, 196.999, 100.0, float("nan"), float("inf")])
def test_payload_classification_is_unavailable_when_overload_threshold_is_invalid(overload_g):
    assert classify_payload(200.0, 132.0, 65.0, overload_g) is PayloadRange.UNAVAILABLE


@pytest.mark.parametrize(
    ("mass_g", "target_g", "tolerance_g", "overload_g"),
    [
        (float("nan"), 132.0, 65.0, 400.0),
        (100.0, -1.0, 65.0, 400.0),
        (100.0, 132.0, -1.0, 400.0),
    ],
)
def test_payload_classification_is_unavailable_for_nonfinite_or_negative_inputs(
    mass_g, target_g, tolerance_g, overload_g
):
    assert classify_payload(mass_g, target_g, tolerance_g, overload_g) is PayloadRange.UNAVAILABLE
