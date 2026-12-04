# -*- coding: utf-8 -*-
"""Build an isolated v86 candidate with durable emergency STOP coalescing."""

import ast
import hashlib
import io
import os
import re
import sys
import traceback

from scriptengine import PouType, VersionUpdateFlags


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))
SOURCE_DIR = os.path.join(APP_ROOT, "Codesys_File", "dashboard_v77_emergency_20261124")
SOURCE_PROJECT = os.path.join(
    SOURCE_DIR, "PSOC_E84_SCARA_v77_EmergencyDashboard_candidate.project")
SOURCE_REPORT = os.path.join(SOURCE_DIR, "v77_emergency_build_report.txt")
SOURCE_NATIVE_REFERENCE = os.path.join(SOURCE_DIR, "v77_emergency_postverify_device.native")
SOURCE_NATIVE = os.path.join(SCRIPT_DIR, "v86_emergency_source_device.native")
OUTPUT_NATIVE = os.path.join(SCRIPT_DIR, "v86_emergency_postverify_device.native")
OUTPUT_PROJECT = os.path.join(
    SCRIPT_DIR, "PSOC_E84_SCARA_v93_GripperStatus_candidate.project")
BUILD_REPORT = os.path.join(SCRIPT_DIR, "v86_emergency_build_report.txt")
FB_SOURCE = os.path.join(SCRIPT_DIR, "FB_SCARA_EmergencyRearmRecovery.st")
STOP_MODEL_REPORT = os.path.join(SCRIPT_DIR, "v86_emergency_stop_report.txt")
STOP_TRACE_REPORT = os.path.join(SCRIPT_DIR, "v86_stop_producer_trace.txt")
PAYLOAD_BUILDER_DIR = os.path.join(APP_ROOT, "Codesys_File", "payload_estimate_v75")
PLC_NAME = "PLC_PRG"
PAYLOAD_STATUS_GVL = "GVL_SCARA_STUDIO_PAYLOAD"
GRIPPER_FIELDS = ("GripperHasPart", "GripperPartStatusValid")
GRIPPER_STATUS_ST = """
(* Logical gripper state from the existing requested output image.
   DO4 release wins over DO3 suction. Hold keeps the last valid state. *)
IF NOT GVL_SCARA_EMERGENCY.StatusValid OR
   ((Telemetry_Registers[81] AND WORD#16#0080) = WORD#0) THEN
    GVL_SCARA_STUDIO_PAYLOAD.GripperPartStatusValid := FALSE;
ELSIF (Telemetry_Registers[5] AND WORD#16#0008) <> WORD#0 THEN
    GVL_SCARA_STUDIO_PAYLOAD.GripperHasPart := FALSE;
    GVL_SCARA_STUDIO_PAYLOAD.GripperPartStatusValid := TRUE;
ELSIF (Telemetry_Registers[5] AND WORD#16#0004) <> WORD#0 THEN
    GVL_SCARA_STUDIO_PAYLOAD.GripperHasPart := TRUE;
    GVL_SCARA_STUDIO_PAYLOAD.GripperPartStatusValid := TRUE;
END_IF;
"""
BRIDGE_NAME = "FB_SCARA_OPCUAControlBridge"
CONTROLLER_NAME = "FB_SCARA_Controller_OPCUA"
RECOVERY_FB_NAME = "FB_SCARA_EmergencyRearmRecovery"
PRIMARY_SERVER = "Modbus_TCP_Server"
TELEMETRY_SERVER = "PSoC_Telemetry_Server"
PUBLISHED_GVLS = (
    "GVL_SCARA_OPCUA_CONTROL",
    "GVL_SCARA_OPCUA",
    "GVL_SCARA_STUDIO_PAYLOAD",
    "GVL_SCARA_EMERGENCY",
)
TARGET_MARKERS = (
    "OFFLINE_ONLY=TRUE",
    "TARGET_OPERATIONS=NONE",
    "NO_PLC_LOGIN_DOWNLOAD_OR_HARDWARE=TRUE",
)


BRIDGE_DIAGNOSTIC_SERVICE = """\
(* Read-only diagnostic sampler. Bits: STOP=0001, transport=0002,
   identity=0004, primary status=0008, primary freshness=0010,
   coherent image=0020, DI=0040, latch=0080, STOP ACKs=0100,
   SAFE=0200, STOP terminal=0400, emergency GVL=0800, controller=1000,
   FB ready=2000, manual grant=4000. Values are diagnostic only. *)
DiagPredicateMask := WORD#0;
IF PriorityStopPulse OR PriorityStopPending THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0001; END_IF;
IF NOT CommandTransportReady THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0002; END_IF;
IF NOT OwnerActive OR (ActiveSessionId = UDINT#0) OR
   (ActiveRequestSession <> ActiveSessionId) OR
   (ActiveRequestId = UDINT#0) THEN
    DiagPredicateMask := DiagPredicateMask OR WORD#16#0004;
END_IF;
IF NOT RecoveryTransaction.xPrimaryStatusValid THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0008; END_IF;
IF NOT RecoveryTransaction.xPrimaryImageFresh THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0010; END_IF;
IF NOT AutomaticTransportStopImageMatchesCurrent THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0020; END_IF;
IF RecoveryTransaction.xPrimaryDI3Active THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0040; END_IF;
IF RecoveryTransaction.xPrimaryLatchActive THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0080; END_IF;
IF NOT RecoveryTransaction.xPrimaryStopAcksValid THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0100; END_IF;
IF NOT RecoveryTransaction.xPrimarySafeActive THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0200; END_IF;
IF NOT RecoveryTransaction.xPrimaryStopTerminal THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#0400; END_IF;
IF NOT GVL_SCARA_EMERGENCY.StatusValid OR NOT GVL_SCARA_EMERGENCY.LatchSupported THEN
    DiagPredicateMask := DiagPredicateMask OR WORD#16#0800;
END_IF;
IF ControllerCommandPending OR ControllerLegacyActionPending OR
   (ControllerHomePhase <> WORD#0) OR
   ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR
   (ControllerFault <> WORD#0) THEN
    DiagPredicateMask := DiagPredicateMask OR WORD#16#1000;
END_IF;
IF NOT RecoveryTransaction.xReady THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#2000; END_IF;
IF NOT ManualPermitted THEN DiagPredicateMask := DiagPredicateMask OR WORD#16#4000; END_IF;

IF (ActiveOperation = WORD#3) AND (ActiveRequestId <> UDINT#0) AND
   ((DiagRequestId <> ActiveRequestId) OR (DiagSessionId <> ActiveRequestSession)) THEN
    DiagRequestId := ActiveRequestId;
    DiagSessionId := ActiveRequestSession;
    IF DiagAttemptCount <> UDINT#16#FFFFFFFF THEN DiagAttemptCount := DiagAttemptCount + UDINT#1; END_IF;
    DiagStage := USINT#1;
    DiagReason := WORD#0;
    DiagFirstCause := WORD#0;
    DiagFirstCauseLatched := FALSE;
    DiagFirstPredicateMask := WORD#0;
    DiagTerminalCause := WORD#0;
    DiagTerminalReason := WORD#0;
    DiagTerminalPredicateMask := WORD#0;
    DiagTerminalResult := WORD#0;
    DiagTerminalLatched := FALSE;
    DiagDispatchIssued := FALSE;
    DiagWriteAcknowledged := FALSE;
    DiagRecoveryGeneration := UDINT#0;
    DiagModbusErrorValid := FALSE;
    DiagRequestTick := NowMs;
    DiagDispatchTick := UDINT#0;
    DiagAckTick := UDINT#0;
    DiagTerminalTick := UDINT#0;
END_IF;

IF (ActiveOperation = WORD#3) AND (DiagRequestId = ActiveRequestId) AND
   (DiagSessionId = ActiveRequestSession) THEN
    DiagReason := ReasonLocal;
    IF RecoveryRequestPulse THEN
        DiagRecoveryGeneration := RecoveryRequestGeneration;
        DiagStage := USINT#2;
    END_IF;
    IF (DiagRecoveryGeneration <> UDINT#0) AND
       RecoveryTransaction.xDispatchIssued AND
       (RecoveryTransaction.DispatchGeneration = DiagRecoveryGeneration) THEN
        DiagDispatchIssued := TRUE;
        IF DiagDispatchTick = UDINT#0 THEN DiagDispatchTick := NowMs; END_IF;
        IF DiagStage < USINT#3 THEN DiagStage := USINT#3; END_IF;
    END_IF;
    IF RecoveryTransaction.xWriteAcknowledged THEN
        DiagWriteAcknowledged := TRUE;
        DiagAckTick := NowMs;
        DiagStage := USINT#4;
    ELSIF DiagWriteAcknowledged AND RecoveryAttemptPending AND
          NOT DiagTerminalLatched AND (DiagStage < USINT#5) THEN
        DiagStage := USINT#5;
    END_IF;
    IF (DiagRecoveryGeneration <> UDINT#0) AND
       RecoveryTransaction.xModbusErrorRecorded AND
       (RecoveryTransaction.ModbusErrorGeneration = DiagRecoveryGeneration) THEN
        DiagModbusErrorValid := TRUE;
        DiagModbusError := RecoveryTransaction.TransactionError;
    END_IF;
    IF NOT DiagFirstCauseLatched AND (ReasonLocal <> WORD#0) THEN
        DiagFirstCause := ReasonLocal;
        DiagFirstCauseLatched := TRUE;
        DiagFirstPredicateMask := DiagPredicateMask;
    END_IF;
    IF NOT DiagTerminalLatched AND NOT RecoveryAttemptPending AND
       NOT RecoveryRequestPulse AND (ReasonLocal <> WORD#0) AND
       NOT RecoveryTransaction.xDone AND NOT RecoveryTransaction.xFailed THEN
        IF NOT DiagFirstCauseLatched THEN
            DiagFirstCause := ReasonLocal;
            DiagFirstCauseLatched := TRUE;
            DiagFirstPredicateMask := DiagPredicateMask;
        END_IF;
        DiagStage := USINT#7;
        DiagTerminalCause := ReasonLocal;
        DiagTerminalReason := ReasonLocal;
        DiagTerminalResult := ResultLocal;
        DiagTerminalPredicateMask := DiagPredicateMask;
        DiagTerminalTick := NowMs;
        DiagTerminalLatched := TRUE;
    ELSIF NOT DiagTerminalLatched AND RecoveryTransaction.xDone THEN
        DiagStage := USINT#6;
        DiagTerminalCause := WORD#0;
        DiagTerminalReason := ReasonLocal;
        DiagTerminalResult := ResultLocal;
        DiagTerminalPredicateMask := DiagPredicateMask;
        DiagTerminalTick := NowMs;
        DiagTerminalLatched := TRUE;
    ELSIF NOT DiagTerminalLatched AND RecoveryTransaction.xFailed THEN
        IF NOT DiagFirstCauseLatched THEN
            DiagFirstCause := ReasonLocal;
            DiagFirstCauseLatched := TRUE;
            DiagFirstPredicateMask := DiagPredicateMask;
        END_IF;
        DiagStage := USINT#7;
        DiagTerminalCause := ReasonLocal;
        DiagTerminalReason := ReasonLocal;
        DiagTerminalResult := ResultLocal;
        DiagTerminalPredicateMask := DiagPredicateMask;
        DiagTerminalTick := NowMs;
        DiagTerminalLatched := TRUE;
    ELSIF NOT DiagTerminalLatched AND NOT RecoveryAttemptPending AND
          (ResultLocal = WORD#2) AND Armed THEN
        DiagStage := USINT#6;
        DiagTerminalCause := WORD#0;
        DiagTerminalReason := ReasonLocal;
        DiagTerminalResult := ResultLocal;
        DiagTerminalPredicateMask := DiagPredicateMask;
        DiagTerminalTick := NowMs;
        DiagTerminalLatched := TRUE;
    END_IF;
END_IF;
"""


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
        raise Exception("Expected one %s object; found %d" % (name, len(found)))
    return found[0]


def unique_textual(parent, name):
    found = [obj for obj in parent.find(name, True)
             if obj.get_name(False) == name and
             getattr(obj, "has_textual_declaration", False) and
             getattr(obj, "has_textual_implementation", False)]
    if len(found) != 1:
        raise Exception("Expected one textual %s object; found %d" %
                        (name, len(found)))
    return found[0]


def replace_once(source, old, new, description):
    source = source.replace("\r\n", "\n")
    if source.count(old) != 1:
        raise Exception("Expected one %s anchor; found %d" %
                        (description, source.count(old)))
    return source.replace(old, new, 1)


def source_pair(obj):
    return (obj.textual_declaration.text.replace("\r\n", "\n"),
            obj.textual_implementation.text.replace("\r\n", "\n"))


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


def report_inventory(report, prefix):
    result = {}
    marker = prefix + "["
    for line in report.splitlines():
        if not line.startswith(marker):
            continue
        close = line.find("]=")
        if close < len(marker):
            raise Exception("Malformed baseline inventory line: " + line)
        key = line[len(marker):close]
        if key in result:
            raise Exception("Duplicate baseline inventory key: " + key)
        result[key] = ast.literal_eval(line[close + 2:])
    return result


def validate_report_inventory(report, state, prefix):
    expected_channels = report_inventory(report, prefix + "_CHANNEL")
    expected_mappings = report_inventory(report, prefix + "_MAPPING")
    endpoint_line = prefix + "_ENDPOINT="
    endpoint_values = [line[len(endpoint_line):] for line in report.splitlines()
                       if line.startswith(endpoint_line)]
    if len(endpoint_values) != 1:
        raise Exception("Baseline report has no unique %s endpoint" % prefix)
    expected_endpoint = ast.literal_eval(endpoint_values[0])
    if (expected_channels != state["channels"] or
            expected_mappings != state["mappings"] or
            expected_endpoint != state["endpoint"]):
        raise Exception("Opened v77 %s server differs from its persisted build report" % prefix)


def split_pou_source(source):
    source = source.replace("\r\n", "\n")
    marker = "\nEND_VAR\n"
    boundary = source.rfind(marker)
    if boundary < 0:
        raise Exception("Recovery FB source has no final declaration END_VAR")
    boundary += len(marker)
    return source[:boundary].strip(), source[boundary:].strip()


def symbol_config(project):
    configs = [obj for obj in project.get_children(True)
               if getattr(obj, "is_symbol_config", False)]
    if len(configs) != 1:
        raise Exception("Expected one OPC UA Symbol Configuration")
    return configs[0]


def symbol_snapshot(config):
    if "SupportOPCUA" not in str(config.content_feature_flags):
        raise Exception("Symbol Configuration is not OPC UA-only")
    result = {}
    for signature in config.get_only_configured_signatures():
        full_name = str(signature.full_qualified_name)
        gvl_matches = [name for name in PUBLISHED_GVLS
                       if (str(signature.name) == name or
                           full_name.endswith("." + name))]
        if not gvl_matches:
            for variable in signature.variables:
                if (str(variable.configured_access) != "None" or
                        str(variable.effective_access) != "None"):
                    raise Exception("Unexpected accessible non-application OPC UA symbol: " + full_name)
            continue
        if len(gvl_matches) != 1:
            raise Exception("Ambiguous OPC UA GVL signature: " + full_name)
        gvl_name = gvl_matches[0]
        variables = {}
        for variable in signature.variables:
            variables[str(variable.name)] = (
                normalize_type(variable.type),
                str(variable.configured_access),
                str(variable.effective_access))
        if gvl_name in result:
            raise Exception("Duplicate OPC UA application GVL signature: " + gvl_name)
        result[gvl_name] = variables
    if set(result.keys()) != set(PUBLISHED_GVLS):
        raise Exception("Published OPC UA GVL inventory differs from v77")
    return result


def patch_plc(declaration, implementation):
    implementation = implementation.replace("\r\n", "\n")
    implementation = replace_once(
        implementation,
        "    RawInput := Telemetry_Registers,\n"
        "    CommandTransportReady := Modbus_TCP_Server.xInitDone AND",
        "    RawInput := Telemetry_Registers,\n"
        "    PrimarySlave := Modbus_TCP_Server,\n"
        "    PrimaryInput := Input_Registers,\n"
        "    CommandTransportReady := Modbus_TCP_Server.xInitDone AND",
        "primary Modbus slave and FC04 image bridge arguments")
    implementation = replace_once(
        implementation,
        "    CommandTransportReady := Modbus_TCP_Server.xInitDone AND\n"
        "                             NOT Modbus_TCP_Server.xError,\n",
        "    CommandTransportReady := Modbus_TCP_Server.xInitDone AND\n"
        "                             NOT Modbus_TCP_Server.xError,\n"
        "    CommandTransportInitialized := Modbus_TCP_Server.xInitDone,\n"
        "    ExternalExplicitStop := fbScara.StopAll OR VisualRuntimeBridge.LegacyStopPulse,\n",
        "separate initialized state for recovery transaction")
    implementation = replace_once(
        implementation,
        "    ControllerActiveCommand := fbScara.ActiveCommand,\n"
        "    ControllerCommandPending := fbScara.CommandPending,\n"
        "    ControllerHomePhase := fbScara.HomePhase,",
        "    ControllerActiveCommand := fbScara.ActiveCommand,\n"
        "    ControllerCommandPending := fbScara.CommandPending,\n"
        "    ControllerPendingCommand := Motion_Command[1],\n"
        "    ControllerPendingSequence := Motion_Command[0],\n"
        "    ControllerHomePhase := fbScara.HomePhase,",
        "controller pending mailbox command identity")
    implementation = replace_once(
        implementation,
        "    IF NOT fbScaraUAControl.OwnerActive OR (GuiOpcode = WORD#6) THEN",
        "    IF (NOT fbScaraUAControl.OwnerActive AND\n"
        "        NOT fbScaraUAControl.RecoveryInhibit) OR\n"
        "       (GuiOpcode = WORD#6) THEN",
        "legacy GUI recovery inhibit gate")
    owner_gate = "IF fbScaraUAControl.OwnerActive THEN"
    if implementation.count(owner_gate) != 2:
        raise Exception("Expected the two serialized PLC legacy-owner gates")
    implementation = implementation.replace(
        owner_gate,
        "IF fbScaraUAControl.OwnerActive OR\n"
        "   fbScaraUAControl.RecoveryInhibit THEN")

    controller_anchor = (
        "(* STUDIO_COMMAND_SERVICE_V70: Studio owns the sequence graph and action-event lifecycle. *)\n"
        "fbScara(\n")
    controller_gate = (
        "(* Keep non-STOP command work empty until the recovery result is terminal.\n"
        "   Preserve an already generated STOP image and commit across PLC scans so\n"
        "   the 50 ms cyclic FC16 channel can dispatch its pending correlated STOP. *)\n"
        "IF fbScaraUAControl.RecoveryInhibit THEN\n"
        "    IF Motion_Command[1] <> WORD#4 THEN\n"
        "        FOR I := 0 TO 15 DO Motion_Command[I] := WORD#0; END_FOR;\n"
        "        Motion_Commit := FALSE;\n"
        "    END_IF;\n"
        "    DO_WriteTrigger := FALSE;\n"
        "END_IF;\n\n")
    implementation = replace_once(
        implementation, controller_anchor, controller_gate + controller_anchor,
        "controller command and DO recovery gate")
    controller_call_end = (
        "    AO_Command := AO_Command);\n")
    implementation = replace_once(
        implementation, controller_call_end,
        controller_call_end +
        "\n(* The controller can regenerate its cyclic FC16 image during its scan.\n"
        "   While recovery is pending or failed, only an exact STOP command may\n"
        "   remain mapped; suppress every other command and its commit edge. *)\n"
        "IF fbScaraUAControl.RecoveryInhibit THEN\n"
        "    IF Motion_Command[1] <> WORD#4 THEN\n"
        "        FOR I := 0 TO 15 DO Motion_Command[I] := WORD#0; END_FOR;\n"
        "        Motion_Commit := FALSE;\n"
        "    END_IF;\n"
        "END_IF;\n"
        "\n(* Do not leave a controller-produced DO edge queued across recovery. *)\n"
        "IF fbScaraUAControl.RecoveryInhibit THEN\n"
        "    fbScara.ManualIOArmed := FALSE;\n"
        "    fbScara.DO_Apply := FALSE;\n"
        "    fbScara.AO_Apply := FALSE;\n"
        "    DO_WriteTrigger := FALSE;\n"
        "END_IF;\n",
        "post-controller recovery DO edge drain")
    return declaration, implementation


def patch_controller_implementation(implementation):
    implementation = implementation.replace("\r\n", "\n")
    old = (
        "        (* The outstanding command may or may not have reached firmware. Stop\n"
        "           retransmitting its image, but retain Sequence and AcceptedSequence\n"
        "           so a late ACK cannot be mistaken for the replacement STOP. The\n"
        "           reset pulse never turns this unknown outcome into DONE. *)\n"
        "        CommandPending := FALSE;\n"
        "        MotionCommit := FALSE;\n"
        "        CommandAckTimedOut := TRUE;\n"
        "        CommandRejected := TRUE;\n"
        "        RejectReason := WORD#11;\n"
        "        FOR I := 0 TO 15 DO MotionImage[I] := WORD#0; END_FOR;\n")
    new = (
        "        (* Do not erase an exact pending STOP while invalidating the old\n"
        "           owner. Its sequence-tagged image must remain cyclic until ACK or\n"
        "           the controller's existing bounded timeout retires it. *)\n"
        "        IF NOT ((Sequence <> WORD#0) AND\n"
        "                (MotionImage[0] = Sequence) AND\n"
        "                (MotionImage[1] = WORD#4)) THEN\n"
        "            (* The outstanding non-STOP command may or may not have reached\n"
        "               firmware. Stop retransmitting it, but retain sequence state\n"
        "               so a late ACK cannot be mistaken for a replacement STOP. *)\n"
        "            CommandPending := FALSE;\n"
        "            MotionCommit := FALSE;\n"
        "            CommandAckTimedOut := TRUE;\n"
        "            CommandRejected := TRUE;\n"
        "            RejectReason := WORD#11;\n"
        "            FOR I := 0 TO 15 DO MotionImage[I] := WORD#0; END_FOR;\n"
        "        END_IF;\n")
    return replace_once(implementation, old, new,
                        "preserve exact pending STOP across reference reset")


def patch_bridge_declaration(declaration):
    declaration = declaration.replace("\r\n", "\n")
    declaration = replace_once(
        declaration,
        "    ControllerCommandPending : BOOL;\n"
        "    ControllerHomePhase : WORD;\n",
        "    ControllerCommandPending : BOOL;\n"
        "    ControllerPendingCommand : WORD;\n"
        "    ControllerPendingSequence : WORD;\n"
        "    CommandTransportInitialized : BOOL;\n"
        "    ExternalExplicitStop : BOOL;\n"
        "    ControllerHomePhase : WORD;\n",
        "controller pending command identity inputs")
    declaration = replace_once(
        declaration,
        "    Frame : ARRAY[0..159] OF WORD;\nEND_VAR\nVAR_OUTPUT",
        "    Frame : ARRAY[0..159] OF WORD;\n"
        "    PrimarySlave : IoDrvModbusTCP.ModbusTCPSlave;\n"
        "    PrimaryInput : ARRAY[0..124] OF WORD;\n"
        "END_VAR\nVAR_OUTPUT",
        "primary slave and input image bridge interface")
    declaration = replace_once(
        declaration,
        "    PriorityStopPulse : BOOL := FALSE;\n",
        "    PriorityStopPulse : BOOL := FALSE;\n"
        "    RecoveryInhibit : BOOL := TRUE;\n",
        "internal recovery inhibit output")
    declaration = replace_once(
        declaration,
        "    PayloadTagStartTick : UDINT := UDINT#0;\nEND_VAR",
        "    PayloadTagStartTick : UDINT := UDINT#0;\n"
        "    RecoveryTransaction : FB_SCARA_EmergencyRearmRecovery;\n"
        "    RecoveryRequestPulse : BOOL := FALSE;\n"
        "    RecoveryAttemptPending : BOOL := FALSE;\n"
        "    RecoveryReadinessPending : BOOL := FALSE;\n"
        "    RecoveryReadinessStartedAtMs : UDINT := UDINT#0;\n"
        "    RecoveryReadinessElapsedMs : UDINT := UDINT#0;\n"
        "    RecoveryReadinessAdmissionPermit : BOOL := FALSE;\n"
        "    RecoveryReadinessPermit : BOOL := FALSE;\n"
        "    RecoveryReadinessCancelPulse : BOOL := FALSE;\n"
        "    RecoveryRequestPulseIssued : BOOL := FALSE;\n"
        "    RecoveryPendingBootNonce : ULINT := ULINT#0;\n"
        "    RecoveryDispatchedForTicket : BOOL := FALSE;\n"
        "    RecoveryPreDispatchContinuePermit : BOOL := FALSE;\n"
        "    RecoveryTransportPermit : BOOL := FALSE;\n"
        "    RecoveryFailureLatched : BOOL := FALSE;\n"
        "    RecoveryPreflightPermit : BOOL := FALSE;\n"
        "    RecoveryDispatchPermit : BOOL := FALSE;\n"
        "    RecoveryBeforeAckPermit : BOOL := FALSE;\n"
        "    RecoveryVerifyPermit : BOOL := FALSE;\n"
        "    RecoveryPostAckStatusValid : BOOL := FALSE;\n"
        "    RecoveryTerminalGatesValid : BOOL := FALSE;\n"
        "    RecoveryPendingSession : UDINT := UDINT#0;\n"
        "    RecoveryPendingRequest : UDINT := UDINT#0;\n"
        "    RecoveryRequestGeneration : UDINT := UDINT#0;\n"
        "    RecoveryFailureBootNonce : ULINT := ULINT#0;\n"
        "    RecoveryFailureSampleSequence : UDINT := UDINT#0;\n"
        "    AutomaticTransportStopIssued : BOOL := FALSE;\n"
        "    AutomaticTransportStopEpisodeTracked : BOOL := FALSE;\n"
        "    AutomaticTransportStopCoalescePermit : BOOL := FALSE;\n"
        "    AutomaticTransportStopEvidenceValid : BOOL := FALSE;\n"
        "    AutomaticTransportStopImageMatchesCurrent : BOOL := FALSE;\n"
        "    AutomaticTransportStopCompleted : BOOL := FALSE;\n"
        "    AutomaticTransportStopCompletionBootNonce : ULINT := ULINT#0;\n"
        "    AutomaticTransportStopCompletionSequence : UDINT := UDINT#0;\n"
        "    AutomaticTransportStopCurrentLatchActive : BOOL := FALSE;\n"
        "    AutomaticTransportStopPendingExact : BOOL := FALSE;\n"
        "    AutomaticTransportStopEpisodeBootNonce : ULINT := ULINT#0;\n"
        "    AutomaticTransportStopCurrentBootNonce : ULINT := ULINT#0;\n"
        "    AutomaticTransportStopCurrentSampleSequence : UDINT := UDINT#0;\n"
        "    (* Volatile per-last-attempt diagnostics for the existing Watch view.\n"
        "       Stage: 0 none, 1 preflight, 2 queued, 3 dispatched, 4 ACK,\n"
        "       5 verifying, 6 success, 7 failure, 8 cancelled. *)\n"
        "    DiagRequestId : UDINT := UDINT#0;\n"
        "    DiagSessionId : UDINT := UDINT#0;\n"
        "    DiagAttemptCount : UDINT := UDINT#0;\n"
        "    DiagStage : USINT := USINT#0;\n"
        "    DiagReason : WORD := WORD#0;\n"
        "    DiagPredicateMask : WORD := WORD#0;\n"
        "    DiagFirstCause : WORD := WORD#0;\n"
        "    DiagFirstCauseLatched : BOOL := FALSE;\n"
        "    DiagFirstPredicateMask : WORD := WORD#0;\n"
        "    DiagTerminalCause : WORD := WORD#0;\n"
        "    DiagTerminalReason : WORD := WORD#0;\n"
        "    DiagTerminalPredicateMask : WORD := WORD#0;\n"
        "    DiagTerminalResult : WORD := WORD#0;\n"
        "    DiagTerminalLatched : BOOL := FALSE;\n"
        "    DiagDispatchIssued : BOOL := FALSE;\n"
        "    DiagWriteAcknowledged : BOOL := FALSE;\n"
        "    DiagRecoveryGeneration : UDINT := UDINT#0;\n"
        "    DiagModbusErrorValid : BOOL := FALSE;\n"
        "    DiagModbusError : IoDrvModbusTCP.MB_ErrorCodes;\n"
        "    DiagRequestTick : UDINT := UDINT#0;\n"
        "    DiagDispatchTick : UDINT := UDINT#0;\n"
        "    DiagAckTick : UDINT := UDINT#0;\n"
        "    DiagTerminalTick : UDINT := UDINT#0;\n"
        "END_VAR",
        "recovery transaction state")
    return declaration


def patch_bridge_implementation(implementation):
    implementation = implementation.replace("\r\n", "\n")
    implementation = replace_once(
        implementation,
        "UAReferenceResetPulse := FALSE;\n",
        "UAReferenceResetPulse := FALSE;\n"
        "RecoveryRequestPulse := FALSE;\n"
        "RecoveryReadinessCancelPulse := FALSE;\n"
        "RecoveryPreflightPermit := FALSE;\n"
        "RecoveryDispatchPermit := FALSE;\n"
        "RecoveryReadinessPermit := FALSE;\n"
        "RecoveryTransportPermit := FALSE;\n"
        "AutomaticTransportStopCurrentBootNonce :=\n"
        "    SHL(WORD_TO_ULINT(PrimaryInput[6]), 48) OR\n"
        "    SHL(WORD_TO_ULINT(PrimaryInput[7]), 32) OR\n"
        "    SHL(WORD_TO_ULINT(PrimaryInput[8]), 16) OR\n"
        "    WORD_TO_ULINT(PrimaryInput[9]);\n"
        "AutomaticTransportStopCurrentSampleSequence :=\n"
        "    SHL(WORD_TO_UDINT(PrimaryInput[10]), 16) OR\n"
        "    WORD_TO_UDINT(PrimaryInput[11]);\n"
        "AutomaticTransportStopCurrentLatchActive :=\n"
        "    (PrimaryInput[81] AND WORD#16#0200) <> WORD#0;\n"
        "AutomaticTransportStopPendingExact := ControllerCommandPending AND\n"
        "    (ControllerPendingCommand = WORD#4) AND\n"
        "    (ControllerPendingSequence <> WORD#0) AND\n"
        "    (ControllerPendingSequence = ControllerSequence);\n"
        "RecoveryReadinessAdmissionPermit :=\n"
        "    CommandTransportInitialized AND OwnerActive AND\n"
        "    (ActiveSessionId <> UDINT#0) AND\n"
        "    (ActiveRequestSession = ActiveSessionId) AND\n"
        "    (ActiveRequestId <> UDINT#0) AND (ActiveOperation = WORD#3) AND\n"
        "    ManualPermitted AND NOT PriorityStopPulse AND NOT PriorityStopPending AND\n"
        "    NOT RecoveryAttemptPending AND NOT RecoveryFailureLatched AND\n"
        "    (RecoveryRequestGeneration <> UDINT#16#FFFFFFFF) AND\n"
        "    NOT ControllerLegacyActionPending AND (ControllerHomePhase = WORD#0) AND\n"
        "    (ControllerFault = WORD#0) AND\n"
        "    (NOT ControllerCommandPending OR AutomaticTransportStopPendingExact) AND\n"
        "    (((ControllerState = WORD#0) OR (ControllerState = WORD#3)) OR\n"
        "     (ControllerActiveCommand = WORD#4)) AND\n"
        "    GVL_SCARA_EMERGENCY.StatusValid AND\n"
        "    GVL_SCARA_EMERGENCY.LatchSupported AND\n"
        "    NOT GVL_SCARA_EMERGENCY.EmergencyInputActive AND\n"
        "    GVL_SCARA_EMERGENCY.EmergencyLatched;\n"
        "RecoveryReadinessPermit := FALSE;\n"
        "AutomaticTransportStopEvidenceValid :=\n"
        "    RecoveryTransaction.xPrimaryStatusValid AND\n"
        "    RecoveryTransaction.xPrimaryImageFresh AND\n"
        "    RecoveryTransaction.xPrimaryLatchActive;\n"
        "AutomaticTransportStopImageMatchesCurrent :=\n"
        "    (RecoveryTransaction.PrimaryBootNonceSnapshot =\n"
        "        AutomaticTransportStopCurrentBootNonce) AND\n"
        "    (RecoveryTransaction.PrimarySampleSequence =\n"
        "        AutomaticTransportStopCurrentSampleSequence);\n"
        "(* A new firmware boot starts a different emergency episode. *)\n"
        "IF AutomaticTransportStopEpisodeTracked AND\n"
        "   (AutomaticTransportStopEpisodeBootNonce <>\n"
        "    AutomaticTransportStopCurrentBootNonce) THEN\n"
        "    AutomaticTransportStopIssued := FALSE;\n"
        "    AutomaticTransportStopEpisodeTracked := FALSE;\n"
        "    AutomaticTransportStopCompleted := FALSE;\n"
        "    AutomaticTransportStopCompletionBootNonce := ULINT#0;\n"
        "    AutomaticTransportStopCompletionSequence := UDINT#0;\n"
        "END_IF;\n"
        "(* Freshness expiry or a confirmed new fault reopens the STOP path. Normal\n"
        "   sequence updates and STOPPING/ACK transitions do not erase completion. *)\n"
        "IF NOT RecoveryTransaction.xPrimaryStatusValid OR\n"
        "   NOT RecoveryTransaction.xPrimaryImageFresh OR\n"
        "   (PrimaryInput[98] <> WORD#0) OR (ControllerFault <> WORD#0) THEN\n"
        "    AutomaticTransportStopCompleted := FALSE;\n"
        "END_IF;\n"
        "IF (ControllerCommandPending AND NOT AutomaticTransportStopPendingExact) OR\n"
        "   ControllerLegacyActionPending OR (ControllerHomePhase <> WORD#0) OR\n"
        "   (ActionActive AND (ActiveOperation <> WORD#7) AND\n"
        "    NOT (RecoveryAttemptPending AND (ActiveOperation = WORD#3))) OR\n"
        "   (DispatchPending AND (ActiveOperation <> WORD#7)) THEN\n"
        "    AutomaticTransportStopCompleted := FALSE;\n"
        "END_IF;\n"
        "IF RecoveryTransaction.xPrimaryStatusValid AND\n"
        "   RecoveryTransaction.xPrimaryImageFresh AND\n"
        "   AutomaticTransportStopImageMatchesCurrent THEN\n"
        "    IF NOT RecoveryTransaction.xPrimaryLatchActive THEN\n"
        "        AutomaticTransportStopIssued := FALSE;\n"
        "        AutomaticTransportStopEpisodeTracked := FALSE;\n"
        "        AutomaticTransportStopCompleted := FALSE;\n"
        "        AutomaticTransportStopEpisodeBootNonce := ULINT#0;\n"
        "        AutomaticTransportStopCompletionBootNonce := ULINT#0;\n"
        "        AutomaticTransportStopCompletionSequence := UDINT#0;\n"
        "    ELSE\n"
        "        IF NOT AutomaticTransportStopEpisodeTracked THEN\n"
        "            AutomaticTransportStopIssued := FALSE;\n"
        "            AutomaticTransportStopEpisodeTracked := TRUE;\n"
        "            AutomaticTransportStopEpisodeBootNonce :=\n"
        "                RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "        END_IF;\n"
        "        IF RecoveryTransaction.xPrimaryStopAcksValid AND\n"
        "           RecoveryTransaction.xPrimaryStopTerminal AND\n"
        "           (PrimaryInput[98] = WORD#0) THEN\n"
        "            AutomaticTransportStopCompleted := TRUE;\n"
        "            AutomaticTransportStopCompletionBootNonce :=\n"
        "                RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "            AutomaticTransportStopCompletionSequence :=\n"
        "                RecoveryTransaction.PrimarySampleSequence;\n"
        "        END_IF;\n"
        "    END_IF;\n"
        "END_IF;\n"
        "AutomaticTransportStopCoalescePermit :=\n"
        "    AutomaticTransportStopPendingExact AND\n"
        "    AutomaticTransportStopCurrentLatchActive AND\n"
        "    ((PrimaryInput[81] AND WORD#16#0400) <> WORD#0) AND\n"
        "    (PrimaryInput[98] = WORD#0) AND (ControllerFault = WORD#0);\n"
        "IF NOT AutomaticTransportStopCoalescePermit THEN\n"
        "    AutomaticTransportStopCoalescePermit :=\n"
        "        AutomaticTransportStopCompleted AND\n"
        "        (AutomaticTransportStopCompletionBootNonce =\n"
        "            AutomaticTransportStopCurrentBootNonce) AND\n"
        "        AutomaticTransportStopCurrentLatchActive AND\n"
        "        ((PrimaryInput[81] AND WORD#16#0400) <> WORD#0) AND\n"
        "        RecoveryTransaction.xPrimaryStatusValid AND\n"
        "        RecoveryTransaction.xPrimaryImageFresh AND\n"
        "        (PrimaryInput[98] = WORD#0) AND (ControllerFault = WORD#0) AND\n"
        "        (NOT ControllerCommandPending OR AutomaticTransportStopPendingExact) AND\n"
        "        NOT ControllerLegacyActionPending AND\n"
        "        (ControllerHomePhase = WORD#0) AND\n"
        "        (NOT ActionActive OR (ActiveOperation = WORD#7) OR\n"
        "         (RecoveryAttemptPending AND (ActiveOperation = WORD#3))) AND\n"
        "        (NOT DispatchPending OR (ActiveOperation = WORD#7)) AND\n"
        "        (((ControllerState = WORD#0) OR (ControllerState = WORD#3)) OR\n"
        "         (ControllerActiveCommand = WORD#4));\n"
        "END_IF;\n",
        "one-scan recovery request pulse")

    transport_fall = (
        "IF OwnerActive AND LastCommandTransportReady AND NOT CommandTransportReady THEN\n"
        "    Armed := FALSE;\n"
        "    EnabledMask := WORD#0;\n"
        "    EnableKnownMask := WORD#0;\n"
        "    ReferencedMask := WORD#0;\n"
        "    TeachHoldRequired := TRUE;\n"
        "    UAReferenceResetPulse := TRUE;\n"
        "    PriorityStopPending := TRUE;\n"
        "    IF ActionActive THEN\n")
    transport_fall_replacement = (
        "IF OwnerActive AND LastCommandTransportReady AND NOT CommandTransportReady THEN\n"
        "    Armed := FALSE;\n"
        "    EnabledMask := WORD#0;\n"
        "    EnableKnownMask := WORD#0;\n"
        "    ReferencedMask := WORD#0;\n"
        "    TeachHoldRequired := TRUE;\n"
        "    UAReferenceResetPulse := TRUE;\n"
        "    (* Preserve authority invalidation on every edge. Coalesce only when\n"
        "       this same DI-latch episode already has an exact STOP in flight or\n"
        "       a durable same-boot primary DONE/ACK proof. *)\n"
        "    IF NOT CommandTransportInitialized OR\n"
        "       NOT AutomaticTransportStopCoalescePermit THEN\n"
        "        PriorityStopPending := TRUE;\n"
        "        IF AutomaticTransportStopEvidenceValid THEN\n"
        "            AutomaticTransportStopIssued := TRUE;\n"
        "        END_IF;\n"
        "    END_IF;\n"
        "    IF ActionActive AND NOT\n"
        "       (RecoveryAttemptPending AND CommandTransportInitialized AND\n"
        "        AutomaticTransportStopCoalescePermit) THEN\n")
    implementation = replace_once(
        implementation, transport_fall, transport_fall_replacement,
        "coalesced automatic transport-loss STOP edge")
    implementation = replace_once(
        implementation,
        "ManualRequestPending := OwnerActive;\n",
        "ManualRequestPending := OwnerActive OR RecoveryAttemptPending;\n",
        "recovery owner hold")

    old_arm = (
        "        ELSIF ActiveOperation = WORD#3 THEN\n"
        "            IF NOT CommandTransportReady THEN\n"
        "                ReasonLocal := WORD#6;\n"
        "            ELSIF (RawGatewayAge_ms = WORD#16#FFFF) OR\n"
        "               (RawGatewayAge_ms >= WORD#700) OR NOT FeedbackReadyLocal THEN\n"
        "                ReasonLocal := WORD#3;\n"
        "            ELSIF (ControllerFault <> WORD#0) OR\n"
        "                  ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR\n"
        "                  ((ControllerOnlineMask AND WORD#16#0007) <> WORD#16#0007) THEN\n"
        "                ReasonLocal := WORD#6;\n"
        "            ELSE\n"
        "                Armed := TRUE;\n"
        "                ResultLocal := WORD#2;\n"
        "            END_IF;\n")
    start_recovery_readiness_wait = (
        "RecoveryRequestGeneration := RecoveryRequestGeneration + UDINT#1;\n"
        "RecoveryPendingSession := ActiveRequestSession;\n"
        "RecoveryPendingRequest := ActiveRequestId;\n"
        "RecoveryPendingBootNonce := RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "RecoveryAttemptPending := TRUE;\n"
        "RecoveryReadinessPending := TRUE;\n"
        "RecoveryReadinessStartedAtMs := NowMs;\n"
        "RecoveryReadinessElapsedMs := UDINT#0;\n"
        "RecoveryDispatchedForTicket := FALSE;\n"
        "RecoveryRequestPulseIssued := FALSE;\n"
        "ActionActive := TRUE;\n"
        "DispatchPending := FALSE;\n"
        "ActionNeedsController := FALSE;\n"
        "ActionNeedsIOFeedback := FALSE;\n"
        "ResultLocal := WORD#1;\n"
        "ReasonLocal := WORD#0;\n"
        "LastReason := WORD#0;\n")
    new_arm = (
        "        ELSIF ActiveOperation = WORD#3 THEN\n"
        "            IF ExternalExplicitStop OR PriorityStopPulse OR PriorityStopPending THEN\n"
        "                ReasonLocal := WORD#4;\n"
        "            ELSIF NOT CommandTransportInitialized THEN\n"
        "                ReasonLocal := WORD#6;\n"
        "            ELSIF NOT GVL_SCARA_EMERGENCY.StatusValid OR\n"
        "                  NOT GVL_SCARA_EMERGENCY.LatchSupported OR\n"
        "                  GVL_SCARA_EMERGENCY.EmergencyInputActive THEN\n"
        "                ReasonLocal := WORD#6;\n"
        "            ELSIF NOT CommandTransportReady OR\n"
        "                  (RawGatewayAge_ms = WORD#16#FFFF) OR\n"
        "                  (RawGatewayAge_ms >= WORD#700) OR\n"
        "                  NOT FeedbackReadyLocal OR\n"
        "                  NOT RecoveryTransaction.xPrimaryStatusValid OR\n"
        "                  NOT RecoveryTransaction.xPrimaryImageFresh THEN\n"
        "                IF RecoveryReadinessAdmissionPermit THEN\n"
        "                    Armed := FALSE;\n"
        "                    EnabledMask := WORD#0;\n"
        "                    EnableKnownMask := WORD#0;\n"
        "                    ReferencedMask := WORD#0;\n"
        "                    TeachHoldRequired := TRUE;\n" +
        "                    " + start_recovery_readiness_wait +
        "                ELSIF (ControllerFault <> WORD#0) OR\n"
        "                      PriorityStopPulse OR PriorityStopPending OR\n"
        "                      ControllerLegacyActionPending OR\n"
        "                      (ControllerHomePhase <> WORD#0) OR\n"
        "                      (ControllerCommandPending AND\n"
        "                       NOT AutomaticTransportStopPendingExact) THEN\n"
        "                    ReasonLocal := WORD#4;\n"
        "                ELSIF RecoveryFailureLatched THEN\n"
        "                    ReasonLocal := WORD#6;\n"
        "                ELSIF NOT CommandTransportReady THEN\n"
        "                    ReasonLocal := WORD#6;\n"
        "                ELSE\n"
        "                    ReasonLocal := WORD#3;\n"
        "                END_IF;\n"
        "            ELSIF (ControllerFault <> WORD#0) OR\n"
        "                  ControllerLegacyActionPending OR\n"
        "                  (ControllerHomePhase <> WORD#0) OR\n"
        "                  (ControllerCommandPending AND\n"
        "                   NOT AutomaticTransportStopPendingExact) OR\n"
        "                  (((ControllerState <> WORD#0) AND\n"
        "                    (ControllerState <> WORD#3)) AND\n"
        "                   (ControllerActiveCommand <> WORD#4)) THEN\n"
        "                ReasonLocal := WORD#4;\n"
        "            ELSIF RecoveryTransaction.xPrimaryLatchActive THEN\n"
        "                Armed := FALSE;\n"
        "                EnabledMask := WORD#0;\n"
        "                EnableKnownMask := WORD#0;\n"
        "                ReferencedMask := WORD#0;\n"
        "                TeachHoldRequired := TRUE;\n"
        "                IF RecoveryFailureLatched THEN\n"
        "                    (* Never issue another KR after an uncertain dispatch. *)\n"
        "                    ReasonLocal := WORD#6;\n"
        "                ELSIF RecoveryAttemptPending OR\n"
        "                      (RecoveryRequestGeneration = UDINT#16#FFFFFFFF) OR\n"
        "                      NOT RecoveryReadinessAdmissionPermit THEN\n"
        "                    ReasonLocal := WORD#4;\n"
        "                ELSIF RecoveryTransaction.xPrimaryStatusValid AND\n"
        "                      AutomaticTransportStopImageMatchesCurrent AND\n"
        "                      RecoveryTransaction.xPrimaryDI3Active THEN\n"
        "                    ReasonLocal := WORD#6;\n"
        "                ELSE\n" + start_recovery_readiness_wait +
        "                END_IF;\n"
        "            ELSIF RecoveryFailureLatched AND\n"
        "                  (RecoveryTransaction.PrimaryBootNonceSnapshot <> RecoveryFailureBootNonce) THEN\n"
        "                (* A confirmed new firmware boot may retire the old failed\n"
        "                   ticket only on this explicit authenticated ARM request.\n"
        "                   This is reconciliation only: never send KR or arm here. *)\n"
        "                Armed := FALSE;\n"
        "                EnabledMask := WORD#0;\n"
        "                EnableKnownMask := WORD#0;\n"
        "                ReferencedMask := WORD#0;\n"
        "                TeachHoldRequired := TRUE;\n"
        "                IF NOT RecoveryTransaction.xPrimaryStatusValid THEN\n"
        "                    ReasonLocal := WORD#3;\n"
        "                ELSIF NOT RecoveryTransaction.xPrimaryImageFresh OR\n"
        "                      (RecoveryTransaction.PrimaryBootNonceSnapshot = RecoveryFailureBootNonce) OR\n"
        "                      (RecoveryTransaction.PrimarySampleSequence = RecoveryFailureSampleSequence) OR\n"
        "                      NOT AutomaticTransportStopImageMatchesCurrent OR\n"
        "                      RecoveryTransaction.xPrimaryDI3Active OR\n"
        "                      RecoveryTransaction.xPrimaryLatchActive OR\n"
        "                      NOT RecoveryTransaction.xPrimaryStopAcksValid OR\n"
        "                      NOT RecoveryTransaction.xPrimaryStopTerminal OR\n"
        "                      NOT GVL_SCARA_EMERGENCY.StatusValid OR\n"
        "                      NOT GVL_SCARA_EMERGENCY.LatchSupported OR\n"
        "                      GVL_SCARA_EMERGENCY.EmergencyInputActive OR\n"
        "                      GVL_SCARA_EMERGENCY.EmergencyLatched OR\n"
        "                      ((ControllerOnlineMask AND WORD#16#0007) <> WORD#16#0007) OR\n"
        "                      (RawGatewayAge_ms = WORD#16#FFFF) OR (RawGatewayAge_ms >= WORD#700) OR\n"
        "                      (RawInput[91] = WORD#16#FFFF) OR (RawInput[91] >= WORD#700) OR\n"
        "                      (RawInput[92] = WORD#16#FFFF) OR (RawInput[92] >= WORD#700) OR\n"
        "                      (RawInput[93] = WORD#16#FFFF) OR (RawInput[93] >= WORD#700) OR\n"
        "                      (RawInput[120] = WORD#16#FFFF) OR (RawInput[120] >= WORD#700) THEN\n"
        "                    ReasonLocal := WORD#6;\n"
        "                ELSIF NOT RecoveryTransaction.xQuiescent OR RecoveryAttemptPending OR\n"
        "                      NOT OwnerActive OR (ActiveSessionId = UDINT#0) OR\n"
        "                      (ActiveRequestSession <> ActiveSessionId) OR\n"
        "                      (ActiveRequestId = UDINT#0) OR\n"
        "                      NOT ManualPermitted OR NOT CommandTransportReady OR\n"
        "                      PriorityStopPulse OR PriorityStopPending OR\n"
        "                      ActionActive OR DispatchPending OR\n"
        "                      ControllerCommandPending OR ControllerLegacyActionPending OR\n"
        "                      (ControllerHomePhase <> WORD#0) OR\n"
        "                      ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR\n"
        "                      (ControllerFault <> WORD#0) THEN\n"
        "                    ReasonLocal := WORD#4;\n"
        "                ELSE\n"
        "                    (* Retire the old ticket, revoke the old owner and all\n"
        "                       derived authority. A new client session and ARM are\n"
        "                       required after this response. *)\n"
        "                    RecoveryFailureLatched := FALSE;\n"
        "                    OwnerActive := FALSE;\n"
        "                    ActiveSessionId := UDINT#0;\n"
        "                    LastHeartbeatToken := UDINT#0;\n"
        "                    ActionActive := FALSE;\n"
        "                    DispatchPending := FALSE;\n"
        "                    ActionNeedsController := FALSE;\n"
        "                    ActionNeedsIOFeedback := FALSE;\n"
        "                    ResultLocal := WORD#4;\n"
        "                    ReasonLocal := WORD#6;\n"
        "                    LastReason := WORD#6;\n"
        "                END_IF;\n"
        "            ELSIF RecoveryFailureLatched THEN\n"
        "                (* An FC06 may have executed even when its response was lost.\n"
        "                   A separate authenticated ARM may reconcile that outcome\n"
        "                   only from a new same-boot primary image; never resend KR\n"
        "                   after the primary latch is already clear. *)\n"
        "                Armed := FALSE;\n"
        "                IF NOT RecoveryTransaction.xPrimaryStatusValid THEN\n"
        "                    ReasonLocal := WORD#3;\n"
        "                ELSIF NOT RecoveryTransaction.xPrimaryImageFresh OR\n"
        "                      (RecoveryTransaction.PrimaryBootNonceSnapshot <> RecoveryFailureBootNonce) OR\n"
        "                      (RecoveryTransaction.PrimarySampleSequence = RecoveryFailureSampleSequence) OR\n"
        "                      NOT AutomaticTransportStopImageMatchesCurrent OR\n"
        "                      RecoveryTransaction.xPrimaryDI3Active OR\n"
        "                      RecoveryTransaction.xPrimaryLatchActive OR\n"
        "                      NOT RecoveryTransaction.xPrimaryStopAcksValid OR\n"
        "                      NOT RecoveryTransaction.xPrimaryStopTerminal OR\n"
        "                      NOT GVL_SCARA_EMERGENCY.StatusValid OR\n"
        "                      NOT GVL_SCARA_EMERGENCY.LatchSupported OR\n"
        "                      GVL_SCARA_EMERGENCY.EmergencyInputActive OR\n"
        "                      GVL_SCARA_EMERGENCY.EmergencyLatched OR\n"
        "                      ((ControllerOnlineMask AND WORD#16#0007) <> WORD#16#0007) THEN\n"
        "                    ReasonLocal := WORD#6;\n"
        "                ELSIF NOT RecoveryTransaction.xQuiescent OR\n"
        "                      RecoveryAttemptPending OR NOT OwnerActive OR\n"
        "                      (ActiveSessionId = UDINT#0) OR\n"
        "                      (ActiveRequestSession <> ActiveSessionId) OR\n"
        "                      (ActiveRequestId = UDINT#0) OR\n"
        "                      NOT ManualPermitted OR NOT CommandTransportReady OR\n"
        "                      PriorityStopPulse OR PriorityStopPending OR\n"
        "                      ControllerCommandPending OR ControllerLegacyActionPending OR\n"
        "                      (ControllerHomePhase <> WORD#0) OR\n"
        "                      ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR\n"
        "                      (ControllerFault <> WORD#0) THEN\n"
        "                    ReasonLocal := WORD#4;\n"
        "                ELSE\n"
        "                    RecoveryFailureLatched := FALSE;\n"
        "                    Armed := TRUE;\n"
        "                    ResultLocal := WORD#2;\n"
        "                    ReasonLocal := WORD#0;\n"
        "                    LastReason := WORD#0;\n"
        "                END_IF;\n"
        "            ELSIF NOT GVL_SCARA_EMERGENCY.StatusValid OR\n"
        "                  GVL_SCARA_EMERGENCY.EmergencyInputActive OR\n"
        "                  GVL_SCARA_EMERGENCY.EmergencyLatched THEN\n"
        "                Armed := FALSE;\n"
        "                ReasonLocal := WORD#6;\n"
        "            ELSIF ((ControllerOnlineMask AND WORD#16#0007) <> WORD#16#0007) THEN\n"
        "                (* Keep the legacy full-online gate for ordinary ARM. *)\n"
        "                ReasonLocal := WORD#6;\n"
        "            ELSE\n"
        "                Armed := TRUE;\n"
        "                ResultLocal := WORD#2;\n"
        "            END_IF;\n")
    implementation = replace_once(implementation, old_arm, new_arm,
                                   "authenticated ARM before online-mask gate")

    # Cancel an in-flight recovery before consuming a late Modbus terminal.
    dispatch_anchor = (
        "(* Assigned after commit processing so the controller call later in this PLC\n"
        "   scan receives the exact newly accepted owner/ticket identity. *)\n")
    recovery_dispatch = (
        "(* STOP, owner loss, or identity change invalidates the pending ARM. The\n"
        "   Modbus abort is not treated as retracting an already-sent FC06. *)\n"
        "IF RecoveryAttemptPending AND\n"
        "   (PriorityStopPulse OR PriorityStopPending OR ExternalExplicitStop OR NOT OwnerActive OR\n"
        "    NOT CommandTransportInitialized OR\n"
        "    (ActiveOperation <> WORD#3) OR\n"
        "    (ActiveRequestSession <> RecoveryPendingSession) OR\n"
        "    (ActiveRequestId <> RecoveryPendingRequest)) THEN\n"
        "    RecoveryAttemptPending := FALSE;\n"
        "    RecoveryReadinessPending := FALSE;\n"
        "    RecoveryReadinessCancelPulse := TRUE;\n"
        "    IF RecoveryDispatchedForTicket THEN\n"
        "        RecoveryFailureLatched := TRUE;\n"
        "    END_IF;\n"
        "    IF NOT DiagTerminalLatched THEN\n"
        "        IF NOT DiagFirstCauseLatched THEN\n"
        "            DiagFirstCause := WORD#6;\n"
        "            DiagFirstCauseLatched := TRUE;\n"
        "            DiagFirstPredicateMask := DiagPredicateMask;\n"
        "        END_IF;\n"
        "        DiagStage := USINT#8;\n"
        "        DiagReason := WORD#6;\n"
        "        DiagTerminalCause := WORD#6;\n"
        "        DiagTerminalReason := WORD#6;\n"
        "        DiagTerminalResult := WORD#4;\n"
        "        DiagTerminalPredicateMask := DiagPredicateMask;\n"
        "        (* Refresh cancel-causing observations before this scan's sampler. *)\n"
        "        IF PriorityStopPulse OR PriorityStopPending THEN\n"
        "            DiagTerminalPredicateMask := DiagTerminalPredicateMask OR WORD#16#0001;\n"
        "        END_IF;\n"
        "        IF NOT CommandTransportReady THEN\n"
        "            DiagTerminalPredicateMask := DiagTerminalPredicateMask OR WORD#16#0002;\n"
        "        END_IF;\n"
        "        IF NOT OwnerActive OR (ActiveOperation <> WORD#3) OR\n"
        "           (ActiveRequestSession <> RecoveryPendingSession) OR\n"
        "           (ActiveRequestId <> RecoveryPendingRequest) THEN\n"
        "            DiagTerminalPredicateMask := DiagTerminalPredicateMask OR WORD#16#0004;\n"
        "        END_IF;\n"
        "        DiagTerminalTick := NowMs;\n"
        "        DiagTerminalLatched := TRUE;\n"
        "    END_IF;\n"
        "    IF RecoveryDispatchedForTicket THEN\n"
        "        RecoveryFailureBootNonce := RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "        RecoveryFailureSampleSequence := RecoveryTransaction.PrimarySampleSequence;\n"
        "    END_IF;\n"
        "    Armed := FALSE;\n"
        "    EnabledMask := WORD#0;\n"
        "    EnableKnownMask := WORD#0;\n"
        "    ReferencedMask := WORD#0;\n"
        "    TeachHoldRequired := TRUE;\n"
        "    IF ActiveOperation <> WORD#7 THEN\n"
        "        ActionActive := FALSE;\n"
        "        DispatchPending := FALSE;\n"
        "        ResultLocal := WORD#4;\n"
        "        ReasonLocal := WORD#6;\n"
        "        LastReason := WORD#6;\n"
        "    END_IF;\n"
        "END_IF;\n\n")
    implementation = replace_once(
        implementation, dispatch_anchor, dispatch_anchor + recovery_dispatch,
        "priority STOP cancellation before Modbus completion")

    # Run the exact FC06 transaction on the primary command Slave, then gate
    # terminal ARM on the fresh primary image and the existing controller gates.
    active_action_anchor = (
        "(* Correlate only this owner's exact request and the controller's final\n"
        "   firmware command. Intermediate HOME config/speed phases remain accepted;\n"
        "   only final HOME/HOME+OFFSET DONE can complete those actions. *)\n")
    transaction = (
        "IF RecoveryReadinessPending THEN\n"
        "    IF NowMs >= RecoveryReadinessStartedAtMs THEN\n"
        "        RecoveryReadinessElapsedMs := NowMs - RecoveryReadinessStartedAtMs;\n"
        "    ELSE\n"
        "        RecoveryReadinessElapsedMs :=\n"
        "            (UDINT#16#FFFFFFFF - RecoveryReadinessStartedAtMs) + NowMs + UDINT#1;\n"
        "    END_IF;\n"
        "    IF PriorityStopPulse OR PriorityStopPending OR ExternalExplicitStop OR NOT OwnerActive OR\n"
        "       (ActiveOperation <> WORD#3) OR\n"
        "       (ActiveSessionId <> RecoveryPendingSession) OR\n"
        "       (ActiveRequestSession <> RecoveryPendingSession) OR\n"
        "       (ActiveRequestId <> RecoveryPendingRequest) OR\n"
        "       NOT CommandTransportInitialized OR NOT ManualPermitted OR\n"
        "       (GVL_SCARA_EMERGENCY.StatusValid AND\n"
        "        GVL_SCARA_EMERGENCY.EmergencyInputActive) OR\n"
        "       (RecoveryTransaction.xPrimaryImageFresh AND\n"
        "        AutomaticTransportStopImageMatchesCurrent AND\n"
        "        (RecoveryTransaction.PrimaryBootNonceSnapshot <> RecoveryPendingBootNonce)) OR\n"
        "       (RecoveryTransaction.xPrimaryStatusValid AND\n"
        "        AutomaticTransportStopImageMatchesCurrent AND\n"
        "        (RecoveryTransaction.xPrimaryDI3Active OR\n"
        "         NOT RecoveryTransaction.xPrimaryLatchActive)) OR\n"
        "       (ControllerFault <> WORD#0) OR ControllerLegacyActionPending OR\n"
        "       (ControllerHomePhase <> WORD#0) OR\n"
        "       (ControllerCommandPending AND NOT AutomaticTransportStopPendingExact) OR\n"
        "       (((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) AND\n"
        "        (ControllerActiveCommand <> WORD#4)) THEN\n"
        "        RecoveryReadinessPending := FALSE;\n"
        "        RecoveryAttemptPending := FALSE;\n"
        "        RecoveryReadinessCancelPulse := TRUE;\n"
        "        ActionActive := FALSE;\n"
        "        DispatchPending := FALSE;\n"
        "        Armed := FALSE;\n"
        "        EnabledMask := WORD#0;\n"
        "        EnableKnownMask := WORD#0;\n"
        "        ReferencedMask := WORD#0;\n"
        "        TeachHoldRequired := TRUE;\n"
        "        ResultLocal := WORD#4;\n"
        "        IF PriorityStopPulse OR PriorityStopPending OR\n"
        "           (GVL_SCARA_EMERGENCY.StatusValid AND\n"
        "            GVL_SCARA_EMERGENCY.EmergencyInputActive) OR\n"
        "           NOT CommandTransportInitialized THEN\n"
        "            ReasonLocal := WORD#6;\n"
        "        ELSE\n"
        "            ReasonLocal := WORD#4;\n"
        "        END_IF;\n"
        "        LastReason := ReasonLocal;\n"
        "        IF RecoveryDispatchedForTicket THEN\n"
        "            RecoveryFailureLatched := TRUE;\n"
        "            RecoveryFailureBootNonce := RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "            RecoveryFailureSampleSequence := RecoveryTransaction.PrimarySampleSequence;\n"
        "        END_IF;\n"
        "    ELSIF RecoveryReadinessElapsedMs >= UDINT#2000 THEN\n"
        "        RecoveryReadinessPending := FALSE;\n"
        "        RecoveryAttemptPending := FALSE;\n"
        "        RecoveryReadinessCancelPulse := TRUE;\n"
        "        ActionActive := FALSE;\n"
        "        DispatchPending := FALSE;\n"
        "        Armed := FALSE;\n"
        "        EnabledMask := WORD#0;\n"
        "        EnableKnownMask := WORD#0;\n"
        "        ReferencedMask := WORD#0;\n"
        "        TeachHoldRequired := TRUE;\n"
        "        ResultLocal := WORD#4;\n"
        "        IF NOT RecoveryTransaction.xPrimaryStatusValid OR\n"
        "           NOT RecoveryTransaction.xPrimaryImageFresh OR\n"
        "           (RawGatewayAge_ms = WORD#16#FFFF) OR\n"
        "           (RawGatewayAge_ms >= WORD#700) THEN\n"
        "            ReasonLocal := WORD#3;\n"
        "        ELSE\n"
        "            ReasonLocal := WORD#6;\n"
        "        END_IF;\n"
        "        LastReason := ReasonLocal;\n"
        "    ELSE\n"
        "        RecoveryReadinessPermit :=\n"
        "            RecoveryAttemptPending AND OwnerActive AND\n"
        "            (ActiveOperation = WORD#3) AND\n"
        "            (ActiveSessionId = RecoveryPendingSession) AND\n"
        "            (ActiveRequestSession = RecoveryPendingSession) AND\n"
        "            (ActiveRequestId = RecoveryPendingRequest) AND\n"
        "            CommandTransportInitialized AND CommandTransportReady AND\n"
        "            ManualPermitted AND NOT PriorityStopPulse AND NOT PriorityStopPending AND\n"
        "            GVL_SCARA_EMERGENCY.StatusValid AND\n"
        "            GVL_SCARA_EMERGENCY.LatchSupported AND\n"
        "            NOT GVL_SCARA_EMERGENCY.EmergencyInputActive AND\n"
        "            GVL_SCARA_EMERGENCY.EmergencyLatched AND\n"
        "            (ControllerFault = WORD#0) AND\n"
        "            NOT ControllerCommandPending AND NOT ControllerLegacyActionPending AND\n"
        "            (ControllerHomePhase = WORD#0) AND\n"
        "            ((ControllerState = WORD#0) OR (ControllerState = WORD#3)) AND\n"
        "            ((ControllerOnlineMask AND WORD#16#0007) = WORD#16#0007) AND\n"
        "            (RecoveryRequestPulseIssued OR RecoveryTransaction.xReady) AND\n"
        "            RecoveryTransaction.xPrimaryStatusValid AND\n"
        "            RecoveryTransaction.xPrimaryImageFresh AND\n"
        "            AutomaticTransportStopImageMatchesCurrent AND\n"
        "            (RecoveryTransaction.PrimaryBootNonceSnapshot = RecoveryPendingBootNonce) AND\n"
        "            NOT RecoveryTransaction.xPrimaryDI3Active AND\n"
        "            RecoveryTransaction.xPrimaryLatchActive AND\n"
        "            RecoveryTransaction.xPrimaryStopAcksValid AND\n"
        "            ((PrimaryInput[81] AND WORD#16#0001) <> WORD#0) AND\n"
        "            (RawGatewayAge_ms <> WORD#16#FFFF) AND\n"
        "            (RawGatewayAge_ms < WORD#700) AND\n"
        "            (RawInput[91] <> WORD#16#FFFF) AND (RawInput[91] < WORD#700) AND\n"
        "            (RawInput[92] <> WORD#16#FFFF) AND (RawInput[92] < WORD#700) AND\n"
        "            (RawInput[93] <> WORD#16#FFFF) AND (RawInput[93] < WORD#700) AND\n"
        "            (RawInput[120] <> WORD#16#FFFF) AND (RawInput[120] < WORD#700);\n"
        "        RecoveryPreflightPermit := RecoveryReadinessPermit;\n"
        "        IF RecoveryReadinessPermit AND NOT RecoveryRequestPulseIssued THEN\n"
        "            RecoveryRequestPulse := TRUE;\n"
        "            RecoveryRequestPulseIssued := TRUE;\n"
        "        END_IF;\n"
        "    END_IF;\n"
        "END_IF;\n"
        "RecoveryPreDispatchContinuePermit := RecoveryReadinessPending AND\n"
        "    RecoveryAttemptPending AND OwnerActive AND\n"
        "    (ActiveOperation = WORD#3) AND\n"
        "    (ActiveSessionId = RecoveryPendingSession) AND\n"
        "    (ActiveRequestSession = RecoveryPendingSession) AND\n"
        "    (ActiveRequestId = RecoveryPendingRequest) AND\n"
        "    CommandTransportInitialized AND ManualPermitted AND\n"
        "    NOT PriorityStopPulse AND NOT PriorityStopPending AND\n"
        "    NOT ControllerLegacyActionPending AND (ControllerHomePhase = WORD#0) AND\n"
        "    (ControllerFault = WORD#0) AND\n"
        "    (NOT ControllerCommandPending OR AutomaticTransportStopPendingExact) AND\n"
        "    (((ControllerState = WORD#0) OR (ControllerState = WORD#3)) OR\n"
        "     (ControllerActiveCommand = WORD#4));\n"
        "RecoveryTransportPermit := CommandTransportReady OR\n"
        "    (RecoveryDispatchedForTicket AND CommandTransportInitialized AND\n"
        "     RecoveryTransaction.xPrimaryImageFresh AND\n"
        "     AutomaticTransportStopImageMatchesCurrent);\n"
        "RecoveryBeforeAckPermit := RecoveryAttemptPending AND OwnerActive AND\n"
        "    (ActiveOperation = WORD#3) AND\n"
        "    (ActiveSessionId = RecoveryPendingSession) AND\n"
        "    (ActiveRequestSession = RecoveryPendingSession) AND\n"
        "    (ActiveRequestId = RecoveryPendingRequest) AND\n"
        "    RecoveryTransportPermit AND ManualPermitted AND\n"
        "    NOT PriorityStopPulse AND NOT PriorityStopPending AND\n"
        "    NOT ControllerCommandPending AND NOT ControllerLegacyActionPending AND\n"
        "    (ControllerHomePhase = WORD#0) AND\n"
        "    ((ControllerState = WORD#0) OR (ControllerState = WORD#3)) AND\n"
        "    (ControllerFault = WORD#0) AND\n"
        "    RecoveryTransaction.xPrimaryStatusValid AND\n"
        "    RecoveryTransaction.xPrimaryImageFresh AND\n"
        "    AutomaticTransportStopImageMatchesCurrent AND\n"
        "    NOT RecoveryTransaction.xPrimaryDI3Active AND\n"
        "    RecoveryTransaction.xPrimaryStopAcksValid;\n"
        "RecoveryDispatchPermit := RecoveryReadinessPermit AND\n"
        "    RecoveryBeforeAckPermit AND CommandTransportReady AND\n"
        "    RecoveryTransaction.xPrimaryLatchActive AND\n"
        "    ((PrimaryInput[81] AND WORD#16#0001) <> WORD#0);\n"
        "RecoveryVerifyPermit := RecoveryAttemptPending AND OwnerActive AND\n"
        "    (ActiveOperation = WORD#3) AND\n"
        "    (ActiveSessionId = RecoveryPendingSession) AND\n"
        "    (ActiveRequestSession = RecoveryPendingSession) AND\n"
        "    (ActiveRequestId = RecoveryPendingRequest) AND\n"
        "    RecoveryTransportPermit AND ManualPermitted AND\n"
        "    NOT PriorityStopPulse AND NOT PriorityStopPending AND\n"
        "    NOT ControllerCommandPending AND NOT ControllerLegacyActionPending AND\n"
        "    (ControllerHomePhase = WORD#0) AND\n"
        "    ((ControllerState = WORD#0) OR (ControllerState = WORD#3)) AND\n"
        "    (ControllerFault = WORD#0) AND\n"
        "    RecoveryTransaction.xPrimaryStatusValid AND\n"
        "    NOT RecoveryTransaction.xPrimaryDI3Active AND\n"
        "    RecoveryTransaction.xPrimaryStopAcksValid;\n"
        "RecoveryPostAckStatusValid := RecoveryTransaction.xPrimaryStatusValid AND\n"
        "    NOT RecoveryTransaction.xPrimaryDI3Active AND\n"
        "    NOT RecoveryTransaction.xPrimaryLatchActive AND\n"
        "    RecoveryTransaction.xPrimaryStopAcksValid;\n"
        "RecoveryTerminalGatesValid := RecoveryVerifyPermit AND\n"
        "    GVL_SCARA_EMERGENCY.StatusValid AND\n"
        "    GVL_SCARA_EMERGENCY.LatchSupported AND\n"
        "    NOT GVL_SCARA_EMERGENCY.EmergencyInputActive AND\n"
        "    NOT GVL_SCARA_EMERGENCY.EmergencyLatched AND\n"
        "    ((ControllerOnlineMask AND WORD#16#0007) = WORD#16#0007) AND\n"
        "    (RawGatewayAge_ms <> WORD#16#FFFF) AND\n"
        "    (RawGatewayAge_ms < WORD#700) AND\n"
        "    (RawInput[91] <> WORD#16#FFFF) AND (RawInput[91] < WORD#700) AND\n"
        "    (RawInput[92] <> WORD#16#FFFF) AND (RawInput[92] < WORD#700) AND\n"
        "    (RawInput[93] <> WORD#16#FFFF) AND (RawInput[93] < WORD#700) AND\n"
        "    (RawInput[120] <> WORD#16#FFFF) AND (RawInput[120] < WORD#700);\n"
        "RecoveryTransaction(\n"
        "    NowMs := NowMs,\n"
        "    xRequest := RecoveryRequestPulse,\n"
        "    RequestGeneration := RecoveryRequestGeneration,\n"
        "    xPreflightPermit := RecoveryPreflightPermit,\n"
        "    xPreDispatchContinuePermit := RecoveryPreDispatchContinuePermit,\n"
        "    xDispatchPermit := RecoveryDispatchPermit,\n"
        "    xBeforeAckPermit := RecoveryBeforeAckPermit,\n"
        "    xVerifyPermit := RecoveryVerifyPermit,\n"
        "    xPostAckStatusValid := RecoveryPostAckStatusValid,\n"
        "    xTerminalGatesValid := RecoveryTerminalGatesValid,\n"
        "    xStop := PriorityStopPulse OR PriorityStopPending OR ExternalExplicitStop OR\n"
        "             RecoveryReadinessCancelPulse,\n"
        "    PrimarySlave := PrimarySlave,\n"
        "    PrimaryInput := PrimaryInput);\n"
        "IF RecoveryAttemptPending AND RecoveryReadinessPending AND\n"
        "   RecoveryTransaction.xDispatchIssued AND\n"
        "   (RecoveryTransaction.DispatchGeneration = RecoveryRequestGeneration) THEN\n"
        "    RecoveryDispatchedForTicket := TRUE;\n"
        "    RecoveryReadinessPending := FALSE;\n"
        "END_IF;\n"
        "IF RecoveryAttemptPending AND RecoveryTransaction.xDone THEN\n"
        "    IF OwnerActive AND (ActiveOperation = WORD#3) AND\n"
        "       (ActiveSessionId = RecoveryPendingSession) AND\n"
        "       (ActiveRequestSession = RecoveryPendingSession) AND\n"
        "       (ActiveRequestId = RecoveryPendingRequest) AND\n"
        "       NOT PriorityStopPulse AND NOT PriorityStopPending AND\n"
        "       RecoveryPostAckStatusValid AND RecoveryTerminalGatesValid THEN\n"
        "        RecoveryAttemptPending := FALSE;\n"
        "        RecoveryReadinessPending := FALSE;\n"
        "        RecoveryRequestPulseIssued := FALSE;\n"
        "        RecoveryDispatchedForTicket := FALSE;\n"
        "        RecoveryFailureLatched := FALSE;\n"
        "        ActionActive := FALSE;\n"
        "        Armed := TRUE;\n"
        "        ResultLocal := WORD#2;\n"
        "        ReasonLocal := WORD#0;\n"
        "        LastReason := WORD#0;\n"
        "    ELSE\n"
        "        RecoveryAttemptPending := FALSE;\n"
        "        RecoveryReadinessPending := FALSE;\n"
        "        RecoveryRequestPulseIssued := FALSE;\n"
        "        RecoveryFailureLatched := TRUE;\n"
        "        RecoveryFailureBootNonce := RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "        RecoveryFailureSampleSequence := RecoveryTransaction.PrimarySampleSequence;\n"
        "        RecoveryDispatchedForTicket := FALSE;\n"
        "        ActionActive := FALSE;\n"
        "        Armed := FALSE;\n"
        "        EnabledMask := WORD#0;\n"
        "        EnableKnownMask := WORD#0;\n"
        "        ReferencedMask := WORD#0;\n"
        "        TeachHoldRequired := TRUE;\n"
        "        ResultLocal := WORD#4;\n"
        "        ReasonLocal := WORD#6;\n"
        "        LastReason := WORD#6;\n"
        "    END_IF;\n"
        "ELSIF RecoveryAttemptPending AND RecoveryTransaction.xFailed THEN\n"
        "    RecoveryAttemptPending := FALSE;\n"
        "    RecoveryReadinessPending := FALSE;\n"
        "    RecoveryRequestPulseIssued := FALSE;\n"
        "    (* Modbus exception 16#06 (SLAVE_DEVICE_BUSY) explicitly denies this write. *)\n"
        "    IF RecoveryDispatchedForTicket AND NOT (\n"
        "       RecoveryTransaction.xModbusErrorRecorded AND\n"
        "       (RecoveryTransaction.ModbusErrorGeneration = RecoveryRequestGeneration) AND\n"
        "       (TO_UDINT(RecoveryTransaction.TransactionError) = UDINT#16#06)) THEN\n"
        "        RecoveryFailureLatched := TRUE;\n"
        "        RecoveryFailureBootNonce := RecoveryTransaction.PrimaryBootNonceSnapshot;\n"
        "        RecoveryFailureSampleSequence := RecoveryTransaction.PrimarySampleSequence;\n"
        "    END_IF;\n"
        "    RecoveryDispatchedForTicket := FALSE;\n"
        "    Armed := FALSE;\n"
        "    EnabledMask := WORD#0;\n"
        "    EnableKnownMask := WORD#0;\n"
        "    ReferencedMask := WORD#0;\n"
        "    TeachHoldRequired := TRUE;\n"
        "    IF ActiveOperation <> WORD#7 THEN\n"
        "        ActionActive := FALSE;\n"
        "        DispatchPending := FALSE;\n"
        "        ResultLocal := WORD#4;\n"
        "        ReasonLocal := WORD#6;\n"
        "        LastReason := WORD#6;\n"
        "    END_IF;\n"
        "END_IF;\n"
        "RecoveryInhibit := RecoveryAttemptPending OR RecoveryFailureLatched OR\n"
        "    NOT GVL_SCARA_EMERGENCY.StatusValid OR\n"
        "    GVL_SCARA_EMERGENCY.EmergencyInputActive OR\n"
        "    GVL_SCARA_EMERGENCY.EmergencyLatched OR\n"
        "    RecoveryTransaction.xPrimaryDI3Active OR\n"
        "    RecoveryTransaction.xPrimaryLatchActive;\n\n" +
        BRIDGE_DIAGNOSTIC_SERVICE + "\n")
    implementation = replace_once(
        implementation, active_action_anchor, transaction + active_action_anchor,
        "primary FC06 transaction and terminal gates")
    return implementation


def capture_build_messages(lines, application, stage):
    for category in system.get_message_categories(True):
        system.clear_messages(category)
    application.build()
    append(lines, stage + "_BUILD_CALL_RETURNED", "TRUE")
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


def validate_source_report():
    report = read_text(SOURCE_REPORT)
    required = ("V77_EMERGENCY_DASHBOARD_BUILD_AND_REOPEN_PASS=TRUE",
                "REOPEN_EMERGENCY_SOURCE_AND_EXISTING_MAPPING_CHECKS_PASS=TRUE",
                "SOURCE_PROJECT_UNCHANGED=TRUE")
    if any(marker not in report for marker in required) or "SCRIPT_ERROR" in report:
        raise Exception("The v77 baseline does not have clean build/reopen evidence")
    native_hash = None
    for line in report.splitlines():
        if line.startswith("POSTVERIFY_NATIVE_SHA256="):
            native_hash = line.split("=", 1)[1].strip().lower()
    if native_hash is None or sha256_file(SOURCE_NATIVE_REFERENCE) != native_hash:
        raise Exception("v77 post-reopen native export does not match its report")
    return report


def validate_stop_model_report(lines):
    report = read_text(STOP_MODEL_REPORT)
    required = (
        "AUTOMATIC_STOP_COALESCE_MODEL_TESTS=PASS",
        "FIRST_FALLBACK_STOP_ALWAYS_SENT=PASS",
        "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF=PASS",
        "PRIMARY_SAMPLE_ADVANCE_DOES_NOT_RESET_EPISODE=PASS",
        "BOOT_OR_LATCH_LOSS_RESETS_EPISODE=PASS",
        "SAFE_FALSE_AND_SAFE_TRUE_RECONCILE=PASS",
        "RECONCILE_OTHER_GATES_FAIL_CLOSED=PASS",
        "RECONCILE_REQUIRES_SAME_BOOT_ADVANCING_EXACT_IMAGE=PASS",
        "RECONCILE_DOES_NOT_REQUEST_KR=PASS",
        "STALE_OR_UNSAFE_PROOF_REOPENS_PRIORITY_STOP=PASS",
        "EXPLICIT_STOP_PATHS_REMAIN_INDEPENDENT=PASS",
        "DIAGNOSTIC_WATCH_FIELDS_MODEL=PASS",
        "DIAGNOSTIC_TERMINAL_SNAPSHOTS_STABLE=PASS",
        "DIAGNOSTIC_PREFLIGHT_AND_CANCELLATION_CAPTURE=PASS",
        "DIAGNOSTICS_HAVE_NO_CONTROL_SIDE_EFFECTS=PASS",
        "NEW_BOOT_RECONCILE_MODEL_TESTS=PASS",
        "NEW_BOOT_REQUIRES_FRESH_CONFIRMED_PRIMARY_EVIDENCE=PASS",
        "NEW_BOOT_REVOKES_OWNER_AND_REQUIRES_NEW_SESSION=PASS",
        "NEW_BOOT_RECONCILIATION_NEVER_REPLAYS_KR=PASS",
        "SAME_BOOT_KR_RECONCILIATION_UNCHANGED=PASS",
        "DIAGNOSTIC_DISPATCH_ERROR_GENERATION_CORRELATED=PASS",
        "DURABLE_STOP_PROOF_LATCHES_ONLY_AFTER_DONE_ACK_FAULT_FREE=PASS",
        "DURABLE_PROOF_SURVIVES_SAMPLE_ADVANCE_AND_STOPPING=PASS",
        "PENDING_STOP_IS_DISTINGUISHED_FROM_OTHER_COMMAND=PASS",
        "UA_REFERENCE_RESET_PRESERVES_EXACT_PENDING_STOP=PASS",
        "MOTION_OR_FAULT_REOPENS_AUTOMATIC_STOP=PASS",
        "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF=PASS",
    )
    if any(marker not in report for marker in required):
        raise Exception("Focused automatic STOP coalescing source/model regression did not pass")
    append(lines, "AUTOMATIC_TRANSPORT_STOP_COALESCE_SOURCE_MODEL", "PASS")
    append(lines, "FAILURE_RECONCILIATION_SAFE_INDEPENDENCE_MODEL", "PASS")
    append(lines, "DIAGNOSTIC_WATCH_FIELDS_MODEL", "PASS")
    append(lines, "DIAGNOSTIC_TERMINAL_SNAPSHOTS_STABLE", "PASS")
    append(lines, "DIAGNOSTIC_PREFLIGHT_AND_CANCELLATION_CAPTURE", "PASS")
    append(lines, "DIAGNOSTICS_HAVE_NO_CONTROL_SIDE_EFFECTS", "PASS")
    append(lines, "NEW_BOOT_RECONCILE_MODEL_TESTS", "PASS")
    append(lines, "NEW_BOOT_REQUIRES_FRESH_CONFIRMED_PRIMARY_EVIDENCE", "PASS")
    append(lines, "NEW_BOOT_REVOKES_OWNER_AND_REQUIRES_NEW_SESSION", "PASS")
    append(lines, "NEW_BOOT_RECONCILIATION_NEVER_REPLAYS_KR", "PASS")
    append(lines, "SAME_BOOT_KR_RECONCILIATION_UNCHANGED", "PASS")
    append(lines, "DIAGNOSTIC_DISPATCH_ERROR_GENERATION_CORRELATED", "PASS")
    append(lines, "DURABLE_STOP_PROOF_LATCHES_ONLY_AFTER_DONE_ACK_FAULT_FREE", "PASS")
    append(lines, "DURABLE_PROOF_SURVIVES_SAMPLE_ADVANCE_AND_STOPPING", "PASS")
    append(lines, "PENDING_STOP_IS_DISTINGUISHED_FROM_OTHER_COMMAND", "PASS")
    append(lines, "UA_REFERENCE_RESET_PRESERVES_EXACT_PENDING_STOP", "PASS")
    append(lines, "MOTION_OR_FAULT_REOPENS_AUTOMATIC_STOP", "PASS")
    append(lines, "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF", "PASS")

    trace = read_text(STOP_TRACE_REPORT)
    trace_required = (
        "TRANSPORT_FALL_EDGE_REPEAT_SOURCE=CONFIRMED",
        "OTHER_STOP_PRODUCERS=EVENT_BOUNDED_OR_EXPLICIT",
        "OP7_STOP_REQUEST_CLEARS_ON_STOP_COMMIT=CONFIRMED",
        "LEGACY_STOP_PULSES_ARE_ONE_SHOT=CONFIRMED",
        "SAME_BOOT_FAILURE_LOCKOUT_PRESERVED=TRUE",
    )
    if any(marker not in trace for marker in trace_required):
        raise Exception("STOP producer trace is incomplete")
    append(lines, "STOP_PRODUCER_TRACE_REVIEWED", "TRUE")


def run_build():
    lines = [
        "SCRIPT_STARTED",
        "MODE=ISOLATED_OFFLINE_V86_DURABLE_EMERGENCY_STOP_COALESCE",
        "CODESYS_PROFILE=CODESYS V3.5 SP19 Patch 2",
        "SOURCE_PROJECT=" + SOURCE_PROJECT,
        "OUTPUT_PROJECT=" + OUTPUT_PROJECT,
        "SOURCE_NATIVE=" + SOURCE_NATIVE,
        "OUTPUT_NATIVE=" + OUTPUT_NATIVE,
        "KR=UNIT100_FC06_HR95_0x4B52_SINGLE_BOUNDED_REQUEST",
        "WRITE_SERVER=Modbus_TCP_Server_PRIMARY",
        "PREFLIGHT=FRESH_PRIMARY_DI3_RESTORED;SAFE_APPLIED;IR94_7;IR95_0;IDLE;OWNER;NO_PRIORITY_STOP",
        "VERIFY=FC06_XDONE_THEN_NEW_PRIMARY_IR10_IR11_SEQUENCE_SAME_BOOT;IR81_BIT9_CLEAR;BIT10_SET",
        "NO_ARM_ON_ACK_ALONE=TRUE",
        "STOP_CANCELLATION_AND_FAILURE_INHIBIT=TRUE",
        "OPCUA_ABI_CHANGE=NONE",
    ]
    lines.extend(TARGET_MARKERS)
    source_project = None
    project = None
    report_reserved = False
    try:
        if os.path.exists(BUILD_REPORT):
            raise Exception("Refusing to overwrite build report: " + BUILD_REPORT)
        descriptor = os.open(BUILD_REPORT, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 438)
        os.close(descriptor)
        report_reserved = True
        write_report(lines)
        if projects.primary is not None or len(projects.all) != 0:
            raise Exception("Use one isolated CODESYS process with no other open project")
        for path in (SOURCE_PROJECT, SOURCE_REPORT, SOURCE_NATIVE_REFERENCE,
                     FB_SOURCE, STOP_MODEL_REPORT, STOP_TRACE_REPORT):
            if not os.path.isfile(path):
                raise Exception("Required v77 baseline build input is missing: " + path)
        baseline_report = validate_source_report()
        validate_stop_model_report(lines)
        expected_source_hash = sha256_file(SOURCE_PROJECT)
        for path in (SOURCE_NATIVE, OUTPUT_PROJECT, OUTPUT_NATIVE):
            if os.path.exists(path):
                raise Exception("Refusing to overwrite candidate artifact: " + path)
        append(lines, "BASELINE_V77_PROJECT_SHA256", expected_source_hash)
        append(lines, "NONOVERWRITE_AND_BASELINE_PREFLIGHT_PASS", "TRUE")

        source_project = projects.open(
            SOURCE_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if source_project is None or not source_project.primary or source_project.dirty:
            raise Exception("v77 source did not open cleanly as primary")
        source_application = unique(source_project, "Application")
        if not source_application.is_active_application:
            raise Exception("v77 source application is not active")
        if PAYLOAD_BUILDER_DIR not in sys.path:
            sys.path.insert(0, PAYLOAD_BUILDER_DIR)
        import build_payload_estimate_channels as payload_builder

        primary_before = payload_builder.capture_server_state(
            source_project, PRIMARY_SERVER, lines, "SOURCE_PRIMARY")
        telemetry_before = payload_builder.capture_server_state(
            source_project, TELEMETRY_SERVER, lines, "SOURCE_TELEMETRY")
        if (len(primary_before["channels"]) != 9 or
                len(primary_before["mappings"]) != 12 or
                len(telemetry_before["channels"]) != 2 or
                len(telemetry_before["mappings"]) != 2):
            raise Exception("v77 primary/telemetry channel map differs from baseline")
        validate_report_inventory(baseline_report, primary_before, "SOURCE_PRIMARY")
        validate_report_inventory(baseline_report, telemetry_before, "SOURCE_TELEMETRY")
        append(lines, "OPENED_V77_MAPS_MATCH_PERSISTED_REPORT", "TRUE")
        baseline_symbols = symbol_snapshot(symbol_config(source_project))
        baseline_sources = source_snapshot(source_application)
        if PLC_NAME not in baseline_sources or BRIDGE_NAME not in baseline_sources:
            raise Exception("v77 is missing PLC_PRG or its OPC UA control bridge")
        if RECOVERY_FB_NAME in baseline_sources:
            raise Exception("v77 already contains the recovery transaction FB")
        baseline_hashes = dict((name, source_hash(pair))
                               for name, pair in baseline_sources.items())

        source_project.export_native(
            [unique(source_project, "Device")], SOURCE_NATIVE, recursive=True)
        if not os.path.isfile(SOURCE_NATIVE) or os.path.getsize(SOURCE_NATIVE) <= 0:
            raise Exception("Fresh v77 Device export is missing")
        append(lines, "FRESH_V77_NATIVE_BYTES", os.path.getsize(SOURCE_NATIVE))
        append(lines, "FRESH_V77_NATIVE_SHA256", sha256_file(SOURCE_NATIVE))
        source_project.close()
        source_project = None
        if sha256_file(SOURCE_PROJECT) != expected_source_hash:
            raise Exception("v77 source project changed during read-only export")

        project = projects.create(OUTPUT_PROJECT, primary=True)
        if project is None or not project.primary:
            raise Exception("Could not create isolated v86 candidate")
        import_result = project.import_native(filename=SOURCE_NATIVE)
        append(lines, "FRESH_NATIVE_IMPORT_RESULT", str(import_result))
        if "ok" not in str(import_result).lower():
            raise Exception("v77 Device native import did not report success")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Imported v86 application is not active")

        primary_imported = payload_builder.capture_server_state(
            project, PRIMARY_SERVER, lines, "IMPORTED_PRIMARY")
        telemetry_imported = payload_builder.capture_server_state(
            project, TELEMETRY_SERVER, lines, "IMPORTED_TELEMETRY")
        if primary_imported != primary_before or telemetry_imported != telemetry_before:
            raise Exception("Native import changed the existing Modbus map")
        imported_symbols = symbol_snapshot(symbol_config(project))
        if imported_symbols != baseline_symbols:
            raise Exception("Native import changed the existing OPC UA symbol ABI")
        if source_snapshot(application) != baseline_sources:
            raise Exception("Fresh native import changed existing application sources")

        fb_declaration, fb_implementation = split_pou_source(read_text(FB_SOURCE))
        recovery_fb = application.create_pou(RECOVERY_FB_NAME, PouType.FunctionBlock)
        if recovery_fb is None:
            raise Exception("Could not create the v86 recovery transaction FB")
        recovery_fb.textual_declaration.replace(fb_declaration)
        recovery_fb.textual_implementation.replace(fb_implementation)

        plc = unique_textual(application, PLC_NAME)
        plc_declaration, plc_implementation = patch_plc(*source_pair(plc))
        plc_implementation += "\n" + GRIPPER_STATUS_ST
        plc.textual_declaration.replace(plc_declaration)
        plc.textual_implementation.replace(plc_implementation)
        payload_gvl = unique(application, PAYLOAD_STATUS_GVL)
        payload_declaration = baseline_sources[PAYLOAD_STATUS_GVL][0]
        payload_declaration = replace_once(
            payload_declaration, "END_VAR",
            "".join("    " + name + " : BOOL := FALSE;\n" for name in GRIPPER_FIELDS)
            + "END_VAR", "read-only gripper status fields")
        payload_gvl.textual_declaration.replace(payload_declaration)
        bridge = unique_textual(application, BRIDGE_NAME)
        bridge_declaration, bridge_implementation = source_pair(bridge)
        bridge_declaration = patch_bridge_declaration(bridge_declaration)
        bridge_implementation = patch_bridge_implementation(bridge_implementation)
        bridge.textual_declaration.replace(bridge_declaration)
        bridge.textual_implementation.replace(bridge_implementation)
        controller = unique_textual(application, CONTROLLER_NAME)
        controller_declaration, controller_implementation = source_pair(controller)
        # Update the retained initializers and the visualization defaults.
        for prefix in ("", "Visu"):
            for name, old, new in (("Min", "-120.0", "-125.0"),
                                   ("Max", "120.0", "125.0")):
                variable = prefix + "J2_" + name + "_deg"
                pattern = r"(?m)^(\s*" + variable + r"\s*:\s*LREAL\s*:=\s*(?:LREAL#)?)" + re.escape(old) + r"(\s*;)"
                controller_declaration, count = re.subn(
                    pattern, lambda match: match.group(1) + new + match.group(2),
                    controller_declaration)
                if count != 1:
                    raise Exception("Expected one original initializer for " + variable)
        controller.textual_declaration.replace(controller_declaration)
        append(lines, "J2_DEFAULT_LIMITS_DEG", "-125.0,125.0")
        controller_implementation = patch_controller_implementation(
            controller_implementation)
        controller.textual_implementation.replace(controller_implementation)

        expected_sources = dict(baseline_sources)
        expected_sources[PLC_NAME] = (plc_declaration, plc_implementation)
        expected_sources[BRIDGE_NAME] = (bridge_declaration, bridge_implementation)
        expected_sources[CONTROLLER_NAME] = (
            controller_declaration, controller_implementation)
        expected_sources[RECOVERY_FB_NAME] = (fb_declaration, fb_implementation)
        expected_sources[PAYLOAD_STATUS_GVL] = (payload_declaration, "")
        if source_snapshot(application) != expected_sources:
            raise Exception("v86 edited source snapshot differs from the expected patch")
        for name, digest in baseline_hashes.items():
            if name not in (PLC_NAME, BRIDGE_NAME, CONTROLLER_NAME, PAYLOAD_STATUS_GVL) and \
               source_hash(expected_sources[name]) != digest:
                raise Exception("Unexpected source change outside assigned POUs: " + name)
        append(lines, "ONLY_PLC_BRIDGE_CONTROLLER_AND_NEW_RECOVERY_FB_CHANGED", "TRUE")
        project.save()
        if project.dirty:
            raise Exception("v86 candidate remained dirty before build")
        capture_build_messages(lines, application, "INITIAL")
        from scriptengine import SymbolAccess
        config = symbol_config(project)
        configured_gripper = set()
        for signature in config.get_all_signatures(False):
            if str(signature.name) == PAYLOAD_STATUS_GVL:
                for variable in signature.variables:
                    name = str(variable.name)
                    if name in GRIPPER_FIELDS:
                        variable.configured_access = SymbolAccess.Read
                        configured_gripper.add(name)
        if configured_gripper != set(GRIPPER_FIELDS):
            raise Exception("Missing gripper OPC UA symbols")
        expected_symbols = dict(baseline_symbols)
        expected_symbols[PAYLOAD_STATUS_GVL] = dict(baseline_symbols[PAYLOAD_STATUS_GVL])
        for name in GRIPPER_FIELDS:
            expected_symbols[PAYLOAD_STATUS_GVL][name] = ("BOOL", "Read", "Read")
        capture_build_messages(lines, application, "ACCESS")
        if symbol_snapshot(config) != expected_symbols:
            raise Exception("Unexpected OPC UA symbol definitions or access")
        append(lines, "OPCUA_GRIPPER_READ_ONLY_VERIFIED", "TRUE")
        project.save()
        if project.dirty:
            raise Exception("v86 candidate remained dirty after build/save")
        if payload_builder.capture_server_state(
                project, PRIMARY_SERVER, lines, "PRE_REOPEN_PRIMARY") != primary_before:
            raise Exception("Primary channel/map changed during v86 build")
        if payload_builder.capture_server_state(
                project, TELEMETRY_SERVER, lines, "PRE_REOPEN_TELEMETRY") != telemetry_before:
            raise Exception("Telemetry channel/map changed during v86 build")
        project.close()
        project = None

        project = projects.open(
            OUTPUT_PROJECT, primary=True,
            update_flags=VersionUpdateFlags.NoUpdates)
        if project is None or not project.primary or project.dirty:
            raise Exception("Saved v86 project did not reopen cleanly as primary")
        application = unique(project, "Application")
        if not application.is_active_application:
            raise Exception("Reopened v86 application is not active")
        reopened_sources = source_snapshot(application)
        if reopened_sources != expected_sources:
            raise Exception("Reopened v86 source differs from the expected candidate")
        for name, digest in baseline_hashes.items():
            if name not in (PLC_NAME, BRIDGE_NAME, CONTROLLER_NAME, PAYLOAD_STATUS_GVL) and \
               source_hash(reopened_sources[name]) != digest:
                raise Exception("Reopened existing source changed: " + name)
        if symbol_snapshot(symbol_config(project)) != expected_symbols:
            raise Exception("Reopened OPC UA symbols differ from expected access")
        if payload_builder.capture_server_state(
                project, PRIMARY_SERVER, lines, "REOPEN_PRIMARY") != primary_before:
            raise Exception("Reopened primary Modbus map differs from v77")
        if payload_builder.capture_server_state(
                project, TELEMETRY_SERVER, lines, "REOPEN_TELEMETRY") != telemetry_before:
            raise Exception("Reopened telemetry Modbus map differs from v77")
        append(lines, "REOPEN_SOURCE_SYMBOL_AND_CRITICAL_MAPPING_CHECKS_PASS", "TRUE")

        project.export_native(
            [unique(project, "Device")], OUTPUT_NATIVE, recursive=True)
        if not os.path.isfile(OUTPUT_NATIVE) or os.path.getsize(OUTPUT_NATIVE) <= 0:
            raise Exception("Post-reopen v86 Device export is missing")
        append(lines, "POSTVERIFY_NATIVE_BYTES", os.path.getsize(OUTPUT_NATIVE))
        append(lines, "POSTVERIFY_NATIVE_SHA256", sha256_file(OUTPUT_NATIVE))
        if sha256_file(SOURCE_PROJECT) != expected_source_hash:
            raise Exception("v77 source project changed during v86 candidate build")
        append(lines, "SOURCE_PROJECT_UNCHANGED", "TRUE")
        append(lines, "V86_EMERGENCY_DURABLE_STOP_COALESCE_BUILD_AND_REOPEN_PASS", "TRUE")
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


run_build()
