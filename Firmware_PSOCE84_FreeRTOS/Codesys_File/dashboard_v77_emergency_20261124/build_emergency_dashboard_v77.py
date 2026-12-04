# -*- coding: utf-8 -*-
"""Create an isolated read-only v77 emergency-status OPC UA candidate."""

import hashlib
import io
import os
import sys
import traceback

from scriptengine import SymbolAccess, VersionUpdateFlags


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))
BASELINE_DIR = os.path.join(APP_ROOT, "Codesys_File", "dashboard_v76")
SOURCE_PROJECT = os.path.join(
    BASELINE_DIR, "PSOC_E84_SCARA_v76_StudioPayloadDecision_candidate.project")
SOURCE_REPORT = os.path.join(
    BASELINE_DIR, "v76_studio_payload_decision_attempt3_build_report.txt")
SOURCE_NATIVE_REFERENCE = os.path.join(
    BASELINE_DIR, "v76_studio_payload_decision_postverify_device.native")
SOURCE_NATIVE = os.path.join(SCRIPT_DIR, "v77_emergency_source_device.native")
OUTPUT_PROJECT = os.path.join(
    SCRIPT_DIR, "PSOC_E84_SCARA_v77_EmergencyDashboard_candidate.project")
OUTPUT_NATIVE = os.path.join(
    SCRIPT_DIR, "v77_emergency_postverify_device.native")
BUILD_REPORT = os.path.join(
    SCRIPT_DIR, "v77_emergency_build_report.txt")
GVL_SOURCE = os.path.join(SCRIPT_DIR, "GVL_SCARA_EMERGENCY.st")
SOURCE_DIR = os.path.join(APP_ROOT, "Codesys_File", "payload_estimate_v75")

CONTROL_GVL = "GVL_SCARA_OPCUA_CONTROL"
MONITOR_GVL = "GVL_SCARA_OPCUA"
PAYLOAD_GVL = "GVL_SCARA_STUDIO_PAYLOAD"
EMERGENCY_GVL = "GVL_SCARA_EMERGENCY"
DASHBOARD_ZERO = "DashboardZeroCounts"
PLC_NAME = "PLC_PRG"
TARGET_MARKERS = (
    "OFFLINE_ONLY=TRUE",
    "TARGET_OPERATIONS=NONE",
    "NO_PLC_LOGIN_DOWNLOAD_OR_HARDWARE=TRUE",
)


def append(lines, key, value):
    lines.append("%s=%s" % (key, value))


def write_report(lines):
    with io.open(BUILD_REPORT, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
        stream.flush()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def sha256_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_text(path):
    with io.open(path, "r", encoding="utf-8") as stream:
        return stream.read().replace("\r\n", "\n")


def normalize_type(value):
    return "".join(str(value).upper().split())


def unique(parent, name):
    found = [obj for obj in parent.find(name, True)
             if obj.get_name(False) == name]
    if len(found) != 1:
        raise Exception("Expected one %s object, found %d" % (name, len(found)))
    return found[0]


def unique_textual(parent, name):
    found = [obj for obj in parent.find(name, True)
             if obj.get_name(False) == name and
             getattr(obj, "has_textual_declaration", False) and
             getattr(obj, "has_textual_implementation", False)]
    if len(found) != 1:
        raise Exception("Expected one textual %s object, found %d" %
                        (name, len(found)))
    return found[0]


def source_pair(obj):
    declaration = obj.textual_declaration.text.replace("\r\n", "\n")
    implementation = obj.textual_implementation.text.replace("\r\n", "\n")
    return declaration, implementation


def split_pou_source(source):
    source = source.replace("\r\n", "\n")
    marker = "\nEND_VAR\n"
    boundary = source.rfind(marker)
    if boundary < 0:
        raise Exception("Relay FB source has no final declaration END_VAR")
    boundary += len(marker)
    return source[:boundary].strip(), source[boundary:].strip()


def source_snapshot(application):
    result = {}
    for obj in application.get_children(True):
        if not getattr(obj, "has_textual_declaration", False):
            continue
        name = obj.get_name(False)
        if name in result:
            raise Exception("Duplicate textual application object: " + name)
        declaration = obj.textual_declaration.text.replace("\r\n", "\n")
        implementation = ""
        if getattr(obj, "has_textual_implementation", False):
            implementation = obj.textual_implementation.text.replace("\r\n", "\n")
        result[name] = (declaration, implementation)
    return result


def source_hash(pair):
    return sha256_text(pair[0] + "\n---IMPLEMENTATION---\n" + pair[1])


def symbol_config(project):
    configs = [obj for obj in project.get_children(True)
               if getattr(obj, "is_symbol_config", False)]
    if len(configs) != 1:
        raise Exception("Expected one OPC UA Symbol Configuration")
    return configs[0]


def find_gvl_signature(signatures, gvl_name):
    matches = [signature for signature in signatures
               if (str(signature.name) == gvl_name or
                   str(signature.full_qualified_name).endswith("." + gvl_name))]
    if len(matches) != 1:
        raise Exception("Expected one OPC UA signature for %s; found %d" %
                        (gvl_name, len(matches)))
    return matches[0]


def snapshot_symbols(config, persisted_only=False):
    signatures = (list(config.get_only_configured_signatures()) if persisted_only
                  else list(config.get_all_signatures(False)))
    result = {}
    for gvl_name in (CONTROL_GVL, MONITOR_GVL, PAYLOAD_GVL, EMERGENCY_GVL):
        matches = [signature for signature in signatures
                   if (str(signature.name) == gvl_name or
                       str(signature.full_qualified_name).endswith("." + gvl_name))]
        if not matches:
            continue
        if len(matches) != 1:
            raise Exception("Duplicate OPC UA GVL signature: " + gvl_name)
        variables = {}
        for variable in matches[0].variables:
            name = str(variable.name)
            if name in variables:
                raise Exception("Duplicate symbol %s.%s" % (gvl_name, name))
            variables[name] = (normalize_type(variable.type),
                               str(variable.configured_access),
                               str(variable.effective_access))
        result[gvl_name] = variables
    return result, signatures


def expected_old_symbols():
    return {
        CONTROL_GVL: {
            "InterfaceSignature": ("STRING(48)", "Read", "Read"),
            "Request": ("ARRAY[0..31] OF WORD", "ReadWrite", "ReadWrite"),
            "CommitId": ("UDINT", "ReadWrite", "ReadWrite"),
            "Heartbeat": ("ARRAY[0..3] OF WORD", "ReadWrite", "ReadWrite"),
            "StopId": ("UDINT", "ReadWrite", "ReadWrite"),
            "Frame": ("ARRAY[0..159] OF WORD", "Read", "Read"),
            "PayloadFrame": ("ARRAY[0..31] OF WORD", "Read", "Read"),
            DASHBOARD_ZERO: ("ARRAY[0..2] OF DINT", "Read", "Read"),
        },
        MONITOR_GVL: {
            "InterfaceSignature": ("STRING(48)", "Read", "Read"),
            "MonitorFrame": ("ARRAY[0..217] OF WORD", "Read", "Read"),
        },
        PAYLOAD_GVL: {
            "StudioPayloadDecisionIn": ("STRING(255)", "ReadWrite", "ReadWrite"),
            "StudioPayloadDecision": ("STRING(255)", "Read", "Read"),
        },
    }


def validate_old_symbols(config, lines, persisted_only=True):
    if str(config.content_feature_flags) != str(
            __import__("scriptengine").SymbolConfigContentFeatureFlags.SupportOPCUA):
        raise Exception("Symbol Configuration must remain OPC UA-only")
    snapshot, signatures = snapshot_symbols(config, persisted_only)
    expected = expected_old_symbols()
    if set(snapshot.keys()) != set(expected.keys()):
        raise Exception("Existing source GVL symbol inventory changed: %r" %
                        sorted(set(snapshot.keys()) ^ set(expected.keys())))
    for gvl_name, variables in expected.items():
        if snapshot[gvl_name] != dict(
                (name, (normalize_type(value[0]), value[1], value[2]))
                for name, value in variables.items()):
            raise Exception("Existing OPC UA symbol/access contract changed: " + gvl_name)
    if EMERGENCY_GVL in [str(s.name) for s in signatures]:
        raise Exception("Source candidate already contains the emergency GVL")
    append(lines, "SOURCE_EXISTING_SYMBOLS_AND_ACCESS_PASS", "TRUE")
    return snapshot


def configure_symbol_access(config, lines):
    import scriptengine
    if config.content_feature_flags != \
            scriptengine.SymbolConfigContentFeatureFlags.SupportOPCUA:
        raise Exception("Candidate Symbol Configuration is not OPC UA-only")
    wanted = {
        CONTROL_GVL: {
            "InterfaceSignature": ("STRING(48)", SymbolAccess.Read),
            "Request": ("ARRAY[0..31] OF WORD", SymbolAccess.ReadWrite),
            "CommitId": ("UDINT", SymbolAccess.ReadWrite),
            "Heartbeat": ("ARRAY[0..3] OF WORD", SymbolAccess.ReadWrite),
            "StopId": ("UDINT", SymbolAccess.ReadWrite),
            "Frame": ("ARRAY[0..159] OF WORD", SymbolAccess.Read),
            "PayloadFrame": ("ARRAY[0..31] OF WORD", SymbolAccess.Read),
            DASHBOARD_ZERO: ("ARRAY[0..2] OF DINT", SymbolAccess.Read),
        },
        MONITOR_GVL: {
            "InterfaceSignature": ("STRING(48)", SymbolAccess.Read),
            "MonitorFrame": ("ARRAY[0..217] OF WORD", SymbolAccess.Read),
        },
        PAYLOAD_GVL: {
            "StudioPayloadDecisionIn": ("STRING(255)", SymbolAccess.ReadWrite),
            "StudioPayloadDecision": ("STRING(255)", SymbolAccess.Read),
        },
        EMERGENCY_GVL: {
            "EmergencyInputActive": ("BOOL", SymbolAccess.Read),
            "EmergencyLatched": ("BOOL", SymbolAccess.Read),
            "StatusValid": ("BOOL", SymbolAccess.Read),
            "LatchSupported": ("BOOL", SymbolAccess.Read),
            "Safe": ("BOOL", SymbolAccess.Read),
            "StatusSampleSequence": ("UDINT", SymbolAccess.Read),
        },
    }
    gvl_names = set(wanted.keys())
    found_signatures = set()
    found_fields = dict((name, set()) for name in gvl_names)
    for signature in config.get_all_signatures(False):
        full_name = str(signature.full_qualified_name)
        matches = [name for name in gvl_names
                   if str(signature.name) == name or full_name.endswith("." + name)]
        if len(matches) > 1:
            raise Exception("Ambiguous OPC UA GVL signature: " + full_name)
        gvl_name = matches[0] if matches else None
        if gvl_name is not None:
            if gvl_name in found_signatures:
                raise Exception("Duplicate OPC UA GVL signature: " + gvl_name)
            found_signatures.add(gvl_name)
        for variable in signature.variables:
            if gvl_name is None:
                variable.configured_access = getattr(SymbolAccess, "None")
                if str(variable.effective_access) != "None":
                    raise Exception("Unexpected accessible non-GVL symbol: " + full_name)
                continue
            fields = wanted[gvl_name]
            name = str(variable.name)
            if name not in fields:
                raise Exception("Unexpected OPC UA field %s.%s" % (gvl_name, name))
            expected_type, expected_access = fields[name]
            if normalize_type(variable.type) != normalize_type(expected_type):
                raise Exception("Symbol type mismatch for %s.%s" % (gvl_name, name))
            variable.configured_access = expected_access
            if (variable.configured_access != expected_access or
                    variable.effective_access != expected_access):
                raise Exception("Symbol access mismatch for %s.%s" % (gvl_name, name))
            found_fields[gvl_name].add(name)
    if found_signatures != gvl_names:
        raise Exception("Candidate lost or duplicated a configured GVL signature")
    for gvl_name, fields in wanted.items():
        if found_fields[gvl_name] != set(fields.keys()):
            raise Exception("Incomplete symbol inventory in " + gvl_name)
    append(lines, "EXISTING_CONTROL_MONITOR_AND_PAYLOAD_ACCESS_PRESERVED", "TRUE")
    append(lines, "EMERGENCY_GVL_READ_ONLY_SYMBOL_COUNT", 6)


def validate_symbol_access(config, baseline, lines, stage, persisted_only=False):
    snapshot, signatures = snapshot_symbols(config, persisted_only)
    expected = dict(baseline)
    expected[PAYLOAD_GVL] = {
        "StudioPayloadDecisionIn": (
            normalize_type("STRING(255)"), "ReadWrite", "ReadWrite"),
        "StudioPayloadDecision": (
            normalize_type("STRING(255)"), "Read", "Read"),
    }
    expected[EMERGENCY_GVL] = {
        "EmergencyInputActive": (normalize_type("BOOL"), "Read", "Read"),
        "EmergencyLatched": (normalize_type("BOOL"), "Read", "Read"),
        "StatusValid": (normalize_type("BOOL"), "Read", "Read"),
        "LatchSupported": (normalize_type("BOOL"), "Read", "Read"),
        "Safe": (normalize_type("BOOL"), "Read", "Read"),
        "StatusSampleSequence": (normalize_type("UDINT"), "Read", "Read"),
    }
    if set(snapshot.keys()) != set(expected.keys()):
        raise Exception(stage + " published GVL inventory changed")
    for gvl_name, variables in expected.items():
        actual = snapshot[gvl_name]
        wanted = dict((name, (normalize_type(value[0]), value[1], value[2]))
                      for name, value in variables.items())
        if actual != wanted:
            raise Exception(stage + " symbol/access inventory mismatch for " + gvl_name)
    append(lines, stage + "_EMERGENCY_FIELDS_AND_READ_ACCESS_PASS", "TRUE")
    append(lines, stage + "_EMERGENCY_SAMPLE_SEQUENCE_TYPE", "UDINT")
    for field_name in (
            "EmergencyInputActive", "EmergencyLatched", "StatusValid",
            "LatchSupported", "Safe", "StatusSampleSequence"):
        append(lines, stage + "_EMERGENCY_SYMBOL[" + field_name + "]",
               snapshot[EMERGENCY_GVL][field_name])
    append(lines, stage + "_PUBLISHED_GVL_COUNT", len(snapshot))


def patch_plc(declaration, implementation):
    impl_anchor = (
        "    DecisionOut := GVL_SCARA_STUDIO_PAYLOAD.StudioPayloadDecision);\n")
    if implementation.count(impl_anchor) != 1:
        raise Exception("PLC_PRG emergency status insertion anchor mismatch")
    logic = (
        "\n(* Publish emergency telemetry only when both the cyclic frame worker\n"
        "   and the DI quality, age, schema, and acquisition identity are valid.\n"
        "   IR90 is limited to 100 ms; the existing frame-age gate remains 700 ms. *)\n"
        "GVL_SCARA_EMERGENCY.StatusValid :=\n"
        "    (PositionFeedbackAgeMs <> WORD#16#FFFF) AND\n"
        "    (PositionFeedbackAgeMs < WORD#700) AND\n"
        "    ((Telemetry_Registers[80] = WORD#7) OR\n"
        "     (Telemetry_Registers[80] = WORD#8)) AND\n"
        "    ((Telemetry_Registers[71] AND WORD#16#0001) <> WORD#0) AND\n"
        "    ((Telemetry_Registers[71] AND WORD#16#0008) = WORD#0) AND\n"
        "    (Telemetry_Registers[90] <> WORD#16#FFFF) AND\n"
        "    (Telemetry_Registers[90] <= WORD#100) AND\n"
        "    ((Telemetry_Registers[14] AND WORD#16#0003) = WORD#16#0003) AND\n"
        "    (Telemetry_Registers[15] = WORD#1);\n"
        "IF GVL_SCARA_EMERGENCY.StatusValid THEN\n"
        "    GVL_SCARA_EMERGENCY.EmergencyInputActive :=\n"
        "        (Telemetry_Registers[4] AND WORD#16#0004) = WORD#0;\n"
        "    GVL_SCARA_EMERGENCY.EmergencyLatched :=\n"
        "        (Telemetry_Registers[81] AND WORD#16#0200) <> WORD#0;\n"
        "    GVL_SCARA_EMERGENCY.LatchSupported :=\n"
        "        (Telemetry_Registers[81] AND WORD#16#0400) <> WORD#0;\n"
        "    GVL_SCARA_EMERGENCY.Safe :=\n"
        "        (Telemetry_Registers[81] AND WORD#16#0001) <> WORD#0;\n"
        "    (* IR10/IR11 are high-WORD-first. Update only from a valid DI sample. *)\n"
        "    GVL_SCARA_EMERGENCY.StatusSampleSequence :=\n"
        "        WORD_TO_UDINT(Telemetry_Registers[10]) * UDINT#65536 +\n"
        "        WORD_TO_UDINT(Telemetry_Registers[11]);\n"
        "ELSE\n"
        "    (* Invalid input must never appear safe. Preserve last sample sequence. *)\n"
        "    GVL_SCARA_EMERGENCY.EmergencyInputActive := TRUE;\n"
        "    GVL_SCARA_EMERGENCY.EmergencyLatched := TRUE;\n"
        "    GVL_SCARA_EMERGENCY.LatchSupported := FALSE;\n"
        "    GVL_SCARA_EMERGENCY.Safe := FALSE;\n"
        "END_IF;\n")
    updated_declaration = declaration
    updated_implementation = implementation.replace(impl_anchor, impl_anchor + logic)
    if updated_implementation.count("GVL_SCARA_EMERGENCY.StatusValid :=") != 1:
        raise Exception("PLC_PRG emergency status patch did not read back")
    if updated_implementation.count("StatusSampleSequence :=") != 1:
        raise Exception("PLC_PRG sequence publication patch did not read back")
    return updated_declaration, updated_implementation


def capture_build_messages(lines, stage):
    messages = []
    for category in system.get_message_categories(True):
        for message in system.get_message_objects(str(category)):
            messages.append(str(message))
    lines.extend(stage + "_MESSAGE=" + value for value in messages)
    combined = "\n".join(messages)
    for marker in ("Compile complete -- 0 errors, 0 warnings",
                   "Additional code checks complete -- 0 errors"):
        if marker not in combined:
            raise Exception("%s missing clean build marker: %s" % (stage, marker))
    append(lines, stage + "_COMPILE_ERRORS", 0)
    append(lines, stage + "_COMPILE_WARNINGS", 0)
    append(lines, stage + "_ADDITIONAL_CHECK_ERRORS", 0)


def clean_build(application, lines, stage):
    for category in system.get_message_categories(True):
        system.clear_messages(category)
    application.build()
    append(lines, stage + "_BUILD_CALL_RETURNED", "TRUE")
    capture_build_messages(lines, stage)


def source_report_valid():
    report = read_text(SOURCE_REPORT)
    markers = (
        "V76_BUILD_AND_REOPEN_PASS=TRUE",
        "REOPEN_RELAY_SOURCE_AND_EXISTING_MAPPING_CHECKS_PASS=TRUE",
        "SOURCE_PROJECT_UNCHANGED=TRUE",
    )
    if any(marker not in report for marker in markers) or "SCRIPT_ERROR" in report:
        return False
    reference_hash = None
    for line in report.splitlines():
        if line.startswith("POSTVERIFY_NATIVE_SHA256="):
            reference_hash = line.split("=", 1)[1].strip().lower()
    return (reference_hash is not None and
            os.path.isfile(SOURCE_NATIVE_REFERENCE) and
            sha256_file(SOURCE_NATIVE_REFERENCE) == reference_hash)


def run_build():
    lines = [
        "SCRIPT_STARTED",
        "MODE=ISOLATED_OFFLINE_V77_EMERGENCY_STATUS_DASHBOARD",
        "CODESYS_PROFILE=CODESYS V3.5 SP19 Patch 2",
        "SOURCE_PROJECT=" + SOURCE_PROJECT,
        "OUTPUT_PROJECT=" + OUTPUT_PROJECT,
        "SOURCE_NATIVE=" + SOURCE_NATIVE,
        "OUTPUT_NATIVE=" + OUTPUT_NATIVE,
        "EMERGENCY_CONTRACT=GVL_SCARA_EMERGENCY;EmergencyInputActive:BOOL:Read;EmergencyLatched:BOOL:Read;StatusValid:BOOL:Read;LatchSupported:BOOL:Read;Safe:BOOL:Read;StatusSampleSequence:UDINT:Read",
        "STATUS_SOURCE=PSoC_Telemetry_Server.POSITION_AGE_FRAME;FC04_IR0_IR124",
        "DI3_ACTIVE=IR4_BIT2_ZERO",
        "STATUS_FRESHNESS=PositionAgeCyclic_LT700ms_AND_IR71_VALID_NOT_STALE_AND_IR90_LE100ms_AND_IR14_FLAGS3_AND_IR15_SCHEMA1",
        "INVALID_POLICY=StatusValid_FALSE;EmergencyInputActive_TRUE;EmergencyLatched_TRUE;Safe_FALSE;sequence_preserved",
    ]
    lines.extend(TARGET_MARKERS)
    source_project = None
    project = None
    report_reserved = False
    try:
        if os.path.exists(BUILD_REPORT):
            raise Exception("Refusing to overwrite report: " + BUILD_REPORT)
        descriptor = os.open(BUILD_REPORT, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 438)
        os.close(descriptor)
        report_reserved = True
        write_report(lines)
        if projects.primary is not None or len(projects.all) != 0:
            raise Exception("Use one isolated CODESYS process with no open project")
        for path in (SOURCE_PROJECT, SOURCE_REPORT, SOURCE_NATIVE_REFERENCE,
                     GVL_SOURCE):
            if not os.path.isfile(path):
                raise Exception("Required source file is missing: " + path)
        if not source_report_valid():
            raise Exception("Existing v76 dashboard source report/native evidence is invalid")
        for path in (SOURCE_NATIVE, OUTPUT_PROJECT, OUTPUT_NATIVE):
            if os.path.exists(path):
                raise Exception("Refusing to overwrite candidate artifact: " + path)
        append(lines, "NONOVERWRITE_AND_BASELINE_EVIDENCE_PREFLIGHT_PASS", "TRUE")
        source_project_hash = sha256_file(SOURCE_PROJECT)
        append(lines, "SOURCE_PROJECT_SHA256_BEFORE", source_project_hash)

        source_project = projects.open(
            SOURCE_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if source_project is None or not source_project.primary or source_project.dirty:
            raise Exception("v76 dashboard source project did not open cleanly")
        source_application = unique(source_project, "Application")
        if not source_application.is_active_application:
            raise Exception("v76 dashboard source application is not active")

        if SOURCE_DIR not in sys.path:
            sys.path.insert(0, SOURCE_DIR)
        import build_payload_estimate_channels as payload_builder

        primary_before = payload_builder.capture_server_state(
            source_project, payload_builder.PRIMARY_SERVER, lines, "SOURCE_PRIMARY")
        telemetry_before = payload_builder.capture_server_state(
            source_project, payload_builder.TELEMETRY_SERVER, lines, "SOURCE_TELEMETRY")
        if (len(primary_before["channels"]) != 9 or
                len(primary_before["mappings"]) != 12 or
                len(telemetry_before["channels"]) != 2 or
                len(telemetry_before["mappings"]) != 2):
            raise Exception("v76 dashboard channel/mapping baseline changed")
        old_symbols = validate_old_symbols(symbol_config(source_project), lines)
        baseline_sources = source_snapshot(source_application)
        if PLC_NAME not in baseline_sources:
            raise Exception("v76 dashboard application has no PLC_PRG")
        baseline_hashes = dict((name, source_hash(pair))
                               for name, pair in baseline_sources.items())
        baseline_children = set(child.get_name(False)
                                for child in source_application.get_children(False))
        if EMERGENCY_GVL in baseline_children:
            raise Exception("Source candidate already contains emergency status GVL")

        source_project.export_native(
            [unique(source_project, "Device")], SOURCE_NATIVE, recursive=True)
        if not os.path.isfile(SOURCE_NATIVE) or os.path.getsize(SOURCE_NATIVE) <= 0:
            raise Exception("Fresh v76 dashboard Device export is missing")
        append(lines, "SOURCE_NATIVE_BYTES", os.path.getsize(SOURCE_NATIVE))
        append(lines, "SOURCE_NATIVE_SHA256", sha256_file(SOURCE_NATIVE))
        source_project.close()
        source_project = None
        if sha256_file(SOURCE_PROJECT) != source_project_hash:
            raise Exception("v76 dashboard source project changed during read-only export")

        project = projects.create(OUTPUT_PROJECT, primary=True)
        if project is None or not project.primary:
            raise Exception("Could not create isolated v77 candidate")
        import_result = project.import_native(filename=SOURCE_NATIVE)
        append(lines, "FRESH_NATIVE_IMPORT_RESULT", str(import_result))
        if "ok" not in str(import_result).lower():
            raise Exception("Fresh native Device import did not report success")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Imported v77 application is not active")

        primary_imported = payload_builder.capture_server_state(
            project, payload_builder.PRIMARY_SERVER, lines, "IMPORTED_PRIMARY")
        telemetry_imported = payload_builder.capture_server_state(
            project, payload_builder.TELEMETRY_SERVER, lines, "IMPORTED_TELEMETRY")
        if primary_imported != primary_before or telemetry_imported != telemetry_before:
            raise Exception("Native import changed existing Modbus channels/mappings")
        imported_old_symbols = validate_old_symbols(symbol_config(project), lines)
        if imported_old_symbols != old_symbols:
            raise Exception("Native import changed existing OPC UA symbols/access")
        imported_sources = source_snapshot(application)
        if imported_sources != baseline_sources:
            raise Exception("Native import changed existing application source")

        plc = unique_textual(application, PLC_NAME)
        plc_declaration, plc_implementation = patch_plc(*source_pair(plc))
        plc.textual_declaration.replace(plc_declaration)
        plc.textual_implementation.replace(plc_implementation)
        gvl = application.create_gvl(EMERGENCY_GVL)
        gvl.textual_declaration.replace(read_text(GVL_SOURCE).strip())
        append(lines, "NEW_EMERGENCY_GVL_CREATED", "TRUE")

        expected_sources = dict(baseline_sources)
        expected_sources[PLC_NAME] = (plc_declaration, plc_implementation)
        expected_sources[EMERGENCY_GVL] = (read_text(GVL_SOURCE).strip(), "")
        after_patch = source_snapshot(application)
        if after_patch != expected_sources:
            raise Exception("Candidate source inventory/readback differs from the emergency status patch")
        for name, digest in baseline_hashes.items():
            if name != PLC_NAME and source_hash(after_patch[name]) != digest:
                raise Exception("Existing application POU/GVL changed: " + name)
        append(lines, "EXISTING_SOURCES_PRESERVED_EXCEPT_PLC_PRG_AND_NEW_GVL", "TRUE")

        project.save()
        if project.dirty:
            raise Exception("v77 project remained dirty before initial build")
        clean_build(application, lines, "INITIAL")
        configure_symbol_access(symbol_config(project), lines)
        project.save()
        if project.dirty:
            raise Exception("v77 project remained dirty after symbol configuration")
        clean_build(application, lines, "ACCESS")
        project.save()
        if project.dirty:
            raise Exception("v77 project remained dirty after final build/save")
        validate_symbol_access(symbol_config(project), old_symbols, lines, "PRE_REOPEN")
        if payload_builder.capture_server_state(
                project, payload_builder.PRIMARY_SERVER, lines, "PRE_REOPEN_PRIMARY") != primary_before:
            raise Exception("Primary Modbus map changed during v77 candidate build")
        if payload_builder.capture_server_state(
                project, payload_builder.TELEMETRY_SERVER, lines, "PRE_REOPEN_TELEMETRY") != telemetry_before:
            raise Exception("Telemetry Modbus map changed during v77 candidate build")

        project.close()
        project = None
        project = projects.open(
            OUTPUT_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if project is None or not project.primary or project.dirty:
            raise Exception("Saved v77 candidate did not reopen cleanly as primary")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Reopened v77 application is not active")
        reopened_sources = source_snapshot(application)
        if reopened_sources != expected_sources:
            raise Exception("Reopened emergency GVL/PLC_PRG source differs")
        for name, digest in baseline_hashes.items():
            if name != PLC_NAME and source_hash(reopened_sources[name]) != digest:
                raise Exception("Reopened pre-existing source changed: " + name)
        validate_symbol_access(
            symbol_config(project), old_symbols, lines, "REOPEN",
            persisted_only=True)
        if payload_builder.capture_server_state(
                project, payload_builder.PRIMARY_SERVER, lines, "REOPEN_PRIMARY") != primary_before:
            raise Exception("Reopened primary Modbus map changed")
        if payload_builder.capture_server_state(
                project, payload_builder.TELEMETRY_SERVER, lines, "REOPEN_TELEMETRY") != telemetry_before:
            raise Exception("Reopened telemetry Modbus map changed")
        append(lines, "REOPEN_EMERGENCY_SOURCE_AND_EXISTING_MAPPING_CHECKS_PASS", "TRUE")

        project.export_native(
            [unique(project, "Device")], OUTPUT_NATIVE, recursive=True)
        if not os.path.isfile(OUTPUT_NATIVE) or os.path.getsize(OUTPUT_NATIVE) <= 0:
            raise Exception("Post-reopen Device native export is missing")
        append(lines, "POSTVERIFY_NATIVE_BYTES", os.path.getsize(OUTPUT_NATIVE))
        append(lines, "POSTVERIFY_NATIVE_SHA256", sha256_file(OUTPUT_NATIVE))
        if sha256_file(SOURCE_PROJECT) != source_project_hash:
            raise Exception("v76 dashboard baseline project changed during v77 build")
        append(lines, "SOURCE_PROJECT_UNCHANGED", "TRUE")
        append(lines, "V77_EMERGENCY_DASHBOARD_BUILD_AND_REOPEN_PASS", "TRUE")
    except Exception:
        lines.append("SCRIPT_ERROR")
        lines.append(traceback.format_exc())
    finally:
        for current, label in ((source_project, "SOURCE_PROJECT"), (project, "PROJECT")):
            if current is not None:
                try:
                    if current.dirty:
                        current.save()
                    current.close()
                    lines.append(label + "_CLOSED")
                except Exception:
                    lines.append(label + "_CLOSE_ERROR")
                    lines.append(traceback.format_exc())
        if report_reserved:
            write_report(lines)


if __name__ == "__main__":
    run_build()
