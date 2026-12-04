from __future__ import annotations

import pytest

from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_VERSION,
    ControlFrameTracker,
    OpcUaControlFrame,
)
from scara_studio.psoc_direct import DirectPsocSnapshot
from scara_studio.sfc.codesys_di_adapter import adapt_codesys_di_observation
from scara_studio.sfc.di_adapter import (
    DIRECT_DI_MAP_VERSION,
    DIObservationUnavailable,
    adapt_direct_di_observation,
)


_DIRECT_WORDS = 125
_DI_IMAGE = 4
_DI_BOOT_NONCE = 6
_DI_SEQUENCE = 10
_DI_SOURCE_TIME = 12
_DI_SOURCE_FLAGS = 14
_DI_SOURCE_SCHEMA = 15
_DI_QUALITY = 71
_MAP_VERSION = 80
_DI_SOURCE_AGE = 90
_BOOT_NONCE = 0xFEDCBA9876543210
_SAMPLE_SEQUENCE = 0x89ABCDEF
_SOURCE_TIME = 0xF2345678


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _put_u64(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 48) & 0xFFFF
    words[offset + 1] = (value >> 32) & 0xFFFF
    words[offset + 2] = (value >> 16) & 0xFFFF
    words[offset + 3] = value & 0xFFFF


def _valid_direct_words(*, source_age_ms: int = 40, image: int = 0xA55A) -> list[int]:
    words = [0] * _DIRECT_WORDS
    words[_DI_IMAGE] = image
    _put_u64(words, _DI_BOOT_NONCE, _BOOT_NONCE)
    _put_u32(words, _DI_SEQUENCE, _SAMPLE_SEQUENCE)
    _put_u32(words, _DI_SOURCE_TIME, _SOURCE_TIME)
    words[_DI_SOURCE_FLAGS] = 0x0003  # source identity + acquisition valid
    words[_DI_SOURCE_SCHEMA] = 1
    words[_DI_QUALITY] = 0x0001
    words[_MAP_VERSION] = DIRECT_DI_MAP_VERSION
    words[_DI_SOURCE_AGE] = source_age_ms
    return words


def _adapt_mapping(
    words: list[int], *, transport_age_bound_ms: int = 35
):
    return adapt_direct_di_observation(
        dict(enumerate(words)),
        session_id="direct-session-7",
        received_at_ms=55_555,
        transport_age_bound_ms=transport_age_bound_ms,
    )


def _direct_snapshot(
    *,
    received_monotonic_s: float = 12.5,
    input_word_times: tuple[float | None, ...] | None = None,
    fc04_elapsed_ms: float = 125.0,
    source_age_ms: int = 40,
) -> DirectPsocSnapshot:
    return DirectPsocSnapshot(
        words=tuple(_valid_direct_words(source_age_ms=source_age_ms)),
        ao_commands=(0, 0, 0, 0),
        received_monotonic_s=received_monotonic_s,
        fc04_elapsed_ms=fc04_elapsed_ms,
        input_word_received_monotonic_s=(
            input_word_times
            if input_word_times is not None
            else (12.5,) * _DIRECT_WORDS
        ),
    )


def _put_frame_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _validated_codesys_frame(
    *, gateway_age_ms: int = 125, observed_monotonic_s: float = 100.0
) -> OpcUaControlFrame:
    generation = 2
    words = [0] * FRAME_WORDS
    words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    _put_frame_u32(words, 2, generation)
    _put_frame_u32(words, 4, 0x1234)
    words[15] = gateway_age_ms
    words[16:141] = _valid_direct_words()
    _put_frame_u32(words, 158, generation)
    tracker = ControlFrameTracker(clock=lambda: observed_monotonic_s)
    return tracker.observe(words, observed_monotonic_s=observed_monotonic_s)


def test_direct_map8_decodes_unsigned_high_word_identities_and_adds_age_bound() -> None:
    observation = _adapt_mapping(_valid_direct_words())

    assert observation.session_id == "direct-session-7"
    assert observation.boot_epoch == f"{_BOOT_NONCE:016x}"
    assert observation.sample_sequence == _SAMPLE_SEQUENCE
    assert observation.source_timestamp_ms == _SOURCE_TIME
    assert observation.image == 0xA55A
    assert observation.level(2) is True
    assert observation.level(1) is False
    assert observation.source_age_ms == 40 + 35
    assert observation.received_at_ms == 55_555
    assert observation.map_version == DIRECT_DI_MAP_VERSION
    assert observation.source_schema_version == 1


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({_MAP_VERSION: 7}, "requires Direct map version 8"),
        ({_DI_SOURCE_FLAGS: 0x0002}, "identity/acquisition flags"),
        ({_DI_SOURCE_SCHEMA: 2}, "source schema version is unsupported"),
        ({_DI_QUALITY: 0x0003}, "quality is invalid or stale"),
        ({_DI_BOOT_NONCE: 0, _DI_BOOT_NONCE + 1: 0, _DI_BOOT_NONCE + 2: 0, _DI_BOOT_NONCE + 3: 0}, "boot nonce is invalid"),
        ({_DI_SOURCE_AGE: 0xFFFF}, "source age is unavailable"),
    ],
    ids=["legacy-map-v7", "missing-identity-flag", "unsupported-schema", "reserved-quality-flag", "zero-boot-nonce", "unknown-source-age"],
)
def test_direct_map_rejects_untrusted_identity_quality_schema_and_age(
    updates: dict[int, int], reason: str
) -> None:
    words = _valid_direct_words()
    for offset, value in updates.items():
        words[offset] = value

    with pytest.raises(DIObservationUnavailable, match=reason):
        _adapt_mapping(words)


def test_direct_mapping_requires_all_125_words_and_strict_uint16_values() -> None:
    missing_word = dict(enumerate(_valid_direct_words()))
    del missing_word[124]
    with pytest.raises(DIObservationUnavailable, match="exactly offsets 0..124"):
        adapt_direct_di_observation(
            missing_word,
            session_id="direct-session-7",
            received_at_ms=55_555,
            transport_age_bound_ms=35,
        )

    bool_word = _valid_direct_words()
    bool_word[_DI_IMAGE] = True
    with pytest.raises(DIObservationUnavailable, match="exactly 125 UINT16 words"):
        _adapt_mapping(bool_word)

    out_of_range_word = _valid_direct_words()
    out_of_range_word[_DI_IMAGE] = 0x1_0000
    with pytest.raises(DIObservationUnavailable, match="exactly 125 UINT16 words"):
        _adapt_mapping(out_of_range_word)


def test_direct_adapter_requires_explicit_positive_transport_age_bound() -> None:
    words = dict(enumerate(_valid_direct_words()))
    with pytest.raises(TypeError, match="transport_age_bound_ms"):
        adapt_direct_di_observation(
            words,
            session_id="direct-session-7",
            received_at_ms=55_555,
        )

    with pytest.raises(DIObservationUnavailable, match="positive bounded transport/cache age"):
        _adapt_mapping(_valid_direct_words(), transport_age_bound_ms=0)


@pytest.mark.parametrize(
    ("source_age_ms", "bound_ms", "accepted_age_ms"),
    [(698, 1, 699), (699, 1, None), (700, 1, None)],
    ids=["last-fresh-millisecond", "stale-at-700ms-boundary", "stale-after-limit"],
)
def test_direct_age_bound_enforces_strict_700ms_freshness_limit(
    source_age_ms: int, bound_ms: int, accepted_age_ms: int | None
) -> None:
    words = _valid_direct_words(source_age_ms=source_age_ms)

    if accepted_age_ms is None:
        with pytest.raises(DIObservationUnavailable, match="exceeds the freshness limit"):
            _adapt_mapping(words, transport_age_bound_ms=bound_ms)
    else:
        observation = _adapt_mapping(words, transport_age_bound_ms=bound_ms)
        assert observation.source_age_ms == accepted_age_ms


def test_direct_snapshot_requires_coherent_125_word_receipt_and_does_not_restamp_cache() -> None:
    snapshot = _direct_snapshot()
    observation = adapt_direct_di_observation(
        snapshot,
        session_id="direct-session-7",
        received_at_ms=12_500,
        transport_age_bound_ms=125,
    )
    assert observation.source_age_ms == 40 + 125

    mixed_receipt_times = [12.5] * _DIRECT_WORDS
    mixed_receipt_times[124] = 12.501
    torn_snapshot = _direct_snapshot(input_word_times=tuple(mixed_receipt_times))
    with pytest.raises(DIObservationUnavailable, match="not one coherent 125-word read"):
        adapt_direct_di_observation(
            torn_snapshot,
            session_id="direct-session-7",
            received_at_ms=12_500,
            transport_age_bound_ms=125,
        )

    cached_snapshot = _direct_snapshot(received_monotonic_s=13.5)
    with pytest.raises(DIObservationUnavailable, match="receipt time does not match"):
        adapt_direct_di_observation(
            cached_snapshot,
            session_id="direct-session-7",
            received_at_ms=13_500,
            transport_age_bound_ms=125,
        )


def test_direct_snapshot_rtt_must_fit_inside_the_conservative_bound() -> None:
    snapshot = _direct_snapshot(fc04_elapsed_ms=126)

    with pytest.raises(DIObservationUnavailable, match="RTT exceeds the transport-age bound"):
        adapt_direct_di_observation(
            snapshot,
            session_id="direct-session-7",
            received_at_ms=12_500,
            transport_age_bound_ms=125,
        )


def test_codesys_frame_preserves_gateway_and_cached_response_residence_age() -> None:
    first = _validated_codesys_frame(gateway_age_ms=125, observed_monotonic_s=100.0)
    tracker = ControlFrameTracker(clock=lambda: 100.2)
    # Seed the tracker with the original validated publication, then observe
    # the same generation later to model a gateway returning its cached frame.
    first = tracker.observe(first.words, observed_monotonic_s=100.0)
    cached = tracker.observe(first.words, observed_monotonic_s=100.2)

    assert cached.generation == first.generation
    assert cached.outer_changed_monotonic_s == 100.0
    assert cached.raw_received_monotonic_s == 99.875

    observation = adapt_codesys_di_observation(
        cached,
        session_id="codesys-session-3",
        received_at_ms=100_200,
        expected_owner_session_id=0x1234,
    )

    # 125 ms gateway age + 200 ms residence after the original frame change,
    # plus 40 ms source age from the DI producer.
    assert observation.source_age_ms == 125 + 200 + 40
    assert observation.boot_epoch == f"{_BOOT_NONCE:016x}"
    assert observation.sample_sequence == _SAMPLE_SEQUENCE
    assert observation.source_timestamp_ms == _SOURCE_TIME
    assert observation.map_version == DIRECT_DI_MAP_VERSION


def test_codesys_adapter_requires_a_validated_control_frame() -> None:
    with pytest.raises(DIObservationUnavailable, match="validated CODESYS control frame"):
        adapt_codesys_di_observation(
            tuple(_validated_codesys_frame().words),
            session_id="codesys-session-3",
            received_at_ms=100_000,
        )
