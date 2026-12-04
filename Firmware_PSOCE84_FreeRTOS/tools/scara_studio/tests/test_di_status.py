import pytest
from scara_studio.ui.di_status import DIStatusPresenter


def test_all_on_mask_is_a_valid_fresh_measurement():
    rows = DIStatusPresenter().update(0xFFFF, True, 0, 10.0, True, "en")

    assert len(rows) == 16
    assert [row.channel for row in rows] == list(range(1, 17))
    assert all(row.value_text == "ON" for row in rows)
    assert all(row.state == "fresh" and row.freshness_text == "Fresh" for row in rows)
    assert all(row.age_text == "0 ms" for row in rows)


@pytest.mark.parametrize(
    ("mask", "expected_on"),
    [(0x0001, {1}), (0x8000, {16}), (0xA005, {1, 3, 14, 16})],
)
def test_mask_bits_map_from_di1_at_lsb(mask, expected_on):
    rows = DIStatusPresenter().update(mask, True, 0, 1.0, True, "en")

    assert {row.channel for row in rows if row.value_text == "ON"} == expected_on
    assert {row.channel for row in rows if row.value_text == "OFF"} == set(range(1, 17)) - expected_on


def test_rows_without_a_confirmed_sample_are_unavailable():
    rows = DIStatusPresenter().update(None, False, None, 1.0, True, "en")

    assert len(rows) == 16
    assert all(row.value_text == "—" for row in rows)
    assert all(row.state == "unavailable" for row in rows)
    assert all(row.freshness_text == "Unavailable" and row.age_text == "—" for row in rows)


def test_stale_or_disconnected_updates_retain_value_and_increase_age():
    presenter = DIStatusPresenter()
    presenter.update(0x0001, True, 200, 10.0, True, "en")

    stale = presenter.update(None, False, None, 10.5, True, "en")
    disconnected = presenter.update(None, False, None, 11.25, False, "en")

    assert stale[0].value_text == "ON"
    assert stale[0].state == "stale" and stale[0].freshness_text == "Stale"
    assert stale[0].age_text == "700 ms"
    assert disconnected[0].value_text == "ON"
    assert disconnected[0].state == "stale" and disconnected[0].freshness_text == "Stale"
    assert disconnected[0].age_text == "1450 ms"
    assert "Stale" in disconnected[0].tooltip


def test_stale_quality_does_not_overwrite_last_confirmed_mask_and_fresh_recovers():
    presenter = DIStatusPresenter()
    presenter.update(0x0001, True, 100, 20.0, True, "en")

    stale = presenter.update(0x0002, False, 0, 20.2, True, "en")
    recovered = presenter.update(0x0002, True, 25, 20.3, True, "en")

    assert stale[0].value_text == "ON" and stale[1].value_text == "OFF"
    assert all(row.state == "stale" for row in stale)
    assert recovered[0].value_text == "OFF" and recovered[1].value_text == "ON"
    assert all(row.state == "fresh" for row in recovered)
    assert all(row.age_text == "25 ms" for row in recovered)


@pytest.mark.parametrize("invalid_age", [None, -1, True, float("nan"), float("inf")])
def test_invalid_freshness_metadata_does_not_replace_cached_values(invalid_age):
    presenter = DIStatusPresenter()
    presenter.update(0x0001, True, 100, 5.0, True, "en")

    rows = presenter.update(0x0002, True, invalid_age, 5.5, True, "en")

    assert rows[0].value_text == "ON" and rows[1].value_text == "OFF"
    assert all(row.state == "stale" for row in rows)
    assert all(row.age_text == "600 ms" for row in rows)


@pytest.mark.parametrize("mask", [True, False, -1, 0x10000, 1.0, "1"])
def test_invalid_masks_are_rejected_without_changing_cache(mask):
    presenter = DIStatusPresenter()
    presenter.update(0x0001, True, 100, 5.0, True, "en")

    with pytest.raises(ValueError):
        presenter.update(mask, True, 0, 5.5, True, "en")

    rows = presenter.update(None, False, None, 5.5, True, "en")
    assert rows[0].value_text == "ON" and rows[1].value_text == "OFF"
    assert all(row.state == "stale" for row in rows)


@pytest.mark.parametrize("now", [float("nan"), float("inf"), float("-inf"), 10**1000])
def test_nonfinite_clock_is_rejected_without_changing_cache(now):
    presenter = DIStatusPresenter()
    presenter.update(0x0001, True, 100, 5.0, True, "en")

    with pytest.raises(ValueError):
        presenter.update(0x0002, True, 0, now, True, "en")

    rows = presenter.update(None, False, None, 5.5, True, "en")
    assert rows[0].value_text == "ON" and rows[1].value_text == "OFF"


def test_freshness_and_tooltips_are_localized_to_english_or_thai():
    presenter = DIStatusPresenter()
    presenter.update(0x0001, True, 100, 1.0, True, "en")

    english = presenter.update(None, False, None, 1.2, True, "en")[0]
    thai = presenter.update(None, False, None, 1.2, True, "th")[0]

    assert english.freshness_text == "Stale" and "Stale" in english.tooltip
    assert thai.freshness_text == "ข้อมูลเก่า"
    assert thai.age_text == "300 ms"
    assert "ข้อมูลเก่า" in thai.tooltip
