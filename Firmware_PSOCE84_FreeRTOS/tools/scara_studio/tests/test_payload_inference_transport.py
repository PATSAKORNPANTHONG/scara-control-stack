from __future__ import annotations

import struct
from dataclasses import replace

import pytest

from scara_studio.payload_inference import decode_payload_inference_words
from scara_studio.payload_tag import (
    PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG,
    PAYLOAD_TAG_INFERENCE_FLAG,
    encode_payload_tag,
)
from scara_studio.psoc_direct import (
    DIRECT_INPUT_WORDS,
    PAYLOAD_INFERENCE_CAPABILITY,
    PAYLOAD_INFERENCE_RESULT_IR,
    PAYLOAD_INFERENCE_RESULT_WORDS,
    DirectPsocAsyncService,
    DirectPsocSafetyError,
    DirectPsocSnapshot,
    MOTION_IDLE,
)


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _put_i32(words: list[int], offset: int, value: int) -> None:
    _put_u32(words, offset, value & 0xFFFF_FFFF)


def _result_words(
    *,
    state=3,
    mass_mg=-12345,
    generation=8,
    model_version=1,
    sample_count=150,
) -> tuple[int, ...]:
    words = [0] * PAYLOAD_INFERENCE_RESULT_WORDS
    words[0:8] = (0x504C, 1, state, 0, model_version, sample_count, 17, 42)
    _put_u32(words, 8, 0x10203040)
    _put_u32(words, 10, 0x50607080)
    _put_u32(words, 12, 0x90ABCDEF)
    _put_i32(words, 14, mass_mg)
    _put_u32(words, 16, 1001)
    _put_u32(words, 18, 1150)
    _put_u32(words, 20, 0x01020304)
    _put_u32(words, 22, 123456)
    _put_u32(words, 24, generation)
    return tuple(words)


def test_result_decoder_uses_high_word_first_signed_mg_and_only_valid_exposes_grams():
    result = decode_payload_inference_words(_result_words())

    assert result is not None
    assert result.valid
    assert result.mass_mg == -12345
    assert result.mass_g == -12.345
    assert (result.producer_boot, result.session_id, result.trial_id) == (
        0x10203040, 0x50607080, 0x90ABCDEF
    )
    assert (result.first_sequence, result.last_sequence) == (1001, 1150)
    assert result.generation == 8


@pytest.mark.parametrize(("model_version", "sample_count"), ((1, 150), (2, 75), (3, 55)))
def test_result_decoder_accepts_supported_model_version_and_window_pairs(
    model_version: int, sample_count: int
):
    result = decode_payload_inference_words(
        _result_words(model_version=model_version, sample_count=sample_count)
    )

    assert result is not None
    assert result.valid
    assert result.model_version == model_version
    assert result.sample_count == sample_count
    assert result.mass_g == -12.345


@pytest.mark.parametrize(("model_version", "sample_count"), ((1, 75), (2, 150), (3, 75)))
def test_result_decoder_rejects_valid_result_with_mismatched_model_window(
    model_version: int, sample_count: int
):
    assert decode_payload_inference_words(
        _result_words(model_version=model_version, sample_count=sample_count)
    ) is None


@pytest.mark.parametrize("state", (3, 4, 5))
def test_result_decoder_rejects_unknown_model_versions_even_for_nonvalid_states(state):
    assert decode_payload_inference_words(
        _result_words(state=state, model_version=4, sample_count=55)
    ) is None


@pytest.mark.parametrize(
    "mutation",
    (
        lambda words: words.__setitem__(0, 0),
        lambda words: words.__setitem__(1, 2),
        lambda words: words.__setitem__(5, 149),
        lambda words: words.__setitem__(6, 0),
        lambda words: words.__setitem__(7, 0),
        lambda words: _put_u32(words, 8, 0),
        lambda words: _put_u32(words, 10, 0),
        lambda words: _put_u32(words, 12, 0),
        lambda words: _put_u32(words, 24, 7),
        lambda words: words.__setitem__(26, 1),
    ),
    ids=("magic", "schema", "count", "revision", "motion-sequence", "boot", "session", "trial", "odd-generation", "reserved"),
)
def test_result_decoder_rejects_malformed_schema_count_identity_generation_or_reserved(mutation):
    words = list(_result_words())
    mutation(words)

    assert decode_payload_inference_words(tuple(words)) is None


def test_nonterminal_or_error_state_never_exposes_a_numeric_mass():
    for state in (0, 1, 2, 4, 5):
        result = decode_payload_inference_words(_result_words(state=state))
        assert result is not None
        assert not result.valid
        assert result.mass_g is None


def test_inference_tag_sets_capture_and_inference_bits_with_unknown_zero_mass():
    words = encode_payload_tag(
        "picking",
        revision=9,
        session_id=0x10203040,
        trial_id=7,
        mass_g=None,
        mass_known=False,
        capture_move_z=True,
        payload_inference=True,
    )

    assert words[7] == PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG | PAYLOAD_TAG_INFERENCE_FLAG
    assert words[8:10] == (0, 0)


def _main_words(*, capability: bool) -> tuple[int, ...]:
    words = [0] * DIRECT_INPUT_WORDS
    words[80] = 8
    words[81] = PAYLOAD_INFERENCE_CAPABILITY if capability else 0
    words[97] = MOTION_IDLE
    words[99] = 0x0007
    words[91:94] = (20, 20, 20)
    words[120] = 35
    return tuple(words)


def _fc04_response(words: tuple[int, ...]) -> bytes:
    data = struct.pack(f">{len(words)}H", *words)
    return bytes((4, len(data))) + data


def _fc03_response(words=(0, 0, 0, 0)) -> bytes:
    data = struct.pack(f">{len(words)}H", *words)
    return bytes((3, len(data))) + data


class _Client:
    connected = True
    connection_generation = 1
    timeout_s = 1.0


def _poll_until_extension(service: DirectPsocAsyncService, *, capability: bool):
    flow = service._poll_monitor()
    request = next(flow)
    assert request.pdu == struct.pack(">BHH", 4, 0, DIRECT_INPUT_WORDS)
    request = flow.send((_fc04_response(_main_words(capability=capability)), 10.0, 10.0))
    assert request.pdu == struct.pack(">BHH", 3, 0, 4)
    try:
        request = flow.send((_fc03_response(), 10.0, 10.0))
    except StopIteration as stopped:
        return flow, None, stopped.value
    return flow, request, None


def test_legacy_firmware_gets_no_optional_result_read():
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    _flow, request, snapshot = _poll_until_extension(service, capability=False)

    assert request is None
    assert snapshot.payload_inference is None


def test_capable_firmware_reads_extension_separately_at_appended_offsets():
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    flow, request, _snapshot = _poll_until_extension(service, capability=True)

    assert request.pdu == struct.pack(
        ">BHH", 4, PAYLOAD_INFERENCE_RESULT_IR, PAYLOAD_INFERENCE_RESULT_WORDS
    )
    assert request.timeout_s is not None and 0 < request.timeout_s <= 1.0
    with pytest.raises(StopIteration) as stopped:
        flow.send((_fc04_response(_result_words()), 10.0, 10.0))
    snapshot = stopped.value.value
    assert snapshot.payload_inference is not None
    assert snapshot.payload_inference.valid


def test_snapshot_capability_requires_advertised_ir81_bit_eight():
    supported = DirectPsocSnapshot(_main_words(capability=True), (0, 0, 0, 0), 10.0)
    legacy = DirectPsocSnapshot(_main_words(capability=False), (0, 0, 0, 0), 10.0)

    assert supported.payload_inference_supported
    assert not legacy.payload_inference_supported


def test_new_inference_tag_clears_cached_result_immediately():
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    result = decode_payload_inference_words(_result_words())
    service.snapshot = replace(
        DirectPsocSnapshot(_main_words(capability=True), (0, 0, 0, 0), 10.0),
        payload_inference=result,
    )
    service._payload_inference_visible = result
    service._payload_inference_last_generation = result.generation
    service._payload_inference_producer_boot = result.producer_boot
    tag = encode_payload_tag(
        "picking",
        revision=18,
        session_id=0x50607080,
        trial_id=20,
        mass_g=None,
        mass_known=False,
        capture_move_z=True,
        payload_inference=True,
    )

    assert service.queue_action("write_payload_tag", tag, token="inference-tag")

    assert service.snapshot.payload_inference is None
    assert service.drain_events()[-1] == ("snapshot", service.snapshot)


def test_inference_tag_on_firmware_without_capability_is_rejected_before_write():
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    service.snapshot = DirectPsocSnapshot(
        _main_words(capability=False), (0, 0, 0, 0), 10.0
    )
    tag = encode_payload_tag(
        "picking",
        revision=1,
        session_id=1,
        trial_id=1,
        mass_g=None,
        mass_known=False,
        capture_move_z=True,
        payload_inference=True,
    )
    flow = service._write_payload_tag_async(tag)

    with pytest.raises(DirectPsocSafetyError, match="IR81 capability"):
        next(flow)


def test_repeat_generation_is_rate_limited_to_250ms():
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    service._payload_inference_last_read_s = 9.9
    flow, request, snapshot = _poll_until_extension(service, capability=True)

    assert request is None
    assert snapshot.payload_inference is None


def test_armed_extension_read_reserves_next_safety_read_and_keepalive_budget():
    service = DirectPsocAsyncService(_Client(), clock=lambda: 10.0)
    service._armed = True
    service._last_heartbeat_s = 9.99
    service._last_armed_safety_read_ms = 100.0
    service._heartbeat_response_budget_ms = 100.0
    supported_snapshot = DirectPsocSnapshot(
        _main_words(capability=True), (0, 0, 0, 0), 10.0
    )

    timeout = service._payload_inference_read_timeout(supported_snapshot, 10.0)

    assert timeout is not None
    assert 0 < timeout <= 0.29
    service._last_heartbeat_s = 9.7
    assert service._payload_inference_read_timeout(supported_snapshot, 10.0) is None
