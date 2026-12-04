from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from scara_studio.modbus import ModbusTcpClient, ModbusTcpError
from scara_studio.parameters import SettingsSnapshot
from scara_studio.protocol import (
    CAP_RETAINED_SETTINGS,
    SETTINGS_INPUT_OFFSET,
    SETTINGS_SNAPSHOT_WORDS,
    crc32_words,
    split_u32,
)
from scara_studio.ui.controller_parameters import settings_apply_blocker

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = (
    ROOT
    / "docs"
    / "scara_visual_programming"
    / "implementation"
    / "fixtures"
    / "retained_settings_v1.json"
)


@pytest.fixture(scope="module")
def fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _settings_words(payload, *, boot_id=0, generation=42):
    payload = tuple(payload)
    marker = split_u32(generation)
    return (
        *marker,
        *split_u32(boot_id),
        *split_u32(crc32_words(payload)),
        *payload,
        *marker,
    )


def _zero_boot_words(words):
    result = list(words)
    result[2:4] = (0, 0)
    return tuple(result)


def test_prototype_decoder_requires_explicit_mode_and_keeps_snapshot_read_only(fixture):
    words = _zero_boot_words(fixture["snapshot_words"])

    with pytest.raises(ValueError, match="nonzero PLC boot ID"):
        SettingsSnapshot.from_words(words)

    snapshot = SettingsSnapshot.from_words(
        words,
        received_monotonic_s=123.5,
        prototype_read_only=True,
    )
    assert snapshot.prototype_read_only is True
    assert snapshot.boot_id == 0
    assert snapshot.received_monotonic_s == 123.5
    assert snapshot.parameters.to_words() == tuple(fixture["base_payload_words"])
    assert snapshot.read_identity is None
    assert not snapshot.is_control_runtime_coherent
    assert not snapshot.matches_live_identity(SimpleNamespace(boot_id=0), SimpleNamespace(boot_id=0))
    assert snapshot.to_snapshot_words() == words

    with pytest.raises(ValueError, match="zero PLC boot ID"):
        SettingsSnapshot.from_words(
            fixture["snapshot_words"],
            prototype_read_only=True,
        )
    with pytest.raises(ValueError, match="cannot include control/runtime identity"):
        SettingsSnapshot.from_words(
            words,
            prototype_read_only=True,
            control_generation=44,
        )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("bad_crc", "CRC mismatch"),
        ("torn_generation", "markers mismatch"),
        ("odd_generation", "odd/in progress"),
        ("invalid_speed", "speed_rpm"),
    ],
)
def test_prototype_decoder_retains_crc_generation_and_value_validation(
    fixture, mutation, message
):
    if mutation == "invalid_speed":
        payload = list(fixture["base_payload_words"])
        payload[56] = 0
        words = list(_settings_words(payload))
    else:
        words = list(_zero_boot_words(fixture["snapshot_words"]))

    if mutation == "bad_crc":
        words[4] ^= 1
    elif mutation == "torn_generation":
        words[65] += 2
    elif mutation == "odd_generation":
        words[:2] = split_u32(43)
        words[64:66] = split_u32(43)

    with pytest.raises(ValueError, match=message):
        SettingsSnapshot.from_words(words, prototype_read_only=True)


class _SettingsReader(ModbusTcpClient):
    def __init__(
        self,
        *,
        fixture,
        raw,
        before_capabilities=0,
        before_boot_id=0,
        after_capabilities=0,
        after_boot_id=0,
        runtime_boot_id=0,
    ):
        super().__init__(clock=lambda: 123.5)
        calibration_crc = fixture["base_calibration_crc32"]
        self.controls = [
            self._control(before_capabilities, before_boot_id, calibration_crc, 44),
            self._control(after_capabilities, after_boot_id, calibration_crc, 48),
        ]
        self.control_index = 0
        self.runtime = SimpleNamespace(
            generation=46,
            boot_id=runtime_boot_id,
            session_id=0,
            program_revision=0,
            image_crc32=0,
            calibration_fingerprint=calibration_crc,
            tool_fingerprint=0,
        )
        self.raw = tuple(raw)
        self.reads = []

    @staticmethod
    def _control(capabilities, boot_id, calibration_crc, generation):
        return SimpleNamespace(
            capabilities=capabilities,
            snapshot_generation=generation,
            boot_id=boot_id,
            session_id=0,
            latest_nonheartbeat_request_id=0,
            result=0,
            reason=0,
            staging_upload_id=0,
            next_chunk_index=0,
            received_words=0,
            active_revision=0,
            active_crc32=0,
            calibration_fingerprint=calibration_crc,
            tool_fingerprint=0,
            command_owner=0,
            heartbeat_token=0,
            upload_state=0,
        )

    def read_control_result(self):
        result = self.controls[min(self.control_index, 1)]
        self.control_index += 1
        return result

    def read_runtime_snapshot(self):
        return self.runtime

    def read_input_registers(self, offset, count):
        self.reads.append((offset, count))
        assert (offset, count) == (SETTINGS_INPUT_OFFSET, SETTINGS_SNAPSHOT_WORDS)
        return self.raw


def test_modbus_accepts_prototype_only_with_both_zero_control_brackets_and_runtime_boot(
    fixture,
):
    reader = _SettingsReader(
        fixture=fixture,
        raw=_zero_boot_words(fixture["snapshot_words"]),
    )

    snapshot = reader.read_settings_snapshot()

    assert snapshot.prototype_read_only
    assert snapshot.received_monotonic_s == 123.5
    assert snapshot.read_identity is None
    assert not snapshot.is_control_runtime_coherent
    assert reader.reads == [(SETTINGS_INPUT_OFFSET, SETTINGS_SNAPSHOT_WORDS)]


@pytest.mark.parametrize(
    ("before_capabilities", "before_boot_id", "after_capabilities", "after_boot_id", "runtime_boot_id"),
    [
        (0, 0, CAP_RETAINED_SETTINGS, 0, 0),
        (0, 0, 0, 1, 0),
        (0, 0, 0, 0, 1),
    ],
)
def test_modbus_rejects_mixed_prototype_boot_or_capability_windows(
    fixture,
    before_capabilities,
    before_boot_id,
    after_capabilities,
    after_boot_id,
    runtime_boot_id,
):
    reader = _SettingsReader(
        fixture=fixture,
        raw=_zero_boot_words(fixture["snapshot_words"]),
        before_capabilities=before_capabilities,
        before_boot_id=before_boot_id,
        after_capabilities=after_capabilities,
        after_boot_id=after_boot_id,
        runtime_boot_id=runtime_boot_id,
    )

    with pytest.raises(ValueError, match="nonzero PLC boot ID"):
        reader.read_settings_snapshot()


def test_modbus_reports_unpublished_zero_crc_and_payload_without_defaulting(fixture):
    reader = _SettingsReader(fixture=fixture, raw=(0,) * SETTINGS_SNAPSHOT_WORDS)

    with pytest.raises(
        ModbusTcpError,
        match="Prototype parameter data is not published by the PLC",
    ):
        reader.read_settings_snapshot()


def test_commissioned_modbus_settings_path_still_builds_live_identity(fixture):
    reader = _SettingsReader(
        fixture=fixture,
        raw=fixture["snapshot_words"],
        before_capabilities=CAP_RETAINED_SETTINGS,
        before_boot_id=fixture["boot_id"],
        after_capabilities=CAP_RETAINED_SETTINGS,
        after_boot_id=fixture["boot_id"],
        runtime_boot_id=fixture["boot_id"],
    )

    snapshot = reader.read_settings_snapshot()

    assert not snapshot.prototype_read_only
    assert snapshot.is_control_runtime_coherent
    assert snapshot.read_identity is not None
    assert snapshot.matches_live_identity(reader.controls[0], reader.runtime)


def test_prototype_snapshot_cannot_open_the_settings_apply_gate(fixture):
    now = 123.5
    snapshot = SettingsSnapshot.from_words(
        _zero_boot_words(fixture["snapshot_words"]),
        received_monotonic_s=now,
        prototype_read_only=True,
    )
    calibration_crc = fixture["base_calibration_crc32"]
    control = SimpleNamespace(
        capabilities=CAP_RETAINED_SETTINGS,
        snapshot_generation=44,
        boot_id=0,
        session_id=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=calibration_crc,
        tool_fingerprint=0,
        command_owner=0,
        lease_remaining_ms=0,
        upload_state=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        result=0,
    )
    runtime = SimpleNamespace(
        generation=46,
        boot_id=0,
        session_id=0,
        program_revision=0,
        image_crc32=0,
        calibration_fingerprint=calibration_crc,
        tool_fingerprint=0,
    )
    status = SimpleNamespace(
        control=control,
        runtime=runtime,
        received_monotonic_s=now,
        snapshot_age_ms=lambda _now: 0,
    )
    legacy = SimpleNamespace(received_monotonic_s=now)

    assert settings_apply_blocker(status, snapshot, legacy, now) == "settings.gate.prototype_read_only"
