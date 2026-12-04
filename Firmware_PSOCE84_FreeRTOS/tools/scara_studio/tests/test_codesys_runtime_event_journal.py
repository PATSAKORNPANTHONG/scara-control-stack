from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]
VISUAL_PROGRAMMING = PROJECT_ROOT / "Codesys_File" / "visual_programming"
JOURNAL_SOURCE = VISUAL_PROGRAMMING / "FB_RobotRuntimeEventJournal.st"
BRIDGE_SOURCE = VISUAL_PROGRAMMING / "FB_RobotVisualRuntimeBridge.st"
SNAPSHOT_SOURCE = VISUAL_PROGRAMMING / "FB_RobotRuntimeSnapshotPublisher.st"
V55_BUILDER_SOURCE = PROJECT_ROOT / "Codesys_File" / "codesys_create_visual_runtime_v55.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_codesys_images_include_the_full_read_only_event_journal():
    journal = _read(JOURNAL_SOURCE)
    bridge = _read(BRIDGE_SOURCE)
    snapshot = _read(SNAPSHOT_SOURCE)

    assert "FUNCTION_BLOCK FB_RobotRuntimeEventJournal" in journal
    assert "InputImage : ARRAY[0..11649] OF WORD" in journal
    assert "InputImage : ARRAY[0..11649] OF WORD" in bridge
    assert "InputImage : ARRAY[0..11649] OF WORD" in snapshot
    assert "CandidateEvents : ARRAY[0..5, 0..17] OF WORD" in journal
    assert "FOR IdentitySlot := UINT#0 TO UINT#511 DO" in journal
    assert "UINT#320 + (SlotIndex * UINT#22)" in journal
    assert "(EventSequence - UDINT#1) MOD UDINT#512" in journal
    assert "HoldingImage" not in journal


def test_header_uses_frozen_fields_and_end_then_start_seqlock_publication():
    journal = _read(JOURNAL_SOURCE)

    for expected in (
        "InputImage[226] := WORD#16#4556",
        "InputImage[227] := WORD#1",
        "InputImage[230] := UDINT_TO_WORD(SHR(CurrentBootId, 16))",
        "InputImage[232] := UDINT_TO_WORD(SHR(CurrentSessionId, 16))",
        "InputImage[234] := UDINT_TO_WORD(SHR(OldestEventSequence, 16))",
        "InputImage[236] := UDINT_TO_WORD(SHR(NextEventSequence, 16))",
        "InputImage[238] := UDINT_TO_WORD(SHR(TotalOverwrites, 16))",
        "InputImage[240] := WORD#512",
        "InputImage[241] := EventFlags",
        "FOR HeaderIndex := UINT#244 TO UINT#249 DO",
        "InputImage[242] := UDINT_TO_WORD(SHR(NextHeaderGeneration, 16))",
        "InputImage[228] := UDINT_TO_WORD(SHR(NextHeaderGeneration, 16))",
    ):
        assert expected in journal

    odd_end = journal.rfind(
        "InputImage[242] := UDINT_TO_WORD(SHR(InProgressHeaderGeneration, 16))"
    )
    odd_start = journal.rfind(
        "InputImage[228] := UDINT_TO_WORD(SHR(InProgressHeaderGeneration, 16))"
    )
    even_end = journal.rfind(
        "InputImage[242] := UDINT_TO_WORD(SHR(NextHeaderGeneration, 16))"
    )
    even_start = journal.rfind(
        "InputImage[228] := UDINT_TO_WORD(SHR(NextHeaderGeneration, 16))"
    )
    assert 0 <= odd_end < odd_start < even_end < even_start
    assert "HeaderGenerationExhausted := TRUE" in journal
    assert "NextHeaderGeneration := UDINT#16#FFFFFFFE" in journal


def test_record_markers_bracket_the_immutable_payload_and_all_event_kinds_exist():
    journal = _read(JOURNAL_SOURCE)

    for event_kind in range(1, 7):
        assert f"EventKind := WORD#{event_kind}" in journal

    payload = journal.index(
        "InputImage[RecordBase + UINT#2 + CandidateField] :="
    )
    end_hi = journal.index(
        "InputImage[RecordBase + UINT#20] := UDINT_TO_WORD(SHR(EventSequence, 16))"
    )
    end_lo = journal.index(
        "InputImage[RecordBase + UINT#21] := UDINT_TO_WORD(EventSequence)"
    )
    start_hi = journal.index(
        "InputImage[RecordBase] := UDINT_TO_WORD(SHR(EventSequence, 16))"
    )
    start_lo = journal.index(
        "InputImage[RecordBase + UINT#1] := UDINT_TO_WORD(EventSequence)"
    )
    assert payload < end_hi < end_lo < start_hi < start_lo
    assert "CandidateEvents[CandidateIndex, CandidateField] := WORD#0" in journal
    assert "CandidateEvents[CandidateCount, 11]" not in journal
    assert "EventActionResult := WORD#0" in journal
    assert "EventPC := WORD#16#FFFF" in journal
    assert "(CompletedActionId = CurrentActionId)" in journal
    assert "WORD_TO_UINT(CurrentPC) < CurrentInstructionCount" in journal
    assert "WORD_TO_UINT(CompletedPC) < CurrentInstructionCount" in journal


def test_boot_zero_header_remains_recognizable_but_cannot_append_records():
    journal = _read(JOURNAL_SOURCE)

    assert "CurrentBootId := SHL(WORD_TO_UDINT(RuntimeSource[4]), 16)" in journal
    assert "InputImage[230] := UDINT_TO_WORD(SHR(CurrentBootId, 16))" in journal
    assert "CanAppend := (CurrentBootId <> UDINT#0)" in journal
    assert "InputImage[226] := WORD#16#4556" in journal
    assert "InputImage[228] := UDINT_TO_WORD(SHR(NextHeaderGeneration, 16))" in journal
    assert "InputImage[229] := UDINT_TO_WORD(NextHeaderGeneration)" in journal


def test_bridge_invokes_journal_after_forming_runtime_image_and_keeps_gates_closed():
    bridge = _read(BRIDGE_SOURCE)

    runtime_ready = bridge.index("RuntimeSource[59] := DISampleAgeMs;")
    journal_call = bridge.index("EventJournal(")
    snapshot_call = bridge.index("SnapshotPublisher(")
    assert runtime_ready < journal_call < snapshot_call
    assert "CompletedAction := RuntimeCompletedAction" in bridge
    assert "Capabilities := WORD#0" in bridge
    assert "PrerequisitesOK := FALSE" in bridge
    assert "StartRequest := FALSE" in bridge
    assert "Enable := FALSE" in bridge
    assert "Dispatch := FALSE" in bridge


def test_v55_builder_source_contract_preserves_and_verifies_the_read_only_endpoint():
    builder = _read(V55_BUILDER_SOURCE)

    assert 'SOURCE = os.path.join(BASE, "visual_programming", "v54_retry4_postverify_device.native")' in builder
    assert "INPUT_WORDS = 11584" in builder
    assert "HOLDING_WORDS = 376" in builder
    assert 'OLD_PLC_INPUT_DECL = "    VisualExtensionInput : ARRAY[0..319] OF WORD;"' in builder
    assert 'NEW_PLC_INPUT_DECL = "    VisualExtensionInput : ARRAY[0..11583] OF WORD;"' in builder
    assert 'OLD_SERVER_SIZE = "    uiInputDataSize := UINT#320,"' in builder
    assert 'NEW_SERVER_SIZE = "    uiInputDataSize := UINT#11584,"' in builder

    for preserved_endpoint_contract in (
        '"VisualExtensionHolding : ARRAY[0..375] OF WORD;"',
        '"uiOutputDataSize := UINT#376,"',
        '"wPort := WORD#1503,"',
    ):
        assert preserved_endpoint_contract in builder

    for closed_gate in (
        '"Capabilities := WORD#0;"',
        '"Enable := FALSE,"',
        '"Dispatch := FALSE,"',
    ):
        assert closed_gate in builder

    assert "PLC_PRG has no separate ExtensionCapabilities field" in builder
    assert "check_closed_gates(project, bridge_impl)" in builder
    assert 'verify(project, sources, "PRE_BUILD", lines)' in builder
    assert 'verify(project, sources, "REOPEN", lines)' in builder
    assert 'def verify(project, sources, label, lines):' in builder
    assert "validate_plc(declaration, implementation)" in builder
    assert "if actual_declaration != expected_declaration:" in builder
    assert "if actual_implementation != expected_implementation.strip():" in builder
    assert 'lines.append(label + "_JOURNAL_SOURCE_SIZE_MAP_AND_CLOSED_GATES_PASS")' in builder
    assert 'project.export_native([unique(project, "Device")], NATIVE, recursive=True)' in builder
    assert "if not os.path.isfile(NATIVE) or os.path.getsize(NATIVE) == 0:" in builder
    assert "if token.strip() not in native_source:" in builder
    assert "if NEW_PLC_INPUT_DECL not in native_source or NEW_SERVER_SIZE not in native_source:" in builder

    refuse_overwrite = builder.index("if os.path.exists(path):")
    refuse_open_primary = builder.index("if projects.primary is not None:")
    create_candidate = builder.index("project = projects.create(OUTPUT, primary=True)")
    assert refuse_overwrite < refuse_open_primary < create_candidate
    assert '"Unexpected open primary project; refusing to close user work"' in builder


def test_v55_builder_initializes_one_recognizable_empty_header_before_server_start():
    builder = _read(V55_BUILDER_SOURCE)
    initializer = builder.split('STARTUP_JOURNAL_INIT = """', 1)[1].split('"""', 1)[0]

    expected_header_words = {
        226: "WORD#16#4556",
        227: "WORD#1",
        228: "WORD#0",
        229: "WORD#2",
        230: "WORD#0",
        231: "WORD#0",
        232: "WORD#0",
        233: "WORD#0",
        234: "WORD#0",
        235: "WORD#1",
        236: "WORD#0",
        237: "WORD#1",
        238: "WORD#0",
        239: "WORD#0",
        240: "WORD#512",
        241: "WORD#0",
        242: "WORD#0",
        243: "WORD#2",
        244: "WORD#0",
        245: "WORD#0",
        246: "WORD#0",
        247: "WORD#0",
        248: "WORD#0",
        249: "WORD#0",
    }
    assert initializer.count("VisualExtensionInput[") == len(expected_header_words)
    for offset, value in expected_header_words.items():
        assert f"VisualExtensionInput[{offset}] := {value};" in initializer

    assert "IF NOT VisualExtensionJournalInitialized THEN" in initializer
    assert initializer.count("IF NOT VisualExtensionJournalInitialized THEN") == 1
    assert "VisualExtensionJournalInitialized := TRUE;" in initializer
    assert initializer.index("VisualExtensionInput[249]") < initializer.index(
        "VisualExtensionJournalInitialized := TRUE;"
    )
    assert 'JOURNAL_INITIALIZED_DECL = "    VisualExtensionJournalInitialized : BOOL := FALSE;"' in builder

    patch_logic = builder.split("def patch_plc(", 1)[1].split("def validate_plc(", 1)[0]
    assert (
        "implementation.replace(\n"
        "        OLD_SERVER_CALL,\n"
        "        STARTUP_JOURNAL_INIT + OLD_SERVER_CALL,\n"
        "        1,\n"
        "    )"
    ) in patch_logic

    validation = builder.split("def validate_plc(", 1)[1].split("def check_legacy_device_map(", 1)[0]
    assert "declaration.count(JOURNAL_INITIALIZED_DECL) != 1" in validation
    assert "implementation.count(STARTUP_JOURNAL_INIT.strip()) != 1" in validation
    assert "implementation.index(STARTUP_JOURNAL_INIT.strip()) > implementation.index(OLD_SERVER_CALL)" in validation


def test_done_event_accepts_end_row_while_last_user_completion_identity_is_retained():
    journal = _read(JOURNAL_SOURCE)
    end_predicate = journal.split("(* The synthetic END row", 1)[1].split("THEN", 1)[0]

    assert "(CurrentSourceOrdinal = UDINT#0)" in end_predicate
    assert "(CurrentOccurrenceOrdinal = UDINT#0)" in end_predicate
    assert "CompletedSourceOrdinal" not in end_predicate
    assert "CompletedOccurrenceOrdinal" not in end_predicate

    # At END, LastCompletedPC advances to the END row but the completed-user
    # source latch remains populated; the current identity is the END row's 0/0.
    completed_source_ordinal = 12
    completed_occurrence_ordinal = 3
    current_source_ordinal = 0
    current_occurrence_ordinal = 0
    program_state = 6
    run_id = previous_run_id = 9
    previous_program_state = 2
    last_program_done_run_id = 0
    completed_pc = current_pc = 8
    instruction_count = 9
    last_action_result = 1

    emits_program_done = (
        program_state == 6
        and run_id != 0
        and (previous_program_state != 6 or previous_run_id != run_id)
        and run_id != last_program_done_run_id
        and completed_pc < instruction_count
        and completed_pc == current_pc
        and last_action_result == 1
        and current_source_ordinal == 0
        and current_occurrence_ordinal == 0
    )

    assert completed_source_ordinal != 0
    assert completed_occurrence_ordinal != 0
    assert emits_program_done
