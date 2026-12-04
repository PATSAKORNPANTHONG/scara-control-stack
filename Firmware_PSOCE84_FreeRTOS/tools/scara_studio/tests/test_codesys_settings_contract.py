"""Offline source checks for the CODESYS retained-settings v1 candidate."""

import json
import re
import struct
import zlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
CODESYS = ROOT / "Codesys_File"
FIXTURE = ROOT / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"


def _crc32_words(words):
    payload = b"".join(struct.pack(">H", word) for word in words)
    return zlib.crc32(payload) & 0xFFFFFFFF


def _u32(words, high_index):
    return (words[high_index] << 16) | words[high_index + 1]


def _i32(words, high_index):
    value = _u32(words, high_index)
    return value - 0x100000000 if value & 0x80000000 else value


def _text(relative_path):
    return (CODESYS / relative_path).read_text(encoding="utf-8")


def test_shared_fixture_frames_exact_58_word_scope_and_signed_values():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    base = fixture["base_payload_words"]
    candidate = fixture["candidate_payload_words"]
    snapshot = fixture["snapshot_words"]

    assert len(base) == len(candidate) == 58
    assert len(snapshot) == 66
    assert _crc32_words(base) == fixture["base_settings_crc32"] == 105358881
    assert _crc32_words(candidate) == fixture["candidate_settings_crc32"] == 4065359652
    assert _crc32_words(base[:56]) == fixture["base_calibration_crc32"]
    assert _crc32_words(candidate[:56]) == fixture["candidate_calibration_crc32"]
    assert snapshot[:2] == [0, fixture["snapshot_generation"]]
    assert _u32(snapshot, 2) == fixture["boot_id"]
    assert _u32(snapshot, 4) == fixture["base_settings_crc32"]
    assert snapshot[6:64] == base
    assert snapshot[64:] == snapshot[:2]
    assert _i32(candidate, 12) == -54000
    assert _i32(candidate, 28) == -123060
    assert _i32(candidate, 30) == -21000
    assert [_i32(candidate, i) for i in (44, 46, 48)] == [-54001, 197001, 700001]
    assert candidate[16:18] == [0xFFFF, 0xFFFF]
    assert candidate[50:52] == base[50:52]
    assert candidate[56:] == [120, 80]


def test_validator_copies_exact_private_candidate_and_rejects_non_v1_envelopes():
    validator = _text(Path("visual_programming") / "FB_RobotControlRequestValidator.st")

    assert "SettingsCandidateSnapshot : ARRAY[0..57] OF WORD;" in validator
    assert "SettingsCandidateSnapshot[I] := HoldingImage[160 + I];" in validator
    assert "FOR I := UINT#0 TO UINT#57 DO" in validator
    assert "SettingsCandidateCrc32 := NOT Crc;" in validator
    assert "SettingsCandidateCrc32 <> ImageCrc32" in validator
    assert "IF RequestSnapshot[2] = WORD#14 THEN" in validator
    assert "WORD#15, WORD#16: (* COMMIT_SETTINGS / CANCEL_SETTINGS *)" in validator
    assert "TotalImageWords <> UDINT#58" in validator
    assert "RequestSnapshot[26] <> WORD#1" in validator
    assert "ChunkCrc32 <> UDINT#0" in validator
    assert "(UploadId = UDINT#0) OR (RunId <> UDINT#0)" in validator


def test_bridge_uses_private_snapshot_and_correlates_terminal_commit_and_stop():
    bridge = _text(Path("visual_programming") / "FB_RobotVisualRuntimeBridge.st")

    assert "SettingsCandidateSnapshot : ARRAY[0..57] OF WORD;" in bridge
    assert "SettingsLiveSnapshot : ARRAY[0..57] OF WORD;" in bridge
    assert "RequestValidator.SettingsCandidateSnapshot[SettingsIndex]" in bridge
    assert "SettingsBaseCRC32Local <> SettingsLiveCRC32" in bridge
    assert "SettingsSessionIdLocal <> SessionGuard.ActiveSessionId" in bridge
    assert "BootId <> SettingsTransactionBootId" in bridge
    assert "SettingsCandidateSnapshot[50] <> CalibrationVector[50]" in bridge
    assert "SettingsCandidateSnapshot[51] <> CalibrationVector[51]" in bridge
    for reserved_index in (27, 39, 52, 53, 54, 55):
        assert "SettingsCandidateSnapshot[%d] <> WORD#0" % reserved_index in bridge
    assert "SettingsCandidateSnapshot[56] < WORD#1" in bridge
    assert "SettingsCandidateSnapshot[56] > WORD#3000" in bridge
    assert "SettingsCandidateSnapshot[57] > WORD#255" in bridge
    assert "SettingsDintLowWork >= SettingsDintHighWork" in bridge
    compact_bridge = re.sub(r"\s+", " ", bridge)
    assert (
        "SettingsDintWork := DWORD_TO_DINT( SHL(WORD_TO_DWORD(SettingsCandidateSnapshot[28]), 16) OR "
        "WORD_TO_DWORD(SettingsCandidateSnapshot[29])); IF SettingsDintWork = DINT#0 THEN"
    ) in compact_bridge
    assert "VisuSettings" not in bridge
    assert "(SettingsOperationLocal <> WORD#16) AND" in bridge

    assert "ControllerSettingsResultTransactionId = SettingsPrepareTransactionId" in bridge
    assert "ControllerSettingsResultRequestId = SettingsCommitRequestId" in bridge
    assert "SettingsLiveCRC32 = SettingsPreparedCandidateCRC32" in bridge
    assert "SettingsLiveSnapshot[SettingsIndex] <> SettingsCandidateSnapshot[SettingsIndex]" in bridge
    assert "SettingsControllerAppliedLatched := TRUE;" in bridge
    assert "SettingsCommitPending AND SettingsControllerAppliedLatched AND" in bridge
    assert "SettingsFinalized := TRUE;" in bridge
    assert "STOP may replace" in bridge and "public latest-request result" in bridge
    assert "never resend COMMIT for an uncertain outcome" in bridge
    assert "SettingsEchoValid := FALSE;" in bridge
    assert "SettingsEchoTransactionId := UDINT#0;" in bridge

    assert "InputImage[142] := UDINT_TO_WORD(SHR(SettingsEchoTransactionId, 16));" in bridge
    assert "InputImage[143] := UDINT_TO_WORD(SettingsEchoTransactionId);" in bridge
    assert "IF SettingsPrepared AND NOT SettingsApplyIssued THEN" in bridge
    assert "PreservePendingOnLeaseExpiry := SettingsApplyAckMatches," in bridge
    assert "InputImage[11584] := UDINT_TO_WORD(SHR(NextResultGeneration, 16));" in bridge
    assert "InputImage[11590 + SettingsIndex] := SettingsLiveSnapshot[SettingsIndex];" in bridge
    assert "InputImage[11648] := UDINT_TO_WORD(SHR(NextResultGeneration, 16));" in bridge
    assert "SettingsLiveCalibrationCRC32 := NOT SettingsLiveCalibrationCRC32;" in bridge

    stop_start = bridge.index("WORD#11: (* STOP:")
    stop_end = bridge.index("WORD#7, WORD#8, WORD#9", stop_start)
    stop_block = bridge[stop_start:stop_end]
    assert "SettingsFinalized := TRUE;" in stop_block
    assert "SettingsEchoValid := FALSE;" not in stop_block
    assert "SettingsControllerAppliedLatched := FALSE;" not in stop_block
    lease_start = bridge.index("IF SessionGuard.LeaseExpiredPulse THEN")
    lease_end = bridge.index("IF SessionGuard.LatestNonHeartbeatResult", lease_start)
    lease_block = bridge[lease_start:lease_end]
    assert "SettingsFinalized := TRUE;" in lease_block
    assert "SettingsEchoValid := FALSE;" not in lease_block


def test_controller_apply_assigns_only_the_declared_retained_fields():
    controller = _text(Path("FB_SCARA_Controller.st"))
    start = controller.index("IF ExtensionSettingsApplyRequest THEN")
    end = controller.index("IF HomeRequestEdge THEN", start)
    apply = controller[start:end]

    assert "ExtensionSettingsApplyPermit" in apply
    assert "ExtensionSettingsCandidateCRC32" in apply
    assert "(ExtensionSettingsCRC32Local = ExtensionSettingsCandidateCRC32)" in apply
    compact_apply = re.sub(r"\s+", " ", apply)
    assert (
        "(DWORD_TO_DINT( SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[28]), 16) OR "
        "WORD_TO_DWORD(ExtensionSettingsCandidate[29])) <> DINT#0) AND"
    ) in compact_apply
    assert "StateIdle" in apply and "FaultWord <> WORD#0" in apply
    assert "CommandPending" in apply and "HomePhase <> WORD#0" in apply
    assert "StopAll OR StopRequestPending" in apply
    assert "Visu" not in apply
    assert "SynchronizedArrival :=" not in apply
    assert "StepCounts :=" not in apply
    assert "Timeout_ms :=" not in apply
    assert "TargetX_cm :=" not in apply
    assert "ElbowMode :=" not in apply
    assert "SelectedPoint :=" not in apply
    assert "HomeSpeed_RPM[" not in apply

    for field in (
        "Link1_cm :=", "Link2_cm :=", "MotorCountsPerRev :=", "GearJ1 :=", "GearJ2 :=",
        "ZeroJ1_Count :=", "ZeroJ2_Count :=", "J1_CountSign :=", "J2_CountSign :=",
        "J1_Min_deg :=", "J1_Max_deg :=", "J2_Min_deg :=", "J2_Max_deg :=",
        "J2_CompEnabled :=", "J1_CompReference_Count :=", "J2_Compensation_Count :=",
        "Z_Pitch_mm :=", "Z_Gear :=", "Z_Zero_Count :=", "Z_CountSign :=",
        "Z_Min_Count :=", "Z_Max_Count :=", "HomeOffset_Counts[0] :=",
        "HomeOffset_Counts[1] :=", "HomeOffset_Counts[2] :=", "Speed_RPM :=",
        "Acceleration :=",
    ):
        assert field in apply

    field_words = {
        "Link1_cm": (2, 3),
        "Link2_cm": (4, 5),
        "MotorCountsPerRev": (6, 7),
        "GearJ1": (8, 9),
        "GearJ2": (10, 11),
        "ZeroJ1_Count": (12, 13),
        "ZeroJ2_Count": (14, 15),
        "J1_CountSign": (16,),
        "J2_CountSign": (17,),
        "J1_Min_deg": (18, 19),
        "J1_Max_deg": (20, 21),
        "J2_Min_deg": (22, 23),
        "J2_Max_deg": (24, 25),
        "J2_CompEnabled": (26,),
        "J1_CompReference_Count": (28, 29),
        "J2_Compensation_Count": (30, 31),
        "Z_Pitch_mm": (32, 33),
        "Z_Gear": (34, 35),
        "Z_Zero_Count": (36, 37),
        "Z_CountSign": (38,),
        "Z_Min_Count": (40, 41),
        "Z_Max_Count": (42, 43),
        "HomeOffset_Counts[0]": (44, 45),
        "HomeOffset_Counts[1]": (46, 47),
        "HomeOffset_Counts[2]": (48, 49),
        "Speed_RPM": (56,),
        "Acceleration": (57,),
    }
    for field, word_indexes in field_words.items():
        match = re.search(r"\b" + re.escape(field) + r"\s*:=\s*(.*?);", apply, re.DOTALL)
        assert match, field
        assert tuple(
            int(index) for index in re.findall(r"ExtensionSettingsCandidate\[(\d+)\]", match.group(1))
        ) == word_indexes, field

    for field in (
        "ZeroJ1_Count", "ZeroJ2_Count", "J1_Min_deg", "J1_Max_deg", "J2_Min_deg",
        "J2_Max_deg", "J1_CompReference_Count", "J2_Compensation_Count", "Z_Zero_Count",
        "Z_Min_Count", "Z_Max_Count", "HomeOffset_Counts[0]", "HomeOffset_Counts[1]",
        "HomeOffset_Counts[2]",
    ):
        match = re.search(r"\b" + re.escape(field) + r"\s*:=\s*(.*?);", apply, re.DOTALL)
        assert "DWORD_TO_DINT" in match.group(1), field
    for field in ("J1_CountSign", "J2_CountSign", "Z_CountSign"):
        match = re.search(r"\b" + re.escape(field) + r"\s*:=\s*(.*?);", apply, re.DOTALL)
        assert "WORD_TO_SINT" in match.group(1), field


def test_v56_builder_uses_full_snapshot_and_keeps_settings_and_motion_gates_closed():
    builder = (CODESYS / "codesys_create_visual_runtime_v56.py").read_text(encoding="utf-8")
    launcher = (CODESYS / "codesys_run_visual_runtime_v56_guarded.ps1").read_text(encoding="utf-8")
    bridge = _text(Path("visual_programming") / "FB_RobotVisualRuntimeBridge.st")
    journal = _text(Path("visual_programming") / "FB_RobotRuntimeEventJournal.st")
    snapshot = _text(Path("visual_programming") / "FB_RobotRuntimeSnapshotPublisher.st")
    operation_enum = _text(Path("visual_programming") / "protocol_enums" / "DUT_RobotOperation.st")

    assert "v55_event_journal_postverify_device.native" in builder
    assert "PSOC_E84_SCARA_Codesys_Integrated_v56_RetainedSettings.project" in builder
    assert "v56_retained_settings_postverify_device.native" in builder
    assert "INPUT_WORDS = 11650" in builder
    assert "OLD_PLC_INPUT_DECL = \"    VisualExtensionInput : ARRAY[0..11583] OF WORD;\"" in builder
    assert "NEW_PLC_INPUT_DECL = \"    VisualExtensionInput : ARRAY[0..11649] OF WORD;\"" in builder
    assert "uiInputDataSize := UINT#11650" in builder
    assert '"FB_RobotRuntimeEventJournal"' in builder
    assert '"FB_RobotRuntimeSnapshotPublisher"' in builder
    assert "OPERATION_ENUM_NAME = \"DUT_RobotOperation\"" in builder
    assert "operation_enum.textual_declaration.replace(operation_enum_source)" in builder
    assert "InputImage : ARRAY[0..11649] OF WORD" in journal
    assert "InputImage : ARRAY[0..11649] OF WORD" in snapshot
    for member in (
        "PREPARE_SETTINGS := 14,", "COMMIT_SETTINGS := 15,", "CANCEL_SETTINGS := 16",
    ):
        assert member in operation_enum
    assert "uiOutputDataSize := UINT#376" in builder
    assert "wPort := WORD#1503" in builder
    assert "SettingsCapabilityCommissioned := FALSE," in builder
    assert "Offline v56 build/reopen only. No PLC login, download, Modbus, or actuation." in launcher
    assert "CODESYS IDE already running; no process was stopped" in launcher
    assert "V56_GUARDED_OFFLINE_BUILD_PASS" in launcher
    assert "SettingsCapabilityCommissioned : BOOL := FALSE;" in bridge
    assert "Capabilities := WORD#16#0040" in bridge
    assert "Enable := FALSE," in bridge
    assert "Dispatch := FALSE," in bridge
