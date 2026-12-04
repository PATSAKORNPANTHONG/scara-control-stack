"""PLC image and transactional upload boundary cases; no target operations."""

import pytest

from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.plc_image import (
    HEADER_WORDS, PlcImageError, compile_plc_chart, image_crc32, validate_plc_image,
)
from scara_studio.sfc.plc_store import (
    PlcImageStore, PlcUploadError, UploadIdentity, upload_chunks,
)
from test_sfc_inputs_runtime import _chart_mapping


def _image():
    mapping = _chart_mapping(guard={"kind": "level", "channel": 16, "expected": True})
    mapping["execution_owner"] = "plc"
    return compile_plc_chart(SFCChart.from_mapping(mapping))


def _repair_crc(words):
    crc = image_crc32(words)
    words[6:8] = [crc >> 16, crc & 65535]
    return words


def test_compile_preserves_identity_and_source_hash_deterministically():
    image = _image()
    assert image == _image()
    assert image.step_ids == ("step-a", "step-b", "step-c")
    assert image.transition_ids == ("transition-ab",)
    assert image.info.step_count == 3
    assert image.info.guard_count == 1
    assert len(image.info.source_sha256) == 64
    assert image.info.image_crc32 == image_crc32(image.words)


def test_hosted_chart_cannot_be_silently_compiled_for_plc():
    with pytest.raises(PlcImageError, match="execution_owner"):
        compile_plc_chart(SFCChart.from_mapping(_chart_mapping()))


@pytest.mark.parametrize(
    ("marker", "value"),
    (
        ("payload_estimate", True),
        ("payload_capture", {"mass_g": 12.5, "mass_known": True}),
    ),
)
def test_plc_compiler_rejects_unsupported_move_z_payload_markers(marker, value):
    action = {
        "id": "lift",
        "type": "move_z_counts",
        "point_id": "target",
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 1000,
        marker: value,
    }
    mapping = _chart_mapping(initial_actions=(action,))
    mapping["execution_owner"] = "plc"
    mapping["points"] = [{
        "id": "target",
        "name": "Target",
        "encoder_counts": [100, 200, 300],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }]

    with pytest.raises(PlcImageError, match=marker):
        compile_plc_chart(SFCChart.from_mapping(mapping))


@pytest.mark.parametrize("word,value", [(13, 1), (15, 1), (HEADER_WORDS + 9, 1)])
def test_recomputed_crc_does_not_hide_reserved_field_corruption(word, value):
    words = list(_image().words)
    words[word] = value
    with pytest.raises(PlcImageError):
        validate_plc_image(_repair_crc(words))


def test_corrupted_payload_and_trailing_data_are_rejected():
    words = list(_image().words)
    words[-1] ^= 1
    with pytest.raises(PlcImageError, match="CRC"):
        validate_plc_image(words)
    with pytest.raises(PlcImageError, match="length"):
        validate_plc_image([*_image().words, 0])


def test_word_booleans_are_not_accepted_as_integers():
    words = list(_image().words)
    words[15] = False
    with pytest.raises(PlcImageError, match="bool"):
        validate_plc_image(words)


def test_zero_timer_is_rejected_even_with_recomputed_crc():
    image = _image()
    words = list(image.words)
    base = image.info.guard_offset
    words[base:base + 6] = [5, 0, 0, 0, 0, 0]
    with pytest.raises(PlcImageError, match="timer"):
        validate_plc_image(_repair_crc(words))


def test_upload_is_staged_until_complete_commit_and_duplicate_chunk_is_idempotent():
    image, store, identity = _image(), PlcImageStore(), UploadIdentity(1, 2, 3)
    store.begin(identity, len(image.words), image.info.image_crc32, idle=True)
    for offset, words in upload_chunks(image):
        store.chunk(identity, offset, words)
        store.chunk(identity, offset, words)
        assert store.active is None
    assert store.commit(identity, idle=True) == image.words
    assert store.active == image.words
    assert store.received_words == 0
    with pytest.raises(PlcUploadError, match="replayed"):
        store.begin(identity, len(image.words), image.info.image_crc32, idle=True)


def test_incomplete_foreign_or_busy_upload_cannot_commit():
    image, store, identity = _image(), PlcImageStore(), UploadIdentity(1, 2, 3)
    store.begin(identity, len(image.words), image.info.image_crc32, idle=True)
    with pytest.raises(PlcUploadError, match="complete"):
        store.commit(identity, idle=True)
    with pytest.raises(PlcUploadError, match="foreign"):
        store.chunk(UploadIdentity(1, 2, 4), 0, (1,))
    for offset, words in upload_chunks(image):
        store.chunk(identity, offset, words)
    with pytest.raises(PlcUploadError, match="idle"):
        store.commit(identity, idle=False)
    assert store.active is None


def test_disconnect_discards_staging_preserves_active_and_rejects_late_commit():
    image, store = _image(), PlcImageStore()
    first, second = UploadIdentity(1, 2, 3), UploadIdentity(1, 2, 4)
    store.begin(first, len(image.words), image.info.image_crc32, idle=True)
    for offset, words in upload_chunks(image):
        store.chunk(first, offset, words)
    store.commit(first, idle=True)
    store.begin(second, len(image.words), image.info.image_crc32, idle=True)
    store.chunk(second, 0, image.words[:10])
    store.invalidate_connection()
    assert store.active == image.words
    assert store.received_words == 0
    with pytest.raises(PlcUploadError, match="foreign"):
        store.commit(second, idle=True)
