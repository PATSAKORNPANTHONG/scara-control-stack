(* Obsolete Studio Modbus command endpoint 1503 removed; the read-only
   monitor publisher below remains available through its separate GVL. *)





(* Derive the legacy 63-word feedback frame from the same coherent fast
   FC04 image used by the count-control bridge. *)
FOR I := 0 TO 62 DO
    PositionAgeFrame[I] := Telemetry_Registers[58 + I];
END_FOR;

FOR I := 0 TO 3 DO AI_Raw[I] := Input_Registers[I]; END_FOR;
FOR I := 0 TO 7 DO AI_EngineeringWords[I] := Input_Registers[16 + I]; END_FOR;
FOR I := 0 TO 14 DO INA_Words[I] := Input_Registers[32 + I]; END_FOR;
FOR I := 0 TO 13 DO AO_BringupWords[I] := Input_Registers[48 + I]; END_FOR;
FOR I := 0 TO 31 DO StatusWords[I] := Input_Registers[64 + I]; END_FOR;
FOR I := 27 TO 31 DO StatusWords[I] := PositionAgeFrame[6 + I]; END_FOR;
FOR I := 0 TO 17 DO Motion_Status[I] := PositionAgeFrame[38 + I]; END_FOR;
FOR I := 0 TO 5 DO RTU_Diagnostics[I] := PositionAgeFrame[56 + I]; END_FOR;
(* Cyclic PSoC age telemetry: channel IR58..IR120 contains map
   version at local word 22, the bringup counter at word 0, and source age at
   word 62. The helper fails closed on invalid or unchanged samples. *)
PositionAgeCyclic(
    NowMs := TO_UDINT(TIME()),
    GatewayMapVersion := PositionAgeFrame[22],
    BringupCounter := PositionAgeFrame[0],
    SourceAgeMs := PositionAgeFrame[62],
    EffectiveAgeMs => PositionFeedbackAgeMs
);

(* Never replay the last GUI command on a PLC/application restart. Python
   chooses a fresh sequence based on GuiAcceptedSequence after connecting. *)
ManualRequestPending := FALSE;
IF GuiFirstScan THEN
    GuiLastSequence := GuiCommand[0];
    GuiAcceptedSequence := GuiCommand[0];
    GuiFirstScan := FALSE;
ELSIF GuiCommand[0] <> GuiLastSequence THEN
    GuiLastSequence := GuiCommand[0];
    GuiOpcode := GuiCommand[1];
        ManualRequestPending := (GuiOpcode >= WORD#1) AND (GuiOpcode <= WORD#17) AND (GuiOpcode <> WORD#6);
    GuiMask := GuiCommand[2] AND WORD#16#0007;
    GuiRejectReason := WORD#0;
    GuiSigned := DWORD_TO_DINT(SHL(WORD_TO_DWORD(GuiCommand[3]), 16) OR WORD_TO_DWORD(GuiCommand[4]));
    IF NOT fbScaraUAControl.OwnerActive OR (GuiOpcode = WORD#6) THEN
    CASE GuiOpcode OF
        1: fbScara.ControlEnable := TRUE;
        2: fbScara.ControlEnable := FALSE;
        3: fbScara.EnableDrives := TRUE;
        4: fbScara.DisableDrives := TRUE;
        5: fbScara.ResetFault := TRUE;
        6: fbScara.StopAll := TRUE;
        7: IF (GuiMask = WORD#1) OR (GuiMask = WORD#2) OR (GuiMask = WORD#4) THEN
               (* The Python HMI supplies an explicit axis mask. Use the FB's
                  generic HOME edge with that mask; don't route through the
                  three separate Visu button flags, which can leave the FB's
                  default mask (7) selected if the request path is changed. *)
               fbScara.HomeAxisMask := GuiMask;
               fbScara.Home := TRUE;
           ELSE GuiRejectReason := WORD#2; END_IF;
        8: IF GuiMask <> WORD#0 THEN
               fbScara.HomeAxisMask := GuiMask; fbScara.HomeOffset := TRUE;
           ELSE GuiRejectReason := WORD#2; END_IF;
        9: IF (GuiSigned = DINT#0) OR (GuiSigned < DINT#-1000000) OR (GuiSigned > DINT#1000000) THEN
               GuiRejectReason := WORD#3;
           ELSIF (GuiCommand[5] = WORD#0) OR (GuiCommand[6] = WORD#0) THEN
               GuiRejectReason := WORD#3;
           ELSE
               IF GuiMask = WORD#1 THEN
                   IF GuiSigned > DINT#0 THEN fbScara.JogJ1Plus := TRUE; ELSE fbScara.JogJ1Minus := TRUE; END_IF;
               ELSIF GuiMask = WORD#2 THEN
                   IF GuiSigned > DINT#0 THEN fbScara.JogJ2Plus := TRUE; ELSE fbScara.JogJ2Minus := TRUE; END_IF;
               ELSIF GuiMask = WORD#4 THEN
                   IF GuiSigned > DINT#0 THEN fbScara.JogJ3Plus := TRUE; ELSE fbScara.JogJ3Minus := TRUE; END_IF;
               ELSE GuiRejectReason := WORD#2; END_IF;
               IF GuiRejectReason = WORD#0 THEN
                   IF GuiSigned < DINT#0 THEN GuiSigned := -GuiSigned; END_IF;
                   fbScara.GuiStepCounts := GuiSigned;
                   fbScara.GuiSpeed_RPM := WORD_TO_UINT(GuiCommand[5]);
                   fbScara.GuiAcceleration := WORD_TO_UINT(GuiCommand[6]);
                   fbScara.GuiSettingsMask := WORD#1;
                   fbScara.GuiApplySettings := TRUE;
               END_IF;
           END_IF;
        10: fbScara.GuiTargetX_cm := DINT_TO_LREAL(DWORD_TO_DINT(SHL(WORD_TO_DWORD(GuiCommand[9]), 16) OR WORD_TO_DWORD(GuiCommand[10]))) / 1000.0;
            fbScara.GuiTargetY_cm := DINT_TO_LREAL(DWORD_TO_DINT(SHL(WORD_TO_DWORD(GuiCommand[11]), 16) OR WORD_TO_DWORD(GuiCommand[12]))) / 1000.0;
            fbScara.GuiTargetZ_mm := DINT_TO_LREAL(DWORD_TO_DINT(SHL(WORD_TO_DWORD(GuiCommand[13]), 16) OR WORD_TO_DWORD(GuiCommand[14]))) / 1000.0;
            fbScara.GuiElbowMode := WORD_TO_SINT(GuiCommand[15]);
            fbScara.GuiSpeed_RPM := WORD_TO_UINT(GuiCommand[5]);
            fbScara.GuiAcceleration := WORD_TO_UINT(GuiCommand[6]);
            fbScara.GuiSettingsMask := WORD#2;
            fbScara.GuiApplySettings := TRUE;
            IF GuiCommand[16] = WORD#1 THEN fbScara.MoveXYZ := TRUE; ELSE fbScara.MoveXY := TRUE; END_IF;
        11: fbScara.GuiSelectedPoint := WORD_TO_USINT(GuiCommand[17]); fbScara.GuiSettingsMask := WORD#4;
            fbScara.GuiApplySettings := TRUE; fbScara.SavePoint := TRUE;
        12: fbScara.GuiSelectedPoint := WORD_TO_USINT(GuiCommand[17]); fbScara.GuiSettingsMask := WORD#4;
            fbScara.GuiApplySettings := TRUE; fbScara.MoveSavedPoint := TRUE;
        13: fbScara.ReleaseAxisMask := GuiMask; fbScara.ReleaseRequest := TRUE;
        14: fbScara.HoldRequest := TRUE;
        15: fbScara.ManualIOArmed := TRUE; fbScara.DO_Channel := WORD_TO_USINT(GuiCommand[18]);
            fbScara.DO_Value := GuiCommand[19] <> WORD#0; fbScara.DO_Apply := TRUE;
        16: fbScara.ManualIOArmed := TRUE; fbScara.AO_Channel := WORD_TO_USINT(GuiCommand[18]);
            fbScara.AO_Value := GuiCommand[19]; fbScara.AO_Apply := TRUE;
        17: fbScara.GuiHomeSpeed_RPM[0] := WORD_TO_UINT(GuiCommand[20]);
            fbScara.GuiHomeSpeed_RPM[1] := WORD_TO_UINT(GuiCommand[21]);
            fbScara.GuiHomeSpeed_RPM[2] := WORD_TO_UINT(GuiCommand[22]);
            fbScara.GuiSettingsMask := WORD#8;
            fbScara.GuiApplySettings := TRUE;
            fbScara.SaveSettings := TRUE;
        ELSE GuiRejectReason := WORD#1;
    END_CASE;
    ELSE
        GuiRejectReason := WORD#4; (* UA owner has exclusive manual ingress. *)
    END_IF;
    GuiAcceptedSequence := GuiCommand[0];
END_IF;
ManualRequestPending := ManualRequestPending OR
    fbScara.EnableDrives OR
    fbScara.DisableDrives OR
    fbScara.ResetFault OR
    fbScara.Home OR
    fbScara.HomeJ1 OR
    fbScara.HomeJ2 OR
    fbScara.HomeJ3 OR
    fbScara.HomeOffset OR
    fbScara.JogJ1Minus OR
    fbScara.JogJ1Plus OR
    fbScara.JogJ2Minus OR
    fbScara.JogJ2Plus OR
    fbScara.JogJ3Minus OR
    fbScara.JogJ3Plus OR
    fbScara.MoveXY OR
    fbScara.MoveXYZ OR
    fbScara.SolvePreview OR
    fbScara.MoveSavedPoint OR
    fbScara.SavePoint OR
    fbScara.ReleaseRequest OR
    fbScara.HoldRequest OR
    fbScara.SaveSettings OR
    fbScara.GuiApplySettings OR
    fbScara.DO_Apply OR
    fbScara.AO_Apply OR
    fbScara.ControlEnable OR
    fbScara.ManualIOArmed OR
    fbScaraUAControl.ManualRequestPending;

VisualRuntimeBridge(
    PersistenceCommissioned := FALSE,
    SettingsCapabilityCommissioned := FALSE,
    CalibrationFingerprint := fbScara.CalibrationFingerprint,
    CalibrationFingerprintValid := fbScara.CalibrationFingerprintValid,
    CalibrationVector := fbScara.CalibrationVector,
    ControllerSpeedRPM := fbScara.Speed_RPM,
    ControllerAcceleration := fbScara.Acceleration,
    ControllerSettingsResult := fbScara.ExtensionSettingsResult,
    ControllerSettingsResultTransactionId := fbScara.ExtensionSettingsResultTransactionId,
    ControllerSettingsResultRequestId := fbScara.ExtensionSettingsResultRequestId,
    ControllerSettingsRejectReason := fbScara.ExtensionSettingsRejectReason,
    ControllerState := fbScara.State,
    ControllerFaultWord := fbScara.FaultWord,
    ControllerHomePhase := fbScara.HomePhase,
    ControllerCommandPending := fbScara.CommandPending,
    ControllerIdle := (fbScara.State = WORD#0) OR (fbScara.State = WORD#3),
    LegacySequence := fbScara.Sequence,
    LegacyCommand := Motion_Command[1],
    LegacyCommit := Motion_Commit,
    DIImage := BYTE_TO_WORD(DI_Bytes[0]) OR SHL(BYTE_TO_WORD(DI_Bytes[1]), 8),
    DIQuality := StatusWords[7],
    DISampleAgeMs := StatusWords[26],
    ManualRequestPending := ManualRequestPending,
    LegacyBusy := fbScara.Busy OR fbScara.CommandPending OR (fbScara.HomePhase <> WORD#0),
    ControllerAcceptedActionId := fbScara.VisualAcceptedActionId,
    ControllerAcceptedResult := fbScara.VisualAcceptedResult,
    ControllerAcceptedReason := fbScara.VisualAcceptedReason,
    ControllerTerminalActionId := fbScara.VisualTerminalActionId,
    ControllerTerminalResult := fbScara.VisualTerminalResult,
    ControllerTerminalReason := fbScara.VisualTerminalReason,
    ActualPoseValid := fbScara.ActualPositionValid,
    ActualPoseX_cm := fbScara.CurrentX_cm,
    ActualPoseY_cm := fbScara.CurrentY_cm,
    ActualPoseZ_mm := fbScara.CurrentZ,
    MotionFeedbackAgeMs := PositionFeedbackAgeMs,
    GatewayStatus := Motion_Status,
    GatewaySafety := StatusWords,
    HoldingImage := VisualExtensionHolding,
    InputImage := VisualExtensionInput);

(* The count-control bridge shares the existing manual arbiter. It reads
   only the mapped PSoC input image and publishes through its own GVL. *)
fbScaraUAControl(
    RequestImage := GVL_SCARA_OPCUA_CONTROL.Request,
    CommitId := GVL_SCARA_OPCUA_CONTROL.CommitId,
    HeartbeatImage := GVL_SCARA_OPCUA_CONTROL.Heartbeat,
    StopId := GVL_SCARA_OPCUA_CONTROL.StopId,
    PayloadTagWords := PayloadTagWords,
    PayloadTagCommit := PayloadTagCommit,
    PayloadTagReadback := PayloadTagReadback,
    RawInput := Telemetry_Registers,
    CommandTransportReady := Modbus_TCP_Server.xInitDone AND
                             NOT Modbus_TCP_Server.xError,
    ManualPermitted := VisualRuntimeBridge.ManualPermitted,
    ControllerState := fbScara.State,
    ControllerFault := fbScara.FaultWord,
    ControllerOnlineMask := fbScara.OnlineMask,
    ControllerSequence := fbScara.Sequence,
    ControllerAcceptedSequence := fbScara.AcceptedSequence,
    ControllerActiveCommand := fbScara.ActiveCommand,
    ControllerCommandPending := fbScara.CommandPending,
    ControllerHomePhase := fbScara.HomePhase,
    ControllerLegacyActionPending := fbScara.UALegacyActionPending,
    ControllerJ1JogCouples := fbScara.UAJ1JogCouples,
    ControllerUAActionState := fbScara.UAActionState,
    ControllerUAActionReason := fbScara.UAActionReason,
    ControllerUASessionId := fbScara.UAActionSessionId,
    ControllerUARequestId := fbScara.UAActionRequestId,
    ControllerUAAckAxisMask := fbScara.UAAckAxisMask,
    ControllerUAAckFirmwareCommand := fbScara.UAAckFirmwareCommand,
    ControllerUAAckFinalSequence := fbScara.UAAckFinalSequence,
    ControllerUAHomeConfigAxis := fbScara.UAHomeConfigAxisRead,
    ControllerUAHomeConfigSequence := fbScara.UAHomeConfigFirmwareSequence,
    ControllerDOWriteAccepted := fbScara.DOWriteAccepted,
    ControllerAOWriteAccepted := fbScara.AOWriteAccepted,
    ControllerAOCommand := AO_Command,
    Frame := GVL_SCARA_OPCUA_CONTROL.Frame);

FOR I := 0 TO 31 DO
    GVL_SCARA_OPCUA_CONTROL.PayloadFrame[I] := PayloadInferenceRegisters[I];
END_FOR;

fbScara.StopAll := fbScara.StopAll OR VisualRuntimeBridge.LegacyStopPulse OR
    fbScaraUAControl.PriorityStopPulse;

IF fbScaraUAControl.OwnerActive THEN
    (* Drop all queued legacy non-STOP edges before the controller scan. *)
    fbScara.ControlEnable := FALSE;
    fbScara.EnableDrives := FALSE;
    fbScara.DisableDrives := FALSE;
    fbScara.ResetFault := FALSE;
    fbScara.Home := FALSE;
    fbScara.HomeJ1 := FALSE;
    fbScara.HomeJ2 := FALSE;
    fbScara.HomeJ3 := FALSE;
    fbScara.HomeOffset := FALSE;
    fbScara.JogJ1Minus := FALSE;
    fbScara.JogJ1Plus := FALSE;
    fbScara.JogJ2Minus := FALSE;
    fbScara.JogJ2Plus := FALSE;
    fbScara.JogJ3Minus := FALSE;
    fbScara.JogJ3Plus := FALSE;
    fbScara.MoveXY := FALSE;
    fbScara.MoveXYZ := FALSE;
    fbScara.SolvePreview := FALSE;
    fbScara.MoveSavedPoint := FALSE;
    fbScara.SavePoint := FALSE;
    fbScara.ReleaseRequest := FALSE;
    fbScara.HoldRequest := FALSE;
    fbScara.SaveSettings := FALSE;
    fbScara.GuiApplySettings := FALSE;
    fbScara.ManualIOArmed := FALSE;
    fbScara.DO_Apply := FALSE;
    fbScara.AO_Apply := FALSE;
END_IF;


fbScara.StopAll := fbScara.StopAll OR VisualRuntimeBridge.LegacyStopPulse OR
    fbScaraUAControl.PriorityStopPulse;

IF fbScaraUAControl.OwnerActive THEN
    (* Drop all queued legacy non-STOP edges before the controller scan. *)
    fbScara.ControlEnable := FALSE;
    fbScara.EnableDrives := FALSE;
    fbScara.DisableDrives := FALSE;
    fbScara.ResetFault := FALSE;
    fbScara.Home := FALSE;
    fbScara.HomeJ1 := FALSE;
    fbScara.HomeJ2 := FALSE;
    fbScara.HomeJ3 := FALSE;
    fbScara.HomeOffset := FALSE;
    fbScara.JogJ1Minus := FALSE;
    fbScara.JogJ1Plus := FALSE;
    fbScara.JogJ2Minus := FALSE;
    fbScara.JogJ2Plus := FALSE;
    fbScara.JogJ3Minus := FALSE;
    fbScara.JogJ3Plus := FALSE;
    fbScara.MoveXY := FALSE;
    fbScara.MoveXYZ := FALSE;
    fbScara.SolvePreview := FALSE;
    fbScara.MoveSavedPoint := FALSE;
    fbScara.SavePoint := FALSE;
    fbScara.ReleaseRequest := FALSE;
    fbScara.HoldRequest := FALSE;
    fbScara.SaveSettings := FALSE;
    fbScara.GuiApplySettings := FALSE;
    fbScara.ManualIOArmed := FALSE;
    fbScara.DO_Apply := FALSE;
    fbScara.AO_Apply := FALSE;
END_IF;

(* STUDIO_COMMAND_SERVICE_V70: Studio owns the sequence graph and action-event lifecycle. *)
fbScara(
    ManualPermitted := VisualRuntimeBridge.ManualPermitted AND NOT fbScaraUAControl.OwnerActive,
    UAControlPermitted := fbScaraUAControl.UAControlPermitted,
    UAControlEnabled := fbScaraUAControl.Armed,
    UAOwnerActive := fbScaraUAControl.OwnerActive,
    UAEnabledMask := fbScaraUAControl.EnabledMask,
    UAEnableKnownMask := fbScaraUAControl.EnableKnownMask,
    UAReferenceResetPulse := fbScaraUAControl.UAReferenceResetPulse,
    UARequestPulse := fbScaraUAControl.UARequestPulse,
    UASessionId := fbScaraUAControl.UASessionId,
    UARequestId := fbScaraUAControl.UARequestId,
    UAOperation := fbScaraUAControl.UAOperation,
    UAAxisMask := fbScaraUAControl.UAAxisMask,
    UATargetCounts := fbScaraUAControl.UATargetCounts,
    UAAxisSpeed_RPM := fbScaraUAControl.UAAxisSpeed_RPM,
    UAAcceleration := fbScaraUAControl.UAAcceleration,
    UATimeout_ms := fbScaraUAControl.UATimeout_ms,
    UAIOChannel := fbScaraUAControl.UAIOChannel,
    UAIOValue := fbScaraUAControl.UAIOValue,
    UADOGroupMask := fbScaraUAControl.UADOGroupMask,
    UAHomeConfigAxis := fbScaraUAControl.UAHomeConfigAxis,
    AutoMoveZPermitted := FALSE,
    AutoMoveZMachineBindingValid := FALSE,
    AutoMoveZTargetValidated := FALSE,
    AutoMoveZAxisReady := FALSE,
    AutoMoveZRequest := FALSE,
    AutoMoveZActionId := UDINT#0,
    AutoMoveZTarget_mm := LREAL#0.0,
    AutoMoveZSpeed_RPM := UINT#0,
    AutoMoveZAcceleration := UINT#0,
    AutoMoveZStopConfirmed := FALSE,
    ExtensionSettingsApplyRequest := FALSE,
    ExtensionSettingsApplyPermit := FALSE,
    ExtensionSettingsTransactionId := VisualRuntimeBridge.SettingsTransactionId,
    ExtensionSettingsRequestId := VisualRuntimeBridge.SettingsRequestId,
    ExtensionSettingsCandidateCRC32 := VisualRuntimeBridge.SettingsCandidateCRC32,
    ExtensionSettingsCandidate := VisualRuntimeBridge.SettingsCandidate,
    PositionFeedbackAgeMs := PositionFeedbackAgeMs,
    IOStatusFresh := (fbScaraUAControl.RawGatewayAge_ms <> WORD#16#FFFF) AND
                     (fbScaraUAControl.RawGatewayAge_ms < WORD#700),
    StatusImage := Motion_Status,
    MotionImage := Motion_Command,
    MotionCommit := Motion_Commit,
    HomeConfigImage := Home_Config,
    RTUDiagnostics := RTU_Diagnostics,
    DI_Image := DI_Bytes,
    DO_Image := DO_Bytes,
    DO_WriteTrigger => DO_WriteTrigger,
    AI_Raw := AI_Raw,
    AI_Engineering := AI_EngineeringWords,
    INA_Image := INA_Words,
    StatusWords := StatusWords,
    AO_Command := AO_Command);

(* Versioned FC04 status image for the Python HMI. All 32-bit values are
   big-endian word pairs, matching the PSoC register convention. *)
GuiStatus[0] := WORD#16#5343;  (* SC *)
GuiStatus[1] := WORD#2;
GuiStatus[2] := GuiAcceptedSequence;
GuiStatus[3] := GuiRejectReason;
GuiStatus[4] := fbScara.State;
GuiStatus[5] := fbScara.FaultWord;
GuiStatus[6] := fbScara.OnlineMask;
GuiStatus[7] := fbScara.AcceptedSequence;
GuiStatus[8] := fbScara.Sequence;
GuiStatus[9] := BOOL_TO_WORD(fbScara.Busy) OR SHL(BOOL_TO_WORD(fbScara.CommandPending), 1) OR SHL(BOOL_TO_WORD(fbScara.CommandRejected), 2) OR SHL(BOOL_TO_WORD(fbScara.ControlEnable), 3) OR SHL(BOOL_TO_WORD(fbScara.LinkReady), 4);
GuiStatus[10] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(fbScara.ActualCounts[0]), 16));
GuiStatus[11] := DWORD_TO_WORD(DINT_TO_DWORD(fbScara.ActualCounts[0]));
GuiStatus[12] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(fbScara.ActualCounts[1]), 16));
GuiStatus[13] := DWORD_TO_WORD(DINT_TO_DWORD(fbScara.ActualCounts[1]));
GuiStatus[14] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(fbScara.ActualCounts[2]), 16));
GuiStatus[15] := DWORD_TO_WORD(DINT_TO_DWORD(fbScara.ActualCounts[2]));
GuiStatus[16] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(fbScara.TargetCounts[0]), 16));
GuiStatus[17] := DWORD_TO_WORD(DINT_TO_DWORD(fbScara.TargetCounts[0]));
GuiStatus[18] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(fbScara.TargetCounts[1]), 16));
GuiStatus[19] := DWORD_TO_WORD(DINT_TO_DWORD(fbScara.TargetCounts[1]));
GuiStatus[20] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(fbScara.TargetCounts[2]), 16));
GuiStatus[21] := DWORD_TO_WORD(DINT_TO_DWORD(fbScara.TargetCounts[2]));
GuiStatus[22] := INT_TO_WORD(fbScara.AxisSpeed_RPM[0]);
GuiStatus[23] := INT_TO_WORD(fbScara.AxisSpeed_RPM[1]);
GuiStatus[24] := INT_TO_WORD(fbScara.AxisSpeed_RPM[2]);
GuiStatus[25] := fbScara.AxisStatus[0];
GuiStatus[26] := fbScara.AxisStatus[1];
GuiStatus[27] := fbScara.AxisStatus[2];
GuiStatus[28] := fbScara.HomedMask;
GuiStatus[29] := fbScara.ReleasedMask;
GuiStatus[30] := fbScara.HomePhase;
GuiStatus[31] := fbScara.HomeConfigValidMask;
GuiStatus[32] := fbScara.HomeNoLimitMask;
GuiStatus[33] := fbScara.DigitalInputs;
GuiStatus[34] := fbScara.DigitalOutputs;
GuiStatus[35] := fbScara.IOPReadyMask;
GuiStatus[36] := fbScara.RTURequestCount;
GuiStatus[37] := fbScara.RTUSuccessCount;
GuiStatus[38] := fbScara.RTUEmptyCount;
GuiStatus[39] := fbScara.RTUInvalidCount;
GuiStatus[40] := fbScara.RTULastRxLength;
GuiStatus[41] := fbScara.RTULastResult;
GuiStatus[42] := fbScara.RejectReason;
GuiStatus[43] := fbScara.ActiveCommand;
GuiStatus[44] := fbScara.HomeDirectionMask;
GuiStatus[45] := fbScara.HomeEndLimitMask;
GuiStatus[46] := fbScara.CommandAge_ms;
GuiStatus[47] := fbScara.IORejectReason;
GuiStatus[48] := AI_Raw[0];
GuiStatus[49] := AI_Raw[1];
GuiStatus[50] := AI_Raw[2];
GuiStatus[51] := AI_Raw[3];
GuiStatus[52] := AO_Command[0];
GuiStatus[53] := AO_Command[1];
GuiStatus[54] := AO_Command[2];
GuiStatus[55] := AO_Command[3];
GuiStatus[56] := WORD#0; (* Legacy Studio Modbus ingress is disabled. *)
GuiStatus[57] := INA_Words[0];
GuiStatus[58] := INA_Words[1];
GuiStatus[59] := INA_Words[2];
GuiStatus[60] := INA_Words[3];
GuiStatus[61] := INA_Words[4];
GuiStatus[62] := INA_Words[5];
GuiStatus[63] := INA_Words[6];
GuiStatus[64] := INA_Words[7];
GuiStatus[65] := INA_Words[8];
GuiStatus[66] := INA_Words[9];
GuiStatus[67] := INA_Words[10];
GuiStatus[68] := INA_Words[11];
GuiStatus[69] := INA_Words[12];
GuiStatus[70] := INA_Words[13];
GuiStatus[71] := INA_Words[14];
GuiStatus[72] := AI_EngineeringWords[0];
GuiStatus[73] := AI_EngineeringWords[1];
GuiStatus[74] := AI_EngineeringWords[2];
GuiStatus[75] := AI_EngineeringWords[3];
GuiStatus[76] := AI_EngineeringWords[4];
GuiStatus[77] := AI_EngineeringWords[5];
GuiStatus[78] := AI_EngineeringWords[6];
GuiStatus[79] := AI_EngineeringWords[7];
GuiStatus[80] := AO_BringupWords[0];
GuiStatus[81] := AO_BringupWords[1];
GuiStatus[82] := AO_BringupWords[2];
GuiStatus[83] := AO_BringupWords[3];
GuiStatus[84] := AO_BringupWords[4];
GuiStatus[85] := AO_BringupWords[5];
GuiStatus[86] := AO_BringupWords[6];
GuiStatus[87] := AO_BringupWords[7];
GuiStatus[88] := StatusWords[0];
GuiStatus[89] := StatusWords[1];
GuiStatus[90] := StatusWords[2];
GuiStatus[91] := StatusWords[3];
GuiStatus[92] := StatusWords[4];
GuiStatus[93] := StatusWords[5];
GuiStatus[94] := StatusWords[6];
GuiStatus[95] := StatusWords[12];
GuiStatus[96] := StatusWords[13];
GuiStatus[97] := StatusWords[14];
GuiStatus[98] := StatusWords[8];
GuiStatus[99] := StatusWords[9];
GuiStatus[100] := StatusWords[10];
GuiStatus[101] := StatusWords[11];
GuiStatus[102] := StatusWords[19];
GuiStatus[103] := StatusWords[20];
GuiStatus[104] := StatusWords[21];
GuiStatus[105] := StatusWords[22];
GuiStatus[106] := StatusWords[23];
GuiStatus[107] := StatusWords[24];
GuiStatus[108] := StatusWords[25];
GuiStatus[109] := StatusWords[16];
GuiStatus[110] := StatusWords[17];
GuiStatus[111] := StatusWords[18];

ScaraOpcuaMonitorPublisher(
    InputImage := VisualExtensionInput,
    LegacyStatus := GuiStatus,
    MonitorFrame := GVL_SCARA_OPCUA.MonitorFrame);

(* Read-only status bridge: no command mailbox consumption or machine outputs. *)
StudioPayloadDecisionRelay(
    DecisionIn := GVL_SCARA_STUDIO_PAYLOAD.StudioPayloadDecisionIn,
    DecisionOut := GVL_SCARA_STUDIO_PAYLOAD.StudioPayloadDecision);

(* Publish emergency telemetry only when both the cyclic frame worker
   and the DI quality, age, schema, and acquisition identity are valid.
   IR90 is limited to 100 ms; the existing frame-age gate remains 700 ms. *)
GVL_SCARA_EMERGENCY.StatusValid :=
    (PositionFeedbackAgeMs <> WORD#16#FFFF) AND
    (PositionFeedbackAgeMs < WORD#700) AND
    ((Telemetry_Registers[80] = WORD#7) OR
     (Telemetry_Registers[80] = WORD#8)) AND
    ((Telemetry_Registers[71] AND WORD#16#0001) <> WORD#0) AND
    ((Telemetry_Registers[71] AND WORD#16#0008) = WORD#0) AND
    (Telemetry_Registers[90] <> WORD#16#FFFF) AND
    (Telemetry_Registers[90] <= WORD#100) AND
    ((Telemetry_Registers[14] AND WORD#16#0003) = WORD#16#0003) AND
    (Telemetry_Registers[15] = WORD#1);
IF GVL_SCARA_EMERGENCY.StatusValid THEN
    GVL_SCARA_EMERGENCY.EmergencyInputActive :=
        (Telemetry_Registers[4] AND WORD#16#0004) = WORD#0;
    GVL_SCARA_EMERGENCY.EmergencyLatched :=
        (Telemetry_Registers[81] AND WORD#16#0200) <> WORD#0;
    GVL_SCARA_EMERGENCY.LatchSupported :=
        (Telemetry_Registers[81] AND WORD#16#0400) <> WORD#0;
    GVL_SCARA_EMERGENCY.Safe :=
        (Telemetry_Registers[81] AND WORD#16#0001) <> WORD#0;
    (* IR10/IR11 are high-WORD-first. Update only from a valid DI sample. *)
    GVL_SCARA_EMERGENCY.StatusSampleSequence :=
        WORD_TO_UDINT(Telemetry_Registers[10]) * UDINT#65536 +
        WORD_TO_UDINT(Telemetry_Registers[11]);
ELSE
    (* Invalid input must never appear safe. Preserve last sample sequence. *)
    GVL_SCARA_EMERGENCY.EmergencyInputActive := TRUE;
    GVL_SCARA_EMERGENCY.EmergencyLatched := TRUE;
    GVL_SCARA_EMERGENCY.LatchSupported := FALSE;
    GVL_SCARA_EMERGENCY.Safe := FALSE;
END_IF;
