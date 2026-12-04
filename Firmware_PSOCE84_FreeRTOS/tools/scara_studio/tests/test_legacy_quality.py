from __future__ import annotations

import pytest

from scara_studio.legacy_telemetry import (
    LEGACY_SENSOR_STALE_AFTER_MS,
    LEGACY_STATUS_MAGIC,
    LEGACY_STATUS_WORDS,
    ChannelQuality,
    decode_legacy_telemetry,
)


@pytest.mark.parametrize(
    ("age_ms", "expected_stale"),
    ((0, False), (499, False), (500, True), (65535, True)),
)
def test_quality_age_uses_strict_unit_100_freshness_limit(age_ms, expected_stale):
    quality = ChannelQuality(status_word=0x0005, sample_age_ms=age_ms, available=True)

    assert LEGACY_SENSOR_STALE_AFTER_MS == 500
    assert quality.valid is True
    assert quality.calibrated is True
    assert quality.stale is expected_stale


def test_quality_keeps_stale_flag_and_unavailable_metadata_distinct():
    assert ChannelQuality(status_word=0x0008, sample_age_ms=10, available=True).stale
    assert ChannelQuality(status_word=0x0000, sample_age_ms=65535, available=False).stale is None


def test_decoder_marks_ina_sample_stale_at_500_ms_even_without_stale_bit():
    words = [0] * LEGACY_STATUS_WORDS
    words[0] = LEGACY_STATUS_MAGIC
    words[1] = 2
    words[92] = 0x0005  # INA1 valid + calibrated; explicit stale bit is clear.
    words[106] = 500    # Source age reaches the strict freshness boundary.
    words[109] = 5      # Gateway map version exposing quality/age.

    snapshot = decode_legacy_telemetry(words)

    assert snapshot.ina[0].quality.valid is True
    assert snapshot.ina[0].quality.stale is True
