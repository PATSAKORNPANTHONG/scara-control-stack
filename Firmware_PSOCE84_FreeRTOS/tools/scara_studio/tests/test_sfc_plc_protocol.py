"""Strict offline codec checks for the candidate SFC OPC UA V1 wire arrays."""

import struct
import zlib

import pytest

from scara_studio.sfc.plc_protocol import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_SIGNATURE,
    INTERFACE_VERSION,
    OP_ACQUIRE,
    OP_BEGIN,
    OP_CHUNK,
    OP_RUN,
    OP_SETUP,
    OP_RESET_CHART,
    REQUEST_CRC_WORD_OFFSET,
    REQUEST_MAGIC,
    REQUEST_WORDS,
    RESULT_IDLE,
    SETUP_ENABLE,
    SETUP_HOME_OFFSET,
    SfcPlcProtocolError,
    SfcPlcRequest,
    decode_frame,
    decode_request,
    encode_request,
    validate_interface_signature,
)


def _put_u32(words, offset, value):
    words[offset:offset + 2] = [(value >> 16) & 0xFFFF, value & 0xFFFF]


def _put_u64(words, offset, value):
    words[offset:offset + 4] = [
        (value >> 48) & 0xFFFF,
        (value >> 32) & 0xFFFF,
        (value >> 16) & 0xFFFF,
        value & 0xFFFF,
    ]


def _recrc(words):
    copy = list(words)
    copy[REQUEST_CRC_WORD_OFFSET:REQUEST_CRC_WORD_OFFSET + 2] = [0, 0]
    checksum = zlib.crc32(struct.pack(">192H", *copy)) & 0xFFFF_FFFF
    _put_u32(words, REQUEST_CRC_WORD_OFFSET, checksum)
    return words


def _frame():
    words = [0] * FRAME_WORDS
    words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    _put_u32(words, 2, 2)
    _put_u32(words, 4, 17)
    words[11] = RESULT_IDLE
    _put_u32(words, 94, 2)
    return words


def test_acquire_round_trip_preserves_boot_bound_challenge_and_request_identity():
    request = SfcPlcRequest(
        plc_boot_id=17,
        session_id=0,
        request_id=8,
        operation=OP_ACQUIRE,
        acquire_challenge=(17 << 32) | 91,
    )

    encoded = encode_request(request)
    assert len(encoded) == REQUEST_WORDS
    assert encoded[:2] == (REQUEST_MAGIC, INTERFACE_VERSION)
    assert encoded[34:38] == (0, 17, 0, 91)
    assert decode_request(encoded) == request


def test_interface_signature_is_exact_and_scalar_typed():
    assert validate_interface_signature(INTERFACE_SIGNATURE) == INTERFACE_SIGNATURE
    for value in (None, b"SCARA_STUDIO_OPCUA_SFC_V1", "SCARA_STUDIO_OPCUA_CONTROL_V1"):
        with pytest.raises(SfcPlcProtocolError, match="signature"):
            validate_interface_signature(value)


def test_reset_chart_is_nonactuating_sessionless_and_carries_no_challenge():
    request = SfcPlcRequest(17, 0, 9, OP_RESET_CHART)
    assert decode_request(encode_request(request)) == request
    with pytest.raises(SfcPlcProtocolError, match="RESET_CHART"):
        SfcPlcRequest(17, 5, 9, OP_RESET_CHART)


def test_request_crc_covers_the_full_fixed_width_array():
    words = list(encode_request(SfcPlcRequest(17, 5, 8, OP_BEGIN, transfer_id=9,
                                              image_word_count=32, image_crc32=0x12345678)))
    words[191] = 1
    with pytest.raises(SfcPlcProtocolError, match="CRC32"):
        decode_request(words)


def test_begin_image_word_count_is_high_word_first_udint():
    for image_word_count in (32, 4768):
        request = SfcPlcRequest(17, 5, 8, OP_BEGIN, transfer_id=9,
                                image_word_count=image_word_count, image_crc32=1)
        encoded = encode_request(request)
        assert encoded[14:16] == (0, image_word_count)
        assert decode_request(encoded) == request

    malformed = list(encode_request(SfcPlcRequest(
        17, 5, 8, OP_BEGIN, transfer_id=9, image_word_count=32, image_crc32=1,
    )))
    malformed[14:16] = [32, 0]
    with pytest.raises(SfcPlcProtocolError, match="32..4768"):
        decode_request(_recrc(malformed))


def test_reserved_and_unused_chunk_padding_words_are_rejected_after_valid_crc():
    begin = list(encode_request(SfcPlcRequest(17, 5, 8, OP_BEGIN, transfer_id=9,
                                              image_word_count=32, image_crc32=1)))
    begin[33] = 1
    with pytest.raises(SfcPlcProtocolError, match="reserved"):
        decode_request(_recrc(begin))

    chunk = list(encode_request(SfcPlcRequest(17, 5, 9, OP_CHUNK, transfer_id=10,
                                              chunk_offset=0, chunk_words=(0x1234, 0x5678))))
    chunk[66] = 1
    with pytest.raises(SfcPlcProtocolError, match="padding"):
        decode_request(_recrc(chunk))


def test_transfer_bounds_accept_maximum_chunk_and_reject_overflow():
    request = SfcPlcRequest(17, 5, 8, OP_CHUNK, transfer_id=9,
                            chunk_offset=4640, chunk_words=(1,) * 128)
    assert decode_request(encode_request(request)) == request
    with pytest.raises(SfcPlcProtocolError, match="4768"):
        SfcPlcRequest(17, 5, 8, OP_CHUNK, transfer_id=9,
                      chunk_offset=4641, chunk_words=(1,) * 128)


@pytest.mark.parametrize(
    "changes",
    [
        {"axis_mask": 0, "timeout_ms": 100},
        {"axis_mask": 8, "timeout_ms": 100},
        {"axis_mask": 1, "timeout_ms": 0},
        {"axis_mask": 1, "timeout_ms": 600_001},
        {"axis_mask": 1, "acceleration": 1, "timeout_ms": 100},
        {"axis_mask": 1, "timeout_ms": 100, "rpm": (1, 1, 0)},
    ],
)
def test_setup_enable_validates_mask_timeout_and_unused_payload(changes):
    with pytest.raises(SfcPlcProtocolError):
        SfcPlcRequest(17, 5, 8, OP_SETUP, setup_operation=SETUP_ENABLE, **changes)


def test_setup_home_offset_uses_signed_high_word_first_targets_and_selected_speeds():
    request = SfcPlcRequest(
        17, 5, 8, OP_SETUP, setup_operation=SETUP_HOME_OFFSET,
        axis_mask=0b101, acceleration=7, timeout_ms=600_000,
        targets=(-2_000_000_000, 0, 123), rpm=(250, 0, 300),
    )

    encoded = encode_request(request)
    assert encoded[24:26] == (0x88CA, 0x6C00)
    assert encoded[28:30] == (0, 123)
    assert decode_request(encoded) == request


def test_run_requires_complete_sha256_and_nonzero_revision_and_round_trips_exact_identity():
    digest = "0123456789abcdef" * 4
    request = SfcPlcRequest(
        17, 5, 8, OP_RUN, run_id=11, expected_source_sha256=digest,
        expected_revision=3, expected_image_crc32=0xA1B2C3D4,
    )
    encoded = encode_request(request)
    decoded = decode_request(encoded)
    assert decoded.expected_source_sha256 == digest
    assert decoded.expected_revision == 3
    assert decoded.expected_image_crc32 == 0xA1B2C3D4
    assert encoded[40:56] == tuple(struct.unpack(">16H", bytes.fromhex(digest)))

    with pytest.raises(SfcPlcProtocolError, match="64 hexadecimal"):
        SfcPlcRequest(17, 5, 8, OP_RUN, run_id=11, expected_source_sha256="abc",
                      expected_revision=3, expected_image_crc32=0)
    with pytest.raises(SfcPlcProtocolError, match="revision"):
        SfcPlcRequest(17, 5, 8, OP_RUN, run_id=11, expected_source_sha256=digest,
                      expected_revision=0, expected_image_crc32=0)
    with pytest.raises(SfcPlcProtocolError, match="all zero"):
        SfcPlcRequest(17, 5, 8, OP_RUN, run_id=11, expected_source_sha256="0" * 64,
                      expected_revision=3, expected_image_crc32=0)


def test_frame_parses_all_identity_fields_and_nibbles_in_low_index_first_order():
    words = _frame()
    _put_u32(words, 6, 23)
    _put_u32(words, 8, 31)
    words[10:13] = [OP_SETUP, 2, 4]
    _put_u32(words, 14, 9)
    words[16:24] = [1, 7, 11, 13, 15, 2, 5, 7]
    _put_u32(words, 24, 19)
    _put_u32(words, 26, 3)
    _put_u32(words, 28, 0x12345678)
    _put_u32(words, 30, 12)
    _put_u32(words, 32, 20)
    _put_u64(words, 34, (17 << 32) | 91)
    _put_u64(words, 38, (17 << 32) | 31)
    words[42:50] = [5, 7, 3, 1, 2, 3, 4, 5]
    _put_u32(words, 50, 100)
    words[52:54] = [0xA55A, 0x0003]
    _put_u32(words, 54, 25)
    _put_u32(words, 56, 81)
    words[64:66] = [4, 3]
    words[66] = 0x4321
    words[81] = 0x5432
    _put_u32(words, 82, 200)
    _put_u32(words, 84, 30)
    _put_u32(words, 86, 44)
    _put_u32(words, 88, 55)
    words[90:92] = [2, 7]
    _put_u32(words, 92, 61)
    _put_u32(words, 94, 2)

    frame = decode_frame(words, expected_boot_id=17)
    assert frame.session_id == 23
    assert frame.acknowledged_request_id == 31
    assert frame.owner_epoch == 9
    assert frame.committed_revision == 3
    assert frame.committed_crc32 == 0x12345678
    assert frame.acquire_challenge == (17 << 32) | 91
    assert frame.acknowledged_challenge == (17 << 32) | 31
    assert frame.transition_states[:4] == (1, 2, 3, 4)
    assert frame.transition_states[-4:] == (2, 3, 4, 5)
    assert frame.observed_stop_id == 61


@pytest.mark.parametrize(
    "mutate,pattern",
    [
        (lambda words: words.__setitem__(2, 3), "generation"),
        (lambda words: words.__setitem__(95, 4), "generation"),
        (lambda words: words.__setitem__(5, 0), "boot"),
        (lambda words: words.__setitem__(13, 3), "arbiter owner"),
        (lambda words: words.__setitem__(16, 6), "chart state"),
        (lambda words: words.__setitem__(17, 32), "index"),
        (lambda words: words.__setitem__(22, 129), "index"),
        (lambda words: words.__setitem__(23, 0x80), "flag"),
        (lambda words: words.__setitem__(66, 0xF), "Transition state"),
    ],
)
def test_frame_rejects_torn_or_out_of_contract_metadata(mutate, pattern):
    words = _frame()
    mutate(words)
    with pytest.raises(SfcPlcProtocolError, match=pattern):
        decode_frame(words)


def test_frame_rejects_a_different_expected_boot_without_tracking_freshness():
    with pytest.raises(SfcPlcProtocolError, match="does not match"):
        decode_frame(_frame(), expected_boot_id=18)


def test_frame_accepts_explicit_unknown_arbiter_owner_sentinel():
    words = _frame()
    words[13] = 0xFFFF
    assert decode_frame(words).arbiter_owner == 0xFFFF


def test_acquisition_response_correlation_requires_boot_request_operation_and_echoed_challenge():
    challenge = (17 << 32) | 91
    request = SfcPlcRequest(17, 0, 8, OP_ACQUIRE, acquire_challenge=challenge)
    words = _frame()
    _put_u32(words, 6, 24)
    _put_u32(words, 8, 8)
    words[10:12] = [OP_ACQUIRE, 1]
    _put_u64(words, 38, challenge)
    frame = decode_frame(words)
    assert frame.matches_acquisition(request)

    wrong_challenge = list(words)
    _put_u64(wrong_challenge, 38, challenge + 1)
    assert not decode_frame(wrong_challenge).matches_acquisition(request)
