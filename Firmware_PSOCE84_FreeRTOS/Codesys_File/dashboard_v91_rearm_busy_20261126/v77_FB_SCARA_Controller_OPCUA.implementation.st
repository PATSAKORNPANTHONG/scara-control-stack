(* Visual action result fields are one-scan events. PLC_PRG calls the bridge
   before this FB, so the bridge consumes these results on the next task scan. *)
VisualAcceptedActionId := UDINT#0;
VisualAcceptedResult := WORD#0;
VisualAcceptedReason := WORD#0;
VisualTerminalActionId := UDINT#0;
VisualTerminalResult := WORD#0;
VisualTerminalReason := WORD#0;
AutoMoveZCommandSelected := FALSE;
AutoMoveZRequestHandled := FALSE;
MoveSpeedRequestRPM := Speed_RPM;
MoveAccelerationRequest := Acceleration;
ExtensionSettingsResult := WORD#0;
ExtensionSettingsResultTransactionId := UDINT#0;
ExtensionSettingsResultRequestId := UDINT#0;
ExtensionSettingsRejectReason := WORD#0;

(* A lost or reset PSoC feedback source invalidates every established axis
   reference. The bridge pulses this before the controller call in the same
   PLC_PRG scan; any staged Home is aborted and cannot reassert HomedMask. *)
IF UAReferenceResetPulse THEN
    HomedMask := WORD#0;
    UAHomeOffsetCycleLocal := FALSE;
    HomePhase := WORD#0;
    HomeReadRemainingMask := WORD#0;
    HomeMaskPending := WORD#0;
    UAHomeConfigOnly := FALSE;
    IF CommandPending THEN
        (* The outstanding command may or may not have reached firmware. Stop
           retransmitting its image, but retain Sequence and AcceptedSequence
           so a late ACK cannot be mistaken for the replacement STOP. The
           reset pulse never turns this unknown outcome into DONE. *)
        CommandPending := FALSE;
        MotionCommit := FALSE;
        CommandAckTimedOut := TRUE;
        CommandRejected := TRUE;
        RejectReason := WORD#11;
        FOR I := 0 TO 15 DO MotionImage[I] := WORD#0; END_FOR;
    END_IF;
    ReleaseCommandPending := FALSE;
    ReleaseArmed := FALSE;
    ReleaseMaskArmed := WORD#0;
    IF AutoMoveZActive THEN
        VisualTerminalActionId := AutoMoveZActionIdLocal;
        VisualTerminalResult := WORD#4;
        VisualTerminalReason := WORD#3;
        AutoMoveZActive := FALSE;
        AutoMoveZAcknowledged := FALSE;
    END_IF;
    IF UAActionActiveLocal THEN
        UAActionState := WORD#4;
        UAActionReason := WORD#3;
        UAActionActiveLocal := FALSE;
    END_IF;
END_IF;

(* The UA bridge has already validated ownership, arm state, freshness and
   parameters.  Keep the controller as the only command path and retain its
   firmware correlation, online, soft-limit and I/O checks. *)
UACommandAuthorized := UARequestPulse AND UAOwnerActive AND
    (UASessionId <> UDINT#0) AND (UARequestId <> UDINT#0) AND
    ((UAOperation = WORD#7) OR
     (UAControlPermitted AND
      (UAControlEnabled OR (UAOperation = WORD#8) OR (UAOperation = WORD#12))));
LocalManualPermitted := ManualPermitted AND NOT UAOwnerActive;
UAIOArmedLocal := ManualIOArmed OR (UAControlPermitted AND UAControlEnabled);
UACommandInScan := FALSE;
UAIsCountMove := FALSE;
UAIsJog := FALSE;
UAIsIOWrite := FALSE;
ManualEdgeDOGroup := FALSE;
IF UARequestPulse THEN
    UAActionSessionId := UASessionId;
    UAActionRequestId := UARequestId;
    UAActionState := WORD#1;
    UAActionReason := WORD#0;
    UAActionActiveLocal := TRUE;
    UAActionExpectedSequence := WORD#0;
    UAActionExpectedCommand := WORD#0;
    UAActionExpectedMask := WORD#0;
    UAActionFinalSequenceAssigned := FALSE;
    UAActionStartRequestCount := RTUDiagnostics[0];
    UAHomeConfigAxisRead := WORD#16#FFFF;
    UAHomeConfigFirmwareSequence := WORD#0;
    UAAckAxisMask := WORD#0;
    UAAckFirmwareCommand := WORD#0;
    UAAckFinalSequence := WORD#0;
    CommandRejected := FALSE;
    RejectReason := WORD#0;
    IF NOT UACommandAuthorized THEN
        UAActionState := WORD#3;
        UAActionReason := WORD#5;
        UAActionActiveLocal := FALSE;
    ELSIF (UAOperation = WORD#14) OR (UAOperation = WORD#15) OR
          (UAOperation = WORD#16) THEN
        UAIsIOWrite := TRUE;
        IF UAOperation = WORD#15 THEN
            AO_Channel := UAIOChannel + USINT#1;
            AO_Value := UAIOValue;
            AO_Apply := TRUE;
        ELSE
            DO_Channel := UAIOChannel + USINT#1;
            DO_Value := UAIOValue = WORD#1;
            IF UAOperation = WORD#14 THEN DO_Apply := TRUE;
            ELSE ManualEdgeDOGroup := TRUE; END_IF;
        END_IF;
        UAActionActiveLocal := FALSE; (* Bridge waits for raw PSoC echo. *)
    ELSIF UAOperation = WORD#7 THEN
        (* Correlated STOP is exact-owner authenticated but always bypasses
           ARM, busy, and the ordinary arbiter permission edge. *)
        StopRequestPending := TRUE;
        IF UAHomeOffsetCycleLocal THEN
            HomedMask := HomedMask AND NOT HomeMaskPending;
        END_IF;
        UAHomeOffsetCycleLocal := FALSE;
        HomePhase := WORD#0;
        HomeReadRemainingMask := WORD#0;
        UAHomeConfigOnly := FALSE;
        ReleaseCommandPending := FALSE;
        ReleaseArmed := FALSE;
        ReleaseMaskArmed := WORD#0;
        AutoMoveZActive := FALSE;
        UACommandInScan := TRUE;
    ELSIF UAOperation = WORD#9 THEN
        UAIsJog := TRUE;
        IF ((UAAxisMask = WORD#1) AND (UAAxisSpeed_RPM[0] >= UINT#1) AND (UAAxisSpeed_RPM[0] <= UINT#3000)) OR
           ((UAAxisMask = WORD#2) AND (UAAxisSpeed_RPM[1] >= UINT#1) AND (UAAxisSpeed_RPM[1] <= UINT#3000)) OR
           ((UAAxisMask = WORD#4) AND (UAAxisSpeed_RPM[2] >= UINT#1) AND (UAAxisSpeed_RPM[2] <= UINT#3000)) THEN
            UACommandInScan := TRUE;
        ELSE
            UAActionState := WORD#3; UAActionReason := WORD#10;
            UAActionActiveLocal := FALSE;
        END_IF;
    ELSIF UAOperation = WORD#10 THEN
        UAHomeConfigOnly := FALSE;
        UAHomeOffsetOverride := FALSE;
        HomeAxisMask := UAAxisMask;
        HomeTimeoutRequest_ms := UATimeout_ms;
        UACommandInScan := TRUE;
        FOR I := 0 TO 2 DO
            HomeSpeedRequest_RPM[I] := HomeSpeed_RPM[I];
            IF (UAAxisMask AND SHL(WORD#1, I)) <> WORD#0 THEN
                IF (UAAxisSpeed_RPM[I] < UINT#1) OR (UAAxisSpeed_RPM[I] > UINT#3000) THEN
                    UAActionState := WORD#3; UAActionReason := WORD#10;
                    UAActionActiveLocal := FALSE; UACommandInScan := FALSE;
                ELSE HomeSpeedRequest_RPM[I] := UAAxisSpeed_RPM[I]; END_IF;
            END_IF;
        END_FOR;
    ELSIF UAOperation = WORD#11 THEN
        UAHomeConfigOnly := FALSE;
        UAHomeOffsetOverride := TRUE;
        HomeAxisMask := UAAxisMask;
        HomeTimeoutRequest_ms := UATimeout_ms;
        HomeOffsetCommonSpeedRequest_RPM := UINT#0;
        HomeOffsetAccelerationRequest := UAAcceleration;
        UACommandInScan := TRUE;
        FOR I := 0 TO 2 DO
            HomeOffsetSpeedRequest_RPM[I] := UINT#0;
            IF (UAAxisMask AND SHL(WORD#1, I)) <> WORD#0 THEN
                IF (UAAxisSpeed_RPM[I] < UINT#1) OR (UAAxisSpeed_RPM[I] > UINT#3000) THEN
                    UAActionState := WORD#3; UAActionReason := WORD#10;
                    UAActionActiveLocal := FALSE; UACommandInScan := FALSE;
                ELSE
                    HomeOffsetSpeedRequest_RPM[I] := UAAxisSpeed_RPM[I];
                    IF UAAxisSpeed_RPM[I] > HomeOffsetCommonSpeedRequest_RPM THEN
                        HomeOffsetCommonSpeedRequest_RPM := UAAxisSpeed_RPM[I];
                    END_IF;
                END_IF;
            END_IF;
        END_FOR;
    ELSIF UAOperation = WORD#17 THEN
        (* OP17 is one externally correlated Home+Offset cycle. Reuse the
           OP11 configuration and CMD10 path without changing retained HmSpeed. *)
        UAHomeConfigOnly := FALSE;
        UAHomeOffsetOverride := TRUE;
        UAHomeOffsetCycleLocal := TRUE;
        HomeAxisMask := UAAxisMask;
        HomeTimeoutRequest_ms := UATimeout_ms;
        HomeOffsetCommonSpeedRequest_RPM := UINT#0;
        HomeOffsetAccelerationRequest := UAAcceleration;
        UACommandInScan := TRUE;
        FOR I := 0 TO 2 DO
            HomeOffsetSpeedRequest_RPM[I] := UINT#0;
            IF (UAAxisMask AND SHL(WORD#1, I)) <> WORD#0 THEN
                IF (UAAxisSpeed_RPM[I] < UINT#1) OR (UAAxisSpeed_RPM[I] > UINT#3000) THEN
                    UAActionState := WORD#3; UAActionReason := WORD#10;
                    UAActionActiveLocal := FALSE; UACommandInScan := FALSE;
                    UAHomeOffsetOverride := FALSE;
                    UAHomeOffsetCycleLocal := FALSE;
                ELSE
                    HomeOffsetSpeedRequest_RPM[I] := UAAxisSpeed_RPM[I];
                    IF UAAxisSpeed_RPM[I] > HomeOffsetCommonSpeedRequest_RPM THEN
                        HomeOffsetCommonSpeedRequest_RPM := UAAxisSpeed_RPM[I];
                    END_IF;
                END_IF;
            END_IF;
        END_FOR;
    ELSIF UAOperation = WORD#12 THEN
        UAHomeConfigOnly := TRUE;
        UAHomeOffsetOverride := FALSE;
        HomeAxisMask := SHL(WORD#1, USINT_TO_INT(UAHomeConfigAxis));
        HomeTimeoutRequest_ms := UATimeout_ms;
        UACommandInScan := TRUE;
    ELSIF UAOperation = WORD#13 THEN
        UAIsCountMove := TRUE;
        IF (UAAcceleration >= UINT#1) AND (UAAcceleration <= UINT#255) AND
           (UATimeout_ms >= UDINT#1) AND (UATimeout_ms <= UDINT#600000) THEN
            FOR I := 0 TO 2 DO TargetCounts[I] := UATargetCounts[I]; END_FOR;
            MoveAccelerationRequest := UAAcceleration;
            CommandTimeout_ms := UATimeout_ms;
            MoveRequest := TRUE;
            UACommandInScan := TRUE;
        ELSE
            UAActionState := WORD#3; UAActionReason := WORD#10;
            UAActionActiveLocal := FALSE;
        END_IF;
    ELSIF (UAOperation = WORD#5) OR (UAOperation = WORD#6) OR
          (UAOperation = WORD#7) OR (UAOperation = WORD#8) THEN
        UACommandInScan := TRUE;
    ELSE
        UAActionState := WORD#3; UAActionReason := WORD#9;
        UAActionActiveLocal := FALSE;
    END_IF;
END_IF;

(* Apply the requested J1 trial bounds once. The version marker is retained, so later saved calibration is not overwritten. *)
IF J1RangeMigrationVersion = USINT#0 THEN
    J1_Min_deg := LREAL#-30.0;
    J1_Max_deg := LREAL#210.0;
    J1RangeMigrationVersion := USINT#1;
END_IF;

(* Load the non-retained Visu editor from the PLC's retained settings once per
   FB startup. Subsequent operator edits remain staged until SaveSettings. *)
IF NOT VisuSettingsInitialized THEN
    VisuStepCounts := StepCounts;
    VisuSpeed_RPM := Speed_RPM;
    VisuAcceleration := Acceleration;
    VisuTimeout_ms := Timeout_ms;
    VisuTargetX_cm := TargetX_cm;
    VisuTargetY_cm := TargetY_cm;
    VisuTargetZ_mm := TargetZ_mm;
    VisuElbowMode := ElbowMode;
    VisuSelectedPoint := SelectedPoint;
    VisuPointNameInput := PointNameInput;
    VisuLink1_cm := Link1_cm;
    VisuLink2_cm := Link2_cm;
    VisuMotorCountsPerRev := MotorCountsPerRev;
    VisuGearJ1 := GearJ1;
    VisuGearJ2 := GearJ2;
    VisuZeroJ1_Count := ZeroJ1_Count;
    VisuZeroJ2_Count := ZeroJ2_Count;
    VisuJ1_CountSign := J1_CountSign;
    VisuJ2_CountSign := J2_CountSign;
    VisuJ1_Min_deg := J1_Min_deg;
    VisuJ1_Max_deg := J1_Max_deg;
    VisuJ2_Min_deg := J2_Min_deg;
    VisuJ2_Max_deg := J2_Max_deg;
    VisuJ1_CompReference_Count := J1_CompReference_Count;
    VisuJ2_Compensation_Count := J2_Compensation_Count;
    VisuZ_Pitch_mm := Z_Pitch_mm;
    VisuZ_Gear := Z_Gear;
    VisuZ_Zero_Count := Z_Zero_Count;
    VisuZ_CountSign := Z_CountSign;
    VisuZ_Min_Count := Z_Min_Count;
    VisuZ_Max_Count := Z_Max_Count;
    FOR I := 0 TO 2 DO
        VisuHomeSpeed_RPM[I] := HomeSpeed_RPM[I];
        VisuHomeOffset_Counts[I] := HomeOffset_Counts[I];
    END_FOR;
    VisuSettingsInitialized := TRUE;
END_IF;

(* Read-only installation identity.  The vector is rebuilt from active retained
   values (never the uncommitted editor staging bank) and follows protocol v1.
   Invalid/non-finite/out-of-range geometry publishes zero, keeping the binding
   gate closed.  The CRC is a mismatch detector, not an authentication token. *)
CalibrationValidLocal :=
    (Link1_cm >= LREAL#0.001) AND (Link1_cm <= LREAL#100.0) AND
    (Link2_cm >= LREAL#0.001) AND (Link2_cm <= LREAL#100.0) AND
    (MotorCountsPerRev >= LREAL#1.0) AND (MotorCountsPerRev <= LREAL#10000000.0) AND
    (GearJ1 >= LREAL#0.001) AND (GearJ1 <= LREAL#1000.0) AND
    (GearJ2 >= LREAL#0.001) AND (GearJ2 <= LREAL#1000.0) AND
    ((J1_CountSign = SINT#-1) OR (J1_CountSign = SINT#1)) AND
    ((J2_CountSign = SINT#-1) OR (J2_CountSign = SINT#1)) AND
    (J1_Min_deg >= LREAL#-360.0) AND (J1_Min_deg <= LREAL#360.0) AND
    (J1_Max_deg >= LREAL#-360.0) AND (J1_Max_deg <= LREAL#360.0) AND
    (J1_Min_deg < J1_Max_deg) AND
    (J2_Min_deg >= LREAL#-360.0) AND (J2_Min_deg <= LREAL#360.0) AND
    (J2_Max_deg >= LREAL#-360.0) AND (J2_Max_deg <= LREAL#360.0) AND
    (J2_Min_deg < J2_Max_deg) AND
    (Z_Pitch_mm >= LREAL#0.001) AND (Z_Pitch_mm <= LREAL#1000.0) AND
    (Z_Gear >= LREAL#0.001) AND (Z_Gear <= LREAL#1000.0) AND
    ((Z_CountSign = SINT#-1) OR (Z_CountSign = SINT#1)) AND
    (Z_Min_Count < Z_Max_Count);

FOR CalibrationIndexLocal := UINT#0 TO UINT#55 DO
    CalibrationVector[CalibrationIndexLocal] := WORD#0;
END_FOR;
IF CalibrationValidLocal THEN
    FOR CalibrationIndexLocal := UINT#0 TO UINT#55 DO
        CalibrationWords[CalibrationIndexLocal] := WORD#0;
    END_FOR;
    CalibrationWords[0] := WORD#1;

    (* U32 quantities use explicit positive half-away rounding, split into
       16-bit halves before integer conversion so the full U32 range is safe. *)
    CalibrationScaledLocal := Link1_cm * LREAL#10000.0;
    IF (CalibrationScaledLocal < LREAL#0.0) OR
       (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
    ELSE
        CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
        CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
            DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
        CalibrationWords[2] := DINT_TO_WORD(CalibrationRoundedHigh);
        CalibrationWords[3] := DINT_TO_WORD(CalibrationRoundedLow);
    END_IF;
    IF CalibrationValidLocal THEN
        CalibrationScaledLocal := Link2_cm * LREAL#10000.0;
        IF (CalibrationScaledLocal < LREAL#0.0) OR
           (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
        ELSE
            CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
            CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
                DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
            CalibrationWords[4] := DINT_TO_WORD(CalibrationRoundedHigh);
            CalibrationWords[5] := DINT_TO_WORD(CalibrationRoundedLow);
        END_IF;
    END_IF;
    IF CalibrationValidLocal THEN
        CalibrationScaledLocal := MotorCountsPerRev * LREAL#1000.0;
        IF (CalibrationScaledLocal < LREAL#0.0) OR
           (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
        ELSE
            CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
            CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
                DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
            CalibrationWords[6] := DINT_TO_WORD(CalibrationRoundedHigh);
            CalibrationWords[7] := DINT_TO_WORD(CalibrationRoundedLow);
        END_IF;
    END_IF;
    IF CalibrationValidLocal THEN
        CalibrationScaledLocal := GearJ1 * LREAL#1000000.0;
        IF (CalibrationScaledLocal < LREAL#0.0) OR
           (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
        ELSE
            CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
            CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
                DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
            CalibrationWords[8] := DINT_TO_WORD(CalibrationRoundedHigh);
            CalibrationWords[9] := DINT_TO_WORD(CalibrationRoundedLow);
        END_IF;
    END_IF;
    IF CalibrationValidLocal THEN
        CalibrationScaledLocal := GearJ2 * LREAL#1000000.0;
        IF (CalibrationScaledLocal < LREAL#0.0) OR
           (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
        ELSE
            CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
            CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
                DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
            CalibrationWords[10] := DINT_TO_WORD(CalibrationRoundedHigh);
            CalibrationWords[11] := DINT_TO_WORD(CalibrationRoundedLow);
        END_IF;
    END_IF;
    IF CalibrationValidLocal THEN
        CalibrationScaledLocal := Z_Pitch_mm * LREAL#1000.0;
        IF (CalibrationScaledLocal < LREAL#0.0) OR
           (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
        ELSE
            CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
            CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
                DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
            CalibrationWords[32] := DINT_TO_WORD(CalibrationRoundedHigh);
            CalibrationWords[33] := DINT_TO_WORD(CalibrationRoundedLow);
        END_IF;
    END_IF;
    IF CalibrationValidLocal THEN
        CalibrationScaledLocal := Z_Gear * LREAL#1000000.0;
        IF (CalibrationScaledLocal < LREAL#0.0) OR
           (CalibrationScaledLocal >= LREAL#4294967295.5) THEN CalibrationValidLocal := FALSE;
        ELSE
            CalibrationRoundedHigh := TRUNC((CalibrationScaledLocal + LREAL#0.5) / LREAL#65536.0);
            CalibrationRoundedLow := TRUNC(CalibrationScaledLocal + LREAL#0.5 -
                DINT_TO_LREAL(CalibrationRoundedHigh) * LREAL#65536.0);
            CalibrationWords[34] := DINT_TO_WORD(CalibrationRoundedHigh);
            CalibrationWords[35] := DINT_TO_WORD(CalibrationRoundedLow);
        END_IF;
    END_IF;

    IF CalibrationValidLocal THEN
        CalibrationDwordLocal := DINT_TO_DWORD(ZeroJ1_Count);
        CalibrationWords[12] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[13] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(ZeroJ2_Count);
        CalibrationWords[14] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[15] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationWords[16] := INT_TO_WORD(SINT_TO_INT(J1_CountSign));
        CalibrationWords[17] := INT_TO_WORD(SINT_TO_INT(J2_CountSign));
        CalibrationScaledLocal := J1_Min_deg * LREAL#1000.0;
        IF CalibrationScaledLocal >= LREAL#0.0 THEN
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal + LREAL#0.5);
        ELSE
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal - LREAL#0.5);
        END_IF;
        CalibrationDwordLocal := DINT_TO_DWORD(CalibrationDintLocal);
        CalibrationWords[18] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[19] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationScaledLocal := J1_Max_deg * LREAL#1000.0;
        IF CalibrationScaledLocal >= LREAL#0.0 THEN
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal + LREAL#0.5);
        ELSE
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal - LREAL#0.5);
        END_IF;
        CalibrationDwordLocal := DINT_TO_DWORD(CalibrationDintLocal);
        CalibrationWords[20] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[21] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationScaledLocal := J2_Min_deg * LREAL#1000.0;
        IF CalibrationScaledLocal >= LREAL#0.0 THEN
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal + LREAL#0.5);
        ELSE
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal - LREAL#0.5);
        END_IF;
        CalibrationDwordLocal := DINT_TO_DWORD(CalibrationDintLocal);
        CalibrationWords[22] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[23] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationScaledLocal := J2_Max_deg * LREAL#1000.0;
        IF CalibrationScaledLocal >= LREAL#0.0 THEN
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal + LREAL#0.5);
        ELSE
            CalibrationDintLocal := TRUNC(CalibrationScaledLocal - LREAL#0.5);
        END_IF;
        CalibrationDwordLocal := DINT_TO_DWORD(CalibrationDintLocal);
        CalibrationWords[24] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[25] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        IF J2_CompEnabled THEN CalibrationWords[26] := WORD#1; END_IF;
        CalibrationDwordLocal := DINT_TO_DWORD(J1_CompReference_Count);
        CalibrationWords[28] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[29] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(J2_Compensation_Count);
        CalibrationWords[30] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[31] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(Z_Zero_Count);
        CalibrationWords[36] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[37] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationWords[38] := INT_TO_WORD(SINT_TO_INT(Z_CountSign));
        CalibrationDwordLocal := DINT_TO_DWORD(Z_Min_Count);
        CalibrationWords[40] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[41] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(Z_Max_Count);
        CalibrationWords[42] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[43] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(HomeOffset_Counts[0]);
        CalibrationWords[44] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[45] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(HomeOffset_Counts[1]);
        CalibrationWords[46] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[47] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        CalibrationDwordLocal := DINT_TO_DWORD(HomeOffset_Counts[2]);
        CalibrationWords[48] := DWORD_TO_WORD(SHR(CalibrationDwordLocal, 16));
        CalibrationWords[49] := DWORD_TO_WORD(CalibrationDwordLocal AND DWORD#16#FFFF);
        IF SynchronizedArrival THEN CalibrationWords[50] := WORD#1; END_IF;
        CalibrationWords[51] := WORD#1;
        CalibrationCrcLocal := UDINT#16#FFFFFFFF;
        FOR CalibrationIndexLocal := UINT#0 TO UINT#55 DO
            CalibrationCrcLocal := F_CRC32_FEED_WORD(
                CalibrationCrcLocal, CalibrationWords[CalibrationIndexLocal]);
            CalibrationVector[CalibrationIndexLocal] := CalibrationWords[CalibrationIndexLocal];
        END_FOR;
        CalibrationFingerprint := NOT CalibrationCrcLocal;
        CalibrationFingerprintValid := CalibrationFingerprint <> UDINT#0;
    ELSE
        CalibrationFingerprint := UDINT#0;
        CalibrationFingerprintValid := FALSE;
    END_IF;
ELSE
    CalibrationFingerprint := UDINT#0;
    CalibrationFingerprintValid := FALSE;
END_IF;

IF GuiApplySettings THEN
    IF LocalManualPermitted THEN
        IF (GuiSettingsMask AND WORD#1) <> WORD#0 THEN
            IF (GuiStepCounts > DINT#0) AND (GuiStepCounts <= DINT#1000000) THEN StepCounts := GuiStepCounts; END_IF;
            IF (GuiSpeed_RPM > UINT#0) AND (GuiSpeed_RPM <= UINT#3000) THEN Speed_RPM := GuiSpeed_RPM; END_IF;
            IF (GuiAcceleration > UINT#0) AND (GuiAcceleration <= UINT#255) THEN Acceleration := GuiAcceleration; END_IF;
            VisuStepCounts := StepCounts;
            VisuSpeed_RPM := Speed_RPM;
            VisuAcceleration := Acceleration;
        END_IF;
        IF (GuiSettingsMask AND WORD#2) <> WORD#0 THEN
            TargetX_cm := GuiTargetX_cm;
            TargetY_cm := GuiTargetY_cm;
            TargetZ_mm := GuiTargetZ_mm;
            IF (GuiElbowMode >= SINT#-1) AND (GuiElbowMode <= SINT#1) THEN ElbowMode := GuiElbowMode; END_IF;
            IF (GuiSpeed_RPM > UINT#0) AND (GuiSpeed_RPM <= UINT#3000) THEN Speed_RPM := GuiSpeed_RPM; END_IF;
            IF (GuiAcceleration > UINT#0) AND (GuiAcceleration <= UINT#255) THEN Acceleration := GuiAcceleration; END_IF;
            VisuTargetX_cm := TargetX_cm;
            VisuTargetY_cm := TargetY_cm;
            VisuTargetZ_mm := TargetZ_mm;
            VisuElbowMode := ElbowMode;
            VisuSpeed_RPM := Speed_RPM;
            VisuAcceleration := Acceleration;
        END_IF;
        IF (GuiSettingsMask AND WORD#4) <> WORD#0 THEN
            IF (GuiSelectedPoint >= USINT#1) AND (GuiSelectedPoint <= USINT#8) THEN SelectedPoint := GuiSelectedPoint; END_IF;
            VisuSelectedPoint := SelectedPoint;
        END_IF;
        IF (GuiSettingsMask AND WORD#8) <> WORD#0 THEN
            FOR I := 0 TO 2 DO
                IF (GuiHomeSpeed_RPM[I] > UINT#0) AND (GuiHomeSpeed_RPM[I] <= UINT#1000) THEN
                    HomeSpeed_RPM[I] := GuiHomeSpeed_RPM[I];
                END_IF;
                VisuHomeSpeed_RPM[I] := HomeSpeed_RPM[I];
            END_FOR;
        END_IF;
        SettingsStatusText := 'SAVED - READY';
    END_IF;
    GuiApplySettings := FALSE;
END_IF;

VisuSettingsDirty :=
    (VisuStepCounts <> StepCounts) OR (VisuSpeed_RPM <> Speed_RPM) OR
    (VisuAcceleration <> Acceleration) OR (VisuTimeout_ms <> Timeout_ms) OR
    (VisuTargetX_cm <> TargetX_cm) OR (VisuTargetY_cm <> TargetY_cm) OR
    (VisuTargetZ_mm <> TargetZ_mm) OR (VisuElbowMode <> ElbowMode) OR
    (VisuSelectedPoint <> SelectedPoint) OR (VisuPointNameInput <> PointNameInput) OR
    (VisuLink1_cm <> Link1_cm) OR (VisuLink2_cm <> Link2_cm) OR
    (VisuMotorCountsPerRev <> MotorCountsPerRev) OR (VisuGearJ1 <> GearJ1) OR
    (VisuGearJ2 <> GearJ2) OR (VisuZeroJ1_Count <> ZeroJ1_Count) OR
    (VisuZeroJ2_Count <> ZeroJ2_Count) OR (VisuJ1_CountSign <> J1_CountSign) OR
    (VisuJ2_CountSign <> J2_CountSign) OR (VisuJ1_Min_deg <> J1_Min_deg) OR
    (VisuJ1_Max_deg <> J1_Max_deg) OR (VisuJ2_Min_deg <> J2_Min_deg) OR
    (VisuJ2_Max_deg <> J2_Max_deg) OR
    (VisuJ1_CompReference_Count <> J1_CompReference_Count) OR
    (VisuJ2_Compensation_Count <> J2_Compensation_Count) OR
    (VisuZ_Pitch_mm <> Z_Pitch_mm) OR (VisuZ_Gear <> Z_Gear) OR
    (VisuZ_Zero_Count <> Z_Zero_Count) OR (VisuZ_CountSign <> Z_CountSign) OR
    (VisuZ_Min_Count <> Z_Min_Count) OR (VisuZ_Max_Count <> Z_Max_Count) OR
    (VisuHomeSpeed_RPM[0] <> HomeSpeed_RPM[0]) OR
    (VisuHomeSpeed_RPM[1] <> HomeSpeed_RPM[1]) OR
    (VisuHomeSpeed_RPM[2] <> HomeSpeed_RPM[2]) OR
    (VisuHomeOffset_Counts[0] <> HomeOffset_Counts[0]) OR
    (VisuHomeOffset_Counts[1] <> HomeOffset_Counts[1]) OR
    (VisuHomeOffset_Counts[2] <> HomeOffset_Counts[2]);
(* Validate the complete staged bank before any retained setting is changed.
   Individual bounds intentionally retain the installed robot's current
   calibration range and leave target reachability to the existing IK check. *)
VisuSettingsValid :=
    (VisuStepCounts >= DINT#1) AND (VisuStepCounts <= DINT#1000000) AND
    (VisuSpeed_RPM >= UINT#1) AND (VisuSpeed_RPM <= UINT#3000) AND
    (VisuAcceleration >= UINT#1) AND (VisuAcceleration <= UINT#255) AND
    (VisuTimeout_ms >= UDINT#1) AND (VisuTimeout_ms <= UDINT#3600000) AND
    (VisuTargetX_cm >= -(VisuLink1_cm + VisuLink2_cm)) AND
    (VisuTargetX_cm <= (VisuLink1_cm + VisuLink2_cm)) AND
    (VisuTargetY_cm >= -(VisuLink1_cm + VisuLink2_cm)) AND
    (VisuTargetY_cm <= (VisuLink1_cm + VisuLink2_cm)) AND
    (VisuTargetZ_mm >= LREAL#-10000.0) AND (VisuTargetZ_mm <= LREAL#10000.0) AND
    (VisuElbowMode >= SINT#-1) AND (VisuElbowMode <= SINT#1) AND
    (VisuSelectedPoint >= USINT#1) AND (VisuSelectedPoint <= USINT#8) AND
    (LEN(VisuPointNameInput) > 0) AND
    (VisuHomeSpeed_RPM[0] >= UINT#1) AND (VisuHomeSpeed_RPM[0] <= UINT#3000) AND
    (VisuHomeSpeed_RPM[1] >= UINT#1) AND (VisuHomeSpeed_RPM[1] <= UINT#3000) AND
    (VisuHomeSpeed_RPM[2] >= UINT#1) AND (VisuHomeSpeed_RPM[2] <= UINT#3000) AND
    (VisuLink1_cm >= LREAL#0.001) AND (VisuLink1_cm <= LREAL#100.0) AND
    (VisuLink2_cm >= LREAL#0.001) AND (VisuLink2_cm <= LREAL#100.0) AND
    (VisuMotorCountsPerRev >= LREAL#1.0) AND (VisuMotorCountsPerRev <= LREAL#10000000.0) AND
    (VisuGearJ1 >= LREAL#0.001) AND (VisuGearJ1 <= LREAL#1000.0) AND
    (VisuGearJ2 >= LREAL#0.001) AND (VisuGearJ2 <= LREAL#1000.0) AND
    ((VisuJ1_CountSign = SINT#-1) OR (VisuJ1_CountSign = SINT#1)) AND
    ((VisuJ2_CountSign = SINT#-1) OR (VisuJ2_CountSign = SINT#1)) AND
    (VisuJ1_Min_deg >= LREAL#-360.0) AND (VisuJ1_Min_deg <= LREAL#360.0) AND
    (VisuJ1_Max_deg >= LREAL#-360.0) AND (VisuJ1_Max_deg <= LREAL#360.0) AND
    (VisuJ1_Min_deg < VisuJ1_Max_deg) AND
    (VisuJ2_Min_deg >= LREAL#-360.0) AND (VisuJ2_Min_deg <= LREAL#360.0) AND
    (VisuJ2_Max_deg >= LREAL#-360.0) AND (VisuJ2_Max_deg <= LREAL#360.0) AND
    (VisuJ2_Min_deg < VisuJ2_Max_deg) AND
    (VisuJ1_CompReference_Count <> DINT#0) AND
    (VisuZ_Pitch_mm >= LREAL#0.001) AND (VisuZ_Pitch_mm <= LREAL#1000.0) AND
    (VisuZ_Gear >= LREAL#0.001) AND (VisuZ_Gear <= LREAL#1000.0) AND
    ((VisuZ_CountSign = SINT#-1) OR (VisuZ_CountSign = SINT#1)) AND
    (VisuZ_Min_Count < VisuZ_Max_Count);

(* Status layout: accepted sequence, state, fault, online mask, three signed
   32-bit encoder values, three drive status words, three signed RPM values,
   command age and active command. *)
AcceptedSequence := StatusImage[0];
State := StatusImage[1];
FaultWord := StatusImage[2];
OnlineMask := StatusImage[3] AND WORD#16#0007;
ActualCounts[0] := DWORD_TO_DINT(SHL(WORD_TO_DWORD(StatusImage[4]), 16) OR WORD_TO_DWORD(StatusImage[5]));
ActualCounts[1] := DWORD_TO_DINT(SHL(WORD_TO_DWORD(StatusImage[6]), 16) OR WORD_TO_DWORD(StatusImage[7]));
ActualCounts[2] := DWORD_TO_DINT(SHL(WORD_TO_DWORD(StatusImage[8]), 16) OR WORD_TO_DWORD(StatusImage[9]));
AxisStatus[0] := StatusImage[10]; AxisStatus[1] := StatusImage[11]; AxisStatus[2] := StatusImage[12];
AxisSpeed_RPM[0] := WORD_TO_INT(StatusImage[13]);
AxisSpeed_RPM[1] := WORD_TO_INT(StatusImage[14]);
AxisSpeed_RPM[2] := WORD_TO_INT(StatusImage[15]);
CommandAge_ms := StatusImage[16];
ActiveCommand := StatusImage[17];
Fault := (FaultWord <> WORD#0) OR (State = WORD#4);
StateIdle := (State = WORD#0) OR (State = WORD#3);
AxesOnline := (OnlineMask AND ControlAxisMask) = ControlAxisMask;
Accepted := (Sequence <> WORD#0) AND (AcceptedSequence = Sequence);
Busy := CommandPending OR (NOT StateIdle) OR (HomePhase <> WORD#0);
Commit := CommandPending;
LinkReady := SequenceInitialized;

(* Keep a busy-save rejection visible until the controller becomes idle, then
   invite a new Save click. Preserve validation feedback until a successful save. *)
IF VisuSettingsDirty THEN
    IF SettingsStatusText = 'STOP TO SAVE' THEN
        IF StateIdle AND (FaultWord = WORD#0) AND NOT CommandPending AND
           (HomePhase = WORD#0) THEN
            SettingsStatusText := 'UNAPPLIED CHANGES';
        END_IF;
    ELSIF SettingsStatusText <> 'CHECK INPUTS' THEN
        SettingsStatusText := 'UNAPPLIED CHANGES';
    END_IF;
ELSIF (SettingsStatusText = 'CHECK INPUTS') OR
      (SettingsStatusText = 'UNAPPLIED CHANGES') OR
      (SettingsStatusText = 'STOP TO SAVE') THEN
    SettingsStatusText := 'SAVED - READY';
END_IF;

HomeDirectionMask := HomeConfigImage[0] AND WORD#16#0007;
HomeConfigValidMask := HomeConfigImage[1] AND WORD#16#0007;
HomeEndLimitMask := HomeConfigImage[2] AND WORD#16#0007;
HomeNoLimitMask := HomeConfigImage[3] AND WORD#16#0007;
RTURequestCount := RTUDiagnostics[0];
RTUSuccessCount := RTUDiagnostics[1];
RTUEmptyCount := RTUDiagnostics[2];
RTUInvalidCount := RTUDiagnostics[3];
RTULastRxLength := RTUDiagnostics[4];
RTULastResult := RTUDiagnostics[5];

(* Gateway Unit-100 local I/O status is IR79..IR81 (StatusWords[15..17]). *)
IOPReadyMask := StatusWords[15];
IOPMapVersion := StatusWords[16];
IOPGatewayStatus := StatusWords[17];
DO_WriteTrigger := FALSE;
DigitalInputs := BYTE_TO_WORD(DI_Image[0]) OR SHL(BYTE_TO_WORD(DI_Image[1]), 8);
DigitalOutputs := BYTE_TO_WORD(DO_Image[0]);
OnlineMaskText := WORD_TO_STRING(OnlineMask);
StateText := WORD_TO_STRING(State);
FaultText := WORD_TO_STRING(FaultWord);
SequenceText := WORD_TO_STRING(Sequence);
AcceptedSequenceText := WORD_TO_STRING(AcceptedSequence);
ActiveCommandText := WORD_TO_STRING(ActiveCommand);
RejectReasonText := WORD_TO_STRING(RejectReason);
EstimatedMoveText := UDINT_TO_STRING(EstimatedMove_ms);
FOR I := 0 TO 2 DO
    ActualCountText[I] := DINT_TO_STRING(ActualCounts[I]);
    TargetCountText[I] := DINT_TO_STRING(TargetCounts[I]);
    AxisStatusText[I] := WORD_TO_STRING(AxisStatus[I]);
    AxisSpeedText[I] := INT_TO_STRING(AxisSpeed_RPM[I]);
END_FOR;
AxisAngleText[0] := LREAL_TO_STRING(J1_deg);
AxisAngleText[1] := LREAL_TO_STRING(J2_deg);
CartesianXText := LREAL_TO_STRING(CurrentX_cm);
CartesianYText := LREAL_TO_STRING(CurrentY_cm);
ZPositionText := LREAL_TO_STRING(Z_mm);
RTURequestText := WORD_TO_STRING(RTURequestCount);
RTUSuccessText := WORD_TO_STRING(RTUSuccessCount);
RTUEmptyText := WORD_TO_STRING(RTUEmptyCount);
RTUInvalidText := WORD_TO_STRING(RTUInvalidCount);
HomeConfigText := WORD_TO_STRING(HomeConfigValidMask);

CountPerDegreeJ1 := (MotorCountsPerRev * GearJ1) / 360.0;
CountPerDegreeJ2 := (MotorCountsPerRev * GearJ2) / 360.0;
CountPerMmZ := (MotorCountsPerRev * Z_Gear) / Z_Pitch_mm;
ConfigurationValid := (Link1_cm > 0.0) AND (Link2_cm > 0.0) AND
    (CountPerDegreeJ1 > 0.0) AND (CountPerDegreeJ2 > 0.0) AND
    (CountPerMmZ > 0.0) AND (J1_Min_deg < J1_Max_deg) AND
    (J2_Min_deg < J2_Max_deg) AND (J1_CountSign <> 0) AND
    (J2_CountSign <> 0) AND (Z_CountSign <> 0) AND
    (J1_CompReference_Count <> 0) AND (Z_Min_Count < Z_Max_Count);
ParametersValid := (StepCounts > 0) AND (Speed_RPM >= UINT#1) AND
    (Speed_RPM <= UINT#3000) AND (Acceleration <= UINT#255) AND
    (Timeout_ms > UDINT#0) AND ((ControlAxisMask AND WORD#16#FFF8) = WORD#0) AND
    (ControlAxisMask <> WORD#0);
ActualPositionValid := ConfigurationValid AND
    (OnlineMask = WORD#16#0007) AND
    (PositionFeedbackAgeMs <> WORD#16#FFFF) AND
    (PositionFeedbackAgeMs < WORD#700);

IF ConfigurationValid THEN
    CompRatio := DINT_TO_LREAL(J2_Compensation_Count) / DINT_TO_LREAL(J1_CompReference_Count);
    CurrentJ1 := (DINT_TO_LREAL(ActualCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) /
        CountPerDegreeJ1 * SINT_TO_LREAL(J1_CountSign);
    CompCount := 0;
    IF J2_CompEnabled THEN
        CompCount := LREAL_TO_LINT(
            (DINT_TO_LREAL(ActualCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) * CompRatio);
    END_IF;
    CurrentJ2 := ((DINT_TO_LREAL(ActualCounts[1]) - DINT_TO_LREAL(ZeroJ2_Count)) -
        LINT_TO_LREAL(CompCount)) /
        CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign);
    CurrentZ := (DINT_TO_LREAL(ActualCounts[2]) - DINT_TO_LREAL(Z_Zero_Count)) /
        CountPerMmZ * SINT_TO_LREAL(Z_CountSign);
    J1_deg := CurrentJ1;
    J2_deg := CurrentJ2;
    Z_mm := CurrentZ;
    CurrentX_cm := -Link1_cm * COS(CurrentJ1 * 3.14159265358979 / 180.0) -
        Link2_cm * COS((CurrentJ1 + CurrentJ2) * 3.14159265358979 / 180.0);
    CurrentY_cm := Link1_cm * SIN(CurrentJ1 * 3.14159265358979 / 180.0) +
        Link2_cm * SIN((CurrentJ1 + CurrentJ2) * 3.14159265358979 / 180.0);
END_IF;

EdgeEnable(CLK := EnableDrives); EdgeDisable(CLK := DisableDrives);
EdgeStop(CLK := StopAll); EdgeReset(CLK := ResetFault);
EdgeHome(CLK := Home); EdgeHomeJ1(CLK := HomeJ1);
EdgeHomeJ2(CLK := HomeJ2); EdgeHomeJ3(CLK := HomeJ3);
EdgeHomeOffset(CLK := HomeOffset); EdgeSaveSettings(CLK := SaveSettings);
EdgeJ1Minus(CLK := JogJ1Minus); EdgeJ1Plus(CLK := JogJ1Plus);
EdgeJ2Minus(CLK := JogJ2Minus); EdgeJ2Plus(CLK := JogJ2Plus);
EdgeJ3Minus(CLK := JogJ3Minus); EdgeJ3Plus(CLK := JogJ3Plus);
EdgeMoveXY(CLK := MoveXY); EdgeMoveXYZ(CLK := MoveXYZ);
EdgePreview(CLK := SolvePreview); EdgeMoveSaved(CLK := MoveSavedPoint);
EdgeSavePoint(CLK := SavePoint); EdgeRelease(CLK := ReleaseRequest);
EdgeHold(CLK := HoldRequest); EdgeDO(CLK := DO_Apply); EdgeAO(CLK := AO_Apply);

(* Sample every raw input even while another owner holds the arbiter. Filtering
   only the R_TRIG clock would replay a button that stayed high through unlock. *)
ManualEdgeEnable := EdgeEnable.Q AND LocalManualPermitted;
ManualEdgeDisable := EdgeDisable.Q AND LocalManualPermitted;
ManualEdgeReset := EdgeReset.Q AND LocalManualPermitted;
ManualEdgeHome := EdgeHome.Q AND LocalManualPermitted;
ManualEdgeHomeJ1 := EdgeHomeJ1.Q AND LocalManualPermitted;
ManualEdgeHomeJ2 := EdgeHomeJ2.Q AND LocalManualPermitted;
ManualEdgeHomeJ3 := EdgeHomeJ3.Q AND LocalManualPermitted;
ManualEdgeHomeOffset := EdgeHomeOffset.Q AND LocalManualPermitted;
ManualEdgeSaveSettings := EdgeSaveSettings.Q AND LocalManualPermitted;
ManualEdgeJ1Minus := EdgeJ1Minus.Q AND LocalManualPermitted;
ManualEdgeJ1Plus := EdgeJ1Plus.Q AND LocalManualPermitted;
ManualEdgeJ2Minus := EdgeJ2Minus.Q AND LocalManualPermitted;
ManualEdgeJ2Plus := EdgeJ2Plus.Q AND LocalManualPermitted;
ManualEdgeJ3Minus := EdgeJ3Minus.Q AND LocalManualPermitted;
ManualEdgeJ3Plus := EdgeJ3Plus.Q AND LocalManualPermitted;
ManualEdgeMoveXY := EdgeMoveXY.Q AND LocalManualPermitted;
ManualEdgeMoveXYZ := EdgeMoveXYZ.Q AND LocalManualPermitted;
ManualEdgePreview := EdgePreview.Q AND LocalManualPermitted;
ManualEdgeMoveSaved := EdgeMoveSaved.Q AND LocalManualPermitted;
ManualEdgeSavePoint := EdgeSavePoint.Q AND LocalManualPermitted;
ManualEdgeRelease := EdgeRelease.Q AND LocalManualPermitted;
ManualEdgeHold := EdgeHold.Q AND LocalManualPermitted;
ManualEdgeDO := (EdgeDO.Q AND LocalManualPermitted) OR
                (UACommandAuthorized AND (UAOperation = WORD#14));
ManualEdgeAO := (EdgeAO.Q AND LocalManualPermitted) OR
                (UACommandAuthorized AND (UAOperation = WORD#15));

(* Do not let an operator accidentally run against values still in the Visu
   editor. STOP, disable, and I/O safety paths remain available. *)
ManualMotionBlocked := VisuSettingsDirty AND
    (ManualEdgeHome OR ManualEdgeHomeJ1 OR ManualEdgeHomeJ2 OR ManualEdgeHomeJ3 OR
     ManualEdgeHomeOffset OR ManualEdgeJ1Minus OR ManualEdgeJ1Plus OR
     ManualEdgeJ2Minus OR ManualEdgeJ2Plus OR ManualEdgeJ3Minus OR
     ManualEdgeJ3Plus OR ManualEdgeMoveXY OR ManualEdgeMoveXYZ OR
     ManualEdgePreview OR ManualEdgeMoveSaved OR ManualEdgeSavePoint);
IF ManualMotionBlocked THEN
    ManualEdgeHome := FALSE;
    ManualEdgeHomeJ1 := FALSE;
    ManualEdgeHomeJ2 := FALSE;
    ManualEdgeHomeJ3 := FALSE;
    ManualEdgeHomeOffset := FALSE;
    ManualEdgeJ1Minus := FALSE;
    ManualEdgeJ1Plus := FALSE;
    ManualEdgeJ2Minus := FALSE;
    ManualEdgeJ2Plus := FALSE;
    ManualEdgeJ3Minus := FALSE;
    ManualEdgeJ3Plus := FALSE;
    ManualEdgeMoveXY := FALSE;
    ManualEdgeMoveXYZ := FALSE;
    ManualEdgePreview := FALSE;
    ManualEdgeMoveSaved := FALSE;
    ManualEdgeSavePoint := FALSE;
    CommandRejected := TRUE;
    RejectReason := WORD#7;
END_IF;

(* A second release request within five seconds is required before releasing
   the selected drives for hand-guiding. This is an operator safeguard, not a
   substitute for supporting the arm or isolating stored energy. *)
ReleaseArmTimer(IN := ReleaseArmed, PT := T#5s);
IF ReleaseArmTimer.Q THEN ReleaseArmed := FALSE; ReleaseMaskArmed := WORD#0; END_IF;
IF ManualEdgeRelease THEN
    IF NOT ReleaseArmed THEN
        ReleaseArmed := TRUE;
        ReleaseMaskArmed := ReleaseAxisMask AND WORD#16#0007;
    ELSIF (ReleaseAxisMask = ReleaseMaskArmed) AND (ReleaseAxisMask <> WORD#0) THEN
        IF StateIdle AND (FaultWord = WORD#0) AND
           ((OnlineMask AND ReleaseAxisMask) = ReleaseAxisMask) AND
           ((ReleaseAxisMask AND WORD#16#0001) = WORD#0 OR AxisStatus[0] = WORD#1) AND
           ((ReleaseAxisMask AND WORD#16#0002) = WORD#0 OR AxisStatus[1] = WORD#1) AND
           ((ReleaseAxisMask AND WORD#16#0004) = WORD#0 OR AxisStatus[2] = WORD#1) THEN
            ReleaseArmed := FALSE;
            ReleaseMaskArmed := WORD#0;
            ReleaseCommandPending := TRUE;
            ReleaseMaskArmed := ReleaseAxisMask;
        ELSE
            CommandRejected := TRUE;
            RejectReason := WORD#6;
            ReleaseArmed := FALSE;
        END_IF;
    ELSE
        ReleaseMaskArmed := ReleaseAxisMask AND WORD#16#0007;
    END_IF;
END_IF;

(* OP17 gets one timeout across each logical command stage. Its
   phase substeps (dispatch, completion, and config settle) do not restart it.
   HomeReadRemainingMask stays fixed through phases 10/11/12 and identifies the
   config axis until phase 12 consumes that axis. Other Home paths preserve the
   original raw-phase timeout behavior. *)
IF UAHomeOffsetCycleLocal AND
   ((HomePhase = WORD#5) OR (HomePhase = WORD#6)) THEN
    HomeTimeoutTimer(IN := (HomeTimeoutPhase = WORD#5),
                     PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
    HomeTimeoutPhase := WORD#5;
ELSIF UAHomeOffsetCycleLocal AND
      ((HomePhase = WORD#10) OR (HomePhase = WORD#11) OR
       (HomePhase = WORD#12)) THEN
    IF (HomeReadRemainingMask AND WORD#1) <> WORD#0 THEN
        HomeTimeoutTimer(IN := (HomeTimeoutPhase = WORD#101),
                         PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
        HomeTimeoutPhase := WORD#101;
    ELSIF (HomeReadRemainingMask AND WORD#2) <> WORD#0 THEN
        HomeTimeoutTimer(IN := (HomeTimeoutPhase = WORD#102),
                         PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
        HomeTimeoutPhase := WORD#102;
    ELSE
        HomeTimeoutTimer(IN := (HomeTimeoutPhase = WORD#103),
                         PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
        HomeTimeoutPhase := WORD#103;
    END_IF;
ELSIF UAHomeOffsetCycleLocal AND
      ((HomePhase = WORD#30) OR (HomePhase = WORD#31)) THEN
    HomeTimeoutTimer(IN := (HomeTimeoutPhase = WORD#30),
                     PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
    HomeTimeoutPhase := WORD#30;
ELSIF UAHomeOffsetCycleLocal AND
      ((HomePhase = WORD#40) OR (HomePhase = WORD#41)) THEN
    HomeTimeoutTimer(IN := (HomeTimeoutPhase = WORD#40),
                     PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
    HomeTimeoutPhase := WORD#40;
ELSE
    HomeTimeoutTimer(IN := (HomePhase <> WORD#0) AND
                      (HomePhase = HomeTimeoutPhase),
                     PT := UDINT_TO_TIME(HomeTimeoutRequest_ms));
    HomeTimeoutPhase := HomePhase;
END_IF;
HomeSettleTimer(IN := (HomePhase = WORD#12), PT := T#250ms);

(* Do not seed a new command sequence from the initial zeroed I/O image.
   Wait for a changing PSoC diagnostic word, then use its live ACK. *)
IF NOT StatusSampleSeen THEN
    LastRTURequestCount := RTUDiagnostics[0];
    StatusSampleSeen := TRUE;
ELSIF NOT SequenceInitialized AND (RTUDiagnostics[0] <> LastRTURequestCount) THEN
    Sequence := AcceptedSequence;
    SequenceInitialized := TRUE;
END_IF;
LinkReady := SequenceInitialized;

(* The CODESYS FC16 channel is cyclic. It repeats the same sequence-tagged
   mailbox image until the PSoC ACKs it; PSoC sequence de-duplication makes
   duplicate copies idempotent. Stop transmitting after 1 s without ACK. *)
CommandAckTimer(IN := CommandPending AND NOT CommandAckTimedOut, PT := T#1s);
IF CommandPending THEN
    IF AcceptedSequence = Sequence THEN
        CommandPending := FALSE;
        MotionCommit := FALSE;
        CommandAckTimedOut := FALSE;
        (* Retire the acknowledged mailbox; cyclic FC16 then sends a neutral
           image rather than replaying an old command. *)
        FOR I := 0 TO 15 DO MotionImage[I] := WORD#0; END_FOR;
        IF RejectReason = WORD#11 THEN
            CommandRejected := FALSE;
            RejectReason := WORD#0;
        END_IF;
    ELSIF CommandAckTimer.Q THEN
        CommandPending := FALSE;
        MotionCommit := FALSE;
        CommandAckTimedOut := TRUE;
        CommandRejected := TRUE;
        RejectReason := WORD#11;
        FOR I := 0 TO 15 DO MotionImage[I] := WORD#0; END_FOR;
    ELSE
        MotionCommit := TRUE;
    END_IF;
ELSE
    MotionCommit := FALSE;
END_IF;

(* A PSoC ACK can arrive after the transport watchdog has retired the mailbox.
   Reconcile that late ACK against the unchanged sequence; never resend it with
   a new sequence. The Home phase (if still active) can then continue waiting
   for the matching command to reach DONE. If the Home phase already timed out,
   this only corrects the communication diagnostic; it does not claim homed. *)
IF (NOT CommandPending) AND CommandAckTimedOut AND
   (Sequence <> WORD#0) AND (AcceptedSequence = Sequence) THEN
    CommandAckTimedOut := FALSE;
    MotionCommit := FALSE;
    IF RejectReason = WORD#11 THEN
        CommandRejected := FALSE;
        RejectReason := WORD#0;
    END_IF;
    IF LateAckRecoveryCount <> WORD#16#FFFF THEN
        LateAckRecoveryCount := LateAckRecoveryCount + WORD#1;
    END_IF;
END_IF;

(* Clear one-shot button variables after sampling their edges. *)
EnableDrives := FALSE; DisableDrives := FALSE; StopAll := FALSE; ResetFault := FALSE;
Home := FALSE; HomeOffset := FALSE;
HomeJ1 := FALSE; HomeJ2 := FALSE; HomeJ3 := FALSE;
SaveSettings := FALSE;
JogJ1Minus := FALSE; JogJ1Plus := FALSE; JogJ2Minus := FALSE; JogJ2Plus := FALSE;
JogJ3Minus := FALSE; JogJ3Plus := FALSE; MoveXY := FALSE; MoveXYZ := FALSE;
SolvePreview := FALSE; MoveSavedPoint := FALSE; SavePoint := FALSE;
ReleaseRequest := FALSE; HoldRequest := FALSE; DO_Apply := FALSE; AO_Apply := FALSE;

(* Complete staged Home -> config check -> optional HmSpeed write -> Home/Offset
   flow only after the PSoC reports the expected sequence DONE. *)
IF HomeTimeoutTimer.Q AND (HomePhase <> WORD#0) THEN
    HomePhase := WORD#0;
    HomeReadRemainingMask := WORD#0;
    IF UAHomeOffsetCycleLocal THEN
        UAHomeOffsetCycleLocal := FALSE;
        UAHomeOffsetOverride := FALSE;
    END_IF;
    HomedMask := WORD#0;
    CommandRejected := TRUE;
    IF NOT CommandAckTimedOut THEN RejectReason := WORD#6; END_IF;
    IF UAActionActiveLocal THEN
        UAActionState := WORD#4;
        UAActionReason := WORD#7;
        UAActionActiveLocal := FALSE;
    END_IF;
END_IF;
IF (HomePhase = WORD#6) AND (AcceptedSequence = HomeExpectedSequence) AND
   (ActiveCommand = WORD#2) AND (State = WORD#3) AND (FaultWord = WORD#0) THEN
    HomePhase := WORD#10;
END_IF;
IF (HomePhase = WORD#11) AND (AcceptedSequence = HomeExpectedSequence) AND
   (State = WORD#3) AND (FaultWord = WORD#0) THEN
    IF (NOT UAHomeOffsetCycleLocal) OR (ActiveCommand = WORD#8) THEN
        HomePhase := WORD#12;
    END_IF;
END_IF;
IF (HomePhase = WORD#12) AND HomeSettleTimer.Q THEN
    IF UAHomeConfigOnly THEN
        UAHomeConfigAxisRead := USINT_TO_WORD(UAHomeConfigAxis);
        UAHomeConfigFirmwareSequence := HomeExpectedSequence;
        HomePhase := WORD#0;
        HomeReadRemainingMask := WORD#0;
        UAHomeConfigOnly := FALSE;
    ELSIF ((HomeConfigValidMask AND HomeReadAxisMask) <> HomeReadAxisMask) OR
       ((HomeNoLimitMask AND HomeReadAxisMask) <> WORD#0) THEN
        HomePhase := WORD#0;
        HomeReadRemainingMask := WORD#0;
        CommandRejected := TRUE;
        RejectReason := WORD#8;
    ELSE
        HomeReadRemainingMask := HomeReadRemainingMask AND NOT HomeReadAxisMask;
        IF HomeReadRemainingMask <> WORD#0 THEN HomePhase := WORD#10;
        ELSIF UAActionActiveLocal AND UAHomeOffsetOverride AND
              ((UAOperation = WORD#11) OR (UAOperation = WORD#17)) THEN
            (* OP11 and OP17 verify drive configuration while keeping retained
               HmSpeed unchanged; requested RPM belongs to CMD10. *)
            HomePhase := WORD#30;
        ELSE HomePhase := WORD#20; END_IF;
    END_IF;
END_IF;
IF (HomePhase = WORD#21) AND (AcceptedSequence = HomeExpectedSequence) AND
   (State = WORD#3) AND (FaultWord = WORD#0) THEN HomePhase := WORD#30; END_IF;
IF (HomePhase = WORD#31) AND (AcceptedSequence = HomeExpectedSequence) AND
   (State = WORD#3) AND (FaultWord = WORD#0) THEN
     IF (NOT UAHomeOffsetCycleLocal) OR (ActiveCommand = WORD#10) THEN
         IF HomeUseOffset THEN HomedMask := HomedMask OR HomeMaskPending;
         ELSE HomedMask := HomedMask AND NOT HomeMaskPending;
         END_IF;
         IF UAHomeOffsetCycleLocal THEN
             HomePhase := WORD#40;
         ELSE
             HomePhase := WORD#0;
         END_IF;
     END_IF;
END_IF;
IF (HomePhase = WORD#41) AND (AcceptedSequence = HomeExpectedSequence) AND
   (ActiveCommand = WORD#2) AND (State = WORD#3) AND (FaultWord = WORD#0) THEN
    HomePhase := WORD#0;
    IF UAHomeOffsetCycleLocal THEN
        UAHomeOffsetOverride := FALSE;
        UAHomeOffsetCycleLocal := FALSE;
    END_IF;
END_IF;
IF (HomePhase <> WORD#0) AND ((State = WORD#4) OR (FaultWord <> WORD#0)) THEN
    HomedMask := HomedMask AND NOT HomeMaskPending;
    IF UAHomeOffsetCycleLocal THEN
        UAHomeOffsetCycleLocal := FALSE;
        UAHomeOffsetOverride := FALSE;
    END_IF;
    HomePhase := WORD#0;
    HomeReadRemainingMask := WORD#0;
    IF UAActionActiveLocal THEN
        UAActionState := WORD#4;
        UAActionReason := WORD#8;
        UAActionActiveLocal := FALSE;
    END_IF;
END_IF;

(* The accepted mailbox ACK is not terminal DONE. Publish an action result only
   after the exact final sequence and command are echoed with fresh feedback and
   every selected drive stopped. Multi-stage HOME reports only its final 6/10
   command; intermediate config and HmSpeed writes never replace that identity. *)
UAActionFeedbackFresh := TRUE;
UAActionAxesStopped := TRUE;
UAActionDoneCandidate := FALSE;
IF UAActionActiveLocal AND UAActionFinalSequenceAssigned THEN
    IF (UAOperation = WORD#7) OR (UAOperation = WORD#9) OR
       (UAOperation = WORD#10) OR (UAOperation = WORD#11) OR
       (UAOperation = WORD#13) OR (UAOperation = WORD#17) THEN
        UAActionFeedbackFresh := (PositionFeedbackAgeMs <> WORD#16#FFFF) AND
            (((UAOperation = WORD#17) AND
              (PositionFeedbackAgeMs < WORD#700)) OR
             ((UAOperation <> WORD#17) AND
              (PositionFeedbackAgeMs < WORD#700)));
    END_IF;
    FOR I := 0 TO 2 DO
        IF (UAActionExpectedMask AND SHL(WORD#1, I)) <> WORD#0 THEN
            IF (StatusWords[27 + I] = WORD#16#FFFF) OR
               (StatusWords[27 + I] >= WORD#700) THEN
                UAActionFeedbackFresh := FALSE;
            END_IF;
            IF AxisStatus[I] <> WORD#1 THEN UAActionAxesStopped := FALSE; END_IF;
        END_IF;
    END_FOR;
    UAActionDoneCandidate := (Sequence = UAActionExpectedSequence) AND
        (AcceptedSequence = UAActionExpectedSequence) AND
        (ActiveCommand = UAActionExpectedCommand) AND NOT CommandPending AND
        (State = WORD#3) AND (FaultWord = WORD#0) AND
        (RTUDiagnostics[0] <> UAActionStartRequestCount) AND
        UAActionFeedbackFresh AND UAActionAxesStopped;
    IF ((UAOperation = WORD#10) OR (UAOperation = WORD#11) OR
        (UAOperation = WORD#12) OR (UAOperation = WORD#17)) AND
       (HomePhase <> WORD#0) THEN
        UAActionDoneCandidate := FALSE;
    END_IF;
    IF (UAOperation = WORD#12) AND
       ((UAHomeConfigAxisRead <> USINT_TO_WORD(UAHomeConfigAxis)) OR
        (UAHomeConfigFirmwareSequence <> UAActionExpectedSequence)) THEN
        UAActionDoneCandidate := FALSE;
        IF (AcceptedSequence = UAActionExpectedSequence) AND
           (ActiveCommand = UAActionExpectedCommand) AND (State = WORD#3) AND
           (HomePhase = WORD#0) THEN
            UAActionState := WORD#3;
            UAActionReason := WORD#6;
            UAActionActiveLocal := FALSE;
        END_IF;
    END_IF;
    UAActionDoneTimer(IN := UAActionDoneCandidate, PT := T#150ms);
    IF UAActionDoneTimer.Q THEN
        UAActionState := WORD#2;
        UAActionReason := WORD#0;
        UAActionActiveLocal := FALSE;
    ELSIF (Sequence = UAActionExpectedSequence) AND
          (AcceptedSequence = UAActionExpectedSequence) AND
          (ActiveCommand = UAActionExpectedCommand) AND
          ((State = WORD#4) OR (FaultWord <> WORD#0)) THEN
        UAActionState := WORD#4;
        UAActionReason := WORD#8;
        UAActionActiveLocal := FALSE;
    ELSIF CommandAckTimedOut AND
          (Sequence = UAActionExpectedSequence) AND
          (AcceptedSequence <> UAActionExpectedSequence) THEN
        UAActionState := WORD#4;
        UAActionReason := WORD#7;
        UAActionActiveLocal := FALSE;
    END_IF;
ELSE
    UAActionDoneTimer(IN := FALSE, PT := T#150ms);
END_IF;
IF UAActionActiveLocal AND NOT UAActionFinalSequenceAssigned AND CommandRejected THEN
    (* A guarded-controller rejection is terminal only before a final command
       exists. It cannot turn a mailbox ACK into a successful action. *)
    UAActionState := WORD#3;
    UAActionReason := WORD#6;
    UAActionActiveLocal := FALSE;
    HomePhase := WORD#0;
    HomeReadRemainingMask := WORD#0;
    UAHomeConfigOnly := FALSE;
    IF UAHomeOffsetCycleLocal THEN
        HomedMask := HomedMask AND NOT HomeMaskPending;
        UAHomeOffsetCycleLocal := FALSE;
        UAHomeOffsetOverride := FALSE;
    END_IF;
END_IF;
IF UAActionActiveLocal AND NOT UAActionFinalSequenceAssigned AND
   (UAOperation >= WORD#10) AND (UAOperation <= WORD#12) AND
   CommandAckTimedOut AND (Sequence = HomeExpectedSequence) AND
   (AcceptedSequence <> HomeExpectedSequence) THEN
    UAActionState := WORD#4;
    UAActionReason := WORD#7;
    UAActionActiveLocal := FALSE;
    HomePhase := WORD#0;
    HomeReadRemainingMask := WORD#0;
    UAHomeConfigOnly := FALSE;
END_IF;

(* The save/replay point bank is retained, but captures are allowed only when
   every drive is online and stopped and the coordinator is terminal. *)
IF ManualEdgeSavePoint THEN
    IF (SelectedPoint >= USINT#1) AND (SelectedPoint <= USINT#8) AND
       StateIdle AND (FaultWord = WORD#0) AND (OnlineMask = WORD#16#0007) AND
       (AxisStatus[0] = WORD#1) AND (AxisStatus[1] = WORD#1) AND (AxisStatus[2] = WORD#1) THEN
        SaveIndex := USINT_TO_INT(SelectedPoint);
        TeachJ1_Counts[SaveIndex] := ActualCounts[0];
        TeachJ2_Counts[SaveIndex] := ActualCounts[1];
        TeachJ3_Counts[SaveIndex] := ActualCounts[2];
        TeachName[SaveIndex] := PointNameInput;
        TeachValid[SaveIndex] := TRUE;
    ELSE
        CommandRejected := TRUE;
        RejectReason := WORD#6;
    END_IF;
END_IF;

(* Manual DO/AO paths use the same ready/version/safe-state preflight as the
   Python tool. Output writes are disarmed on every startup. *)
 DOWriteAccepted := FALSE;
 AOWriteAccepted := FALSE;
IF ManualEdgeDO THEN
    IF UAIOArmedLocal AND ((IOPMapVersion = WORD#7) OR (IOPMapVersion = WORD#8)) AND
       ((IOPGatewayStatus AND WORD#1) = WORD#0) AND
       IOStatusFresh AND
       ((IOPGatewayStatus AND WORD#16#0080) <> WORD#0) AND
       (DO_Channel >= USINT#1) AND (DO_Channel <= USINT#4) AND
       ((SHL(WORD#1, USINT_TO_INT(DO_Channel - USINT#1)) AND WORD#16#FFF0) = WORD#0) THEN
        I := USINT_TO_INT(DO_Channel) - 1;
        ByteIndex := I / 8;
        BitIndex := I MOD 8;
        IF DO_Value THEN
            DO_Image[ByteIndex] := DO_Image[ByteIndex] OR SHL(BYTE#1, BitIndex);
        ELSE
            DO_Image[ByteIndex] := DO_Image[ByteIndex] AND NOT SHL(BYTE#1, BitIndex);
        END_IF;
        DOWriteAccepted := TRUE;
        IORejectReason := WORD#0;
    ELSE
        DOWriteAccepted := FALSE;
        IORejectReason := WORD#10;
    END_IF;
END_IF;
IF ManualEdgeAO THEN
    IF UAIOArmedLocal AND ((IOPMapVersion = WORD#7) OR (IOPMapVersion = WORD#8)) AND
       ((IOPGatewayStatus AND WORD#1) = WORD#0) AND
       ((IOPReadyMask AND WORD#4) <> WORD#0) AND
       (AO_Channel >= USINT#1) AND (AO_Channel <= USINT#4) AND
       (((AO_Channel <= USINT#2) AND (AO_Value <= WORD#10000)) OR
        ((AO_Channel >= USINT#3) AND (AO_Value >= WORD#4000) AND (AO_Value <= WORD#20000))) THEN
        AO_Command[USINT_TO_INT(AO_Channel) - 1] := AO_Value;
        AOWriteAccepted := TRUE;
        IORejectReason := WORD#0;
    ELSE
        AOWriteAccepted := FALSE;
        IORejectReason := WORD#10;
    END_IF;
END_IF;
IF ManualEdgeDOGroup THEN
    IF UAIOArmedLocal AND ((IOPMapVersion = WORD#7) OR (IOPMapVersion = WORD#8)) AND
       ((IOPGatewayStatus AND WORD#1) = WORD#0) AND
       IOStatusFresh AND
       ((IOPGatewayStatus AND WORD#16#0080) <> WORD#0) AND
       (UADOGroupMask <> WORD#0) AND
       ((UADOGroupMask AND WORD#16#FFF0) = WORD#0) AND
       (UAIOValue <= WORD#1) THEN
        FOR GroupChannel := 0 TO 3 DO
            IF (UADOGroupMask AND SHL(WORD#1, GroupChannel)) <> WORD#0 THEN
                GroupByteIndex := GroupChannel / 8;
                GroupBitIndex := GroupChannel MOD 8;
                IF UAIOValue = WORD#1 THEN
                    DO_Image[GroupByteIndex] := DO_Image[GroupByteIndex] OR SHL(BYTE#1, GroupBitIndex);
                ELSE
                    DO_Image[GroupByteIndex] := DO_Image[GroupByteIndex] AND NOT SHL(BYTE#1, GroupBitIndex);
                END_IF;
            END_IF;
        END_FOR;
        DOWriteAccepted := TRUE;
        IORejectReason := WORD#0;
    ELSE
        DOWriteAccepted := FALSE;
        IORejectReason := WORD#10;
    END_IF;
END_IF;
IF NOT IOStatusFresh OR ((IOPMapVersion <> WORD#7) AND (IOPMapVersion <> WORD#8)) OR
   ((IOPGatewayStatus AND WORD#1) <> WORD#0) OR
   ((IOPGatewayStatus AND WORD#16#0080) = WORD#0) THEN
    (* IR81 bit 7 is relay transport readiness only. Clear the command
       image on stale/not-ready/SAFE status and wait for a fresh edge. *)
    DO_Image[0] := BYTE#0;
    DOFlushPendingLocal := TRUE;
    DO_WriteTrigger := FALSE;
    DOWriteAccepted := FALSE;
    AOWriteAccepted := FALSE;
END_IF;
IF NOT UAIOArmedLocal THEN
    IF DO_Image[0] <> BYTE#0 THEN
        DO_Image[0] := BYTE#0;
        DOFlushPendingLocal := TRUE;
    END_IF;
    DOWriteAccepted := FALSE;
    AOWriteAccepted := FALSE;
END_IF;
IF IOStatusFresh AND ((IOPMapVersion = WORD#7) OR (IOPMapVersion = WORD#8)) AND
   ((IOPGatewayStatus AND WORD#1) = WORD#0) AND
   ((IOPGatewayStatus AND WORD#16#0080) <> WORD#0) THEN
    IF DOFlushPendingLocal THEN
        (* Send a zero image once after startup or a blocked status period. *)
        DO_WriteTrigger := TRUE;
        DOFlushPendingLocal := FALSE;
    ELSIF DOWriteAccepted THEN
        DO_WriteTrigger := TRUE;
    END_IF;
END_IF;

(* Home requests always run the MKS configuration check and set per-axis
   HmSpeed before issuing command 6 or 10. *)
(* Axis HOME buttons select exactly one axis. Python per-axis HOME and
   HOME+OFFSET commands pass masks 1/2/4; mask 7 is reserved for ALL. *)
IF ManualEdgeHomeJ1 THEN HomeAxisMask := WORD#1;
ELSIF ManualEdgeHomeJ2 THEN HomeAxisMask := WORD#2;
ELSIF ManualEdgeHomeJ3 THEN HomeAxisMask := WORD#4;
END_IF;
(* HOME+OFFSET uses the caller-selected HomeAxisMask. The Python HMI sends
   1/2/4 for a single axis and 7 for ALL; don't overwrite it here. The default
   value remains 7 for the native all-axis visualization button. *)
HomeRequestEdge := ManualEdgeHome OR ManualEdgeHomeJ1 OR ManualEdgeHomeJ2 OR
                   ManualEdgeHomeJ3 OR ManualEdgeHomeOffset OR
                   (UACommandAuthorized AND UAActionActiveLocal AND
                    ((UAOperation = WORD#10) OR (UAOperation = WORD#11) OR
                     (UAOperation = WORD#12) OR (UAOperation = WORD#17)));

IF ManualEdgeSaveSettings THEN
    IF VisuSettingsValid AND StateIdle AND (FaultWord = WORD#0) AND
       NOT CommandPending AND (HomePhase = WORD#0) THEN
        StepCounts := VisuStepCounts;
        Speed_RPM := VisuSpeed_RPM;
        Acceleration := VisuAcceleration;
        Timeout_ms := VisuTimeout_ms;
        TargetX_cm := VisuTargetX_cm;
        TargetY_cm := VisuTargetY_cm;
        TargetZ_mm := VisuTargetZ_mm;
        ElbowMode := VisuElbowMode;
        SelectedPoint := VisuSelectedPoint;
        PointNameInput := VisuPointNameInput;
        Link1_cm := VisuLink1_cm;
        Link2_cm := VisuLink2_cm;
        MotorCountsPerRev := VisuMotorCountsPerRev;
        GearJ1 := VisuGearJ1;
        GearJ2 := VisuGearJ2;
        ZeroJ1_Count := VisuZeroJ1_Count;
        ZeroJ2_Count := VisuZeroJ2_Count;
        J1_CountSign := VisuJ1_CountSign;
        J2_CountSign := VisuJ2_CountSign;
        J1_Min_deg := VisuJ1_Min_deg;
        J1_Max_deg := VisuJ1_Max_deg;
        J2_Min_deg := VisuJ2_Min_deg;
        J2_Max_deg := VisuJ2_Max_deg;
        J1_CompReference_Count := VisuJ1_CompReference_Count;
        J2_Compensation_Count := VisuJ2_Compensation_Count;
        Z_Pitch_mm := VisuZ_Pitch_mm;
        Z_Gear := VisuZ_Gear;
        Z_Zero_Count := VisuZ_Zero_Count;
        Z_CountSign := VisuZ_CountSign;
        Z_Min_Count := VisuZ_Min_Count;
        Z_Max_Count := VisuZ_Max_Count;
        FOR I := 0 TO 2 DO
            HomeSpeed_RPM[I] := VisuHomeSpeed_RPM[I];
            HomeOffset_Counts[I] := VisuHomeOffset_Counts[I];
        END_FOR;
        (* Invalidate the previous identity on a retained-calibration commit;
           the next cyclic calculation republishes only the new active values. *)
        CalibrationFingerprint := UDINT#0;
        CalibrationFingerprintValid := FALSE;
        SettingsStatusText := 'SAVED - READY';
    ELSIF NOT VisuSettingsValid THEN
        SettingsStatusText := 'CHECK INPUTS';
        CommandRejected := TRUE;
        RejectReason := WORD#7;
    ELSE
        SettingsStatusText := 'STOP TO SAVE';
        CommandRejected := TRUE;
        RejectReason := WORD#6;
    END_IF;
END_IF;

(* Extension settings have their own immutable 58-WORD candidate path. Validate
   the exact scope and the controller apply gates before assigning any retained
   field. Never read or copy the broader, potentially dirty VisuSettings bank. *)
IF ExtensionSettingsApplyRequest THEN
    ExtensionSettingsResultTransactionId := ExtensionSettingsTransactionId;
    ExtensionSettingsResultRequestId := ExtensionSettingsRequestId;
    ExtensionSettingsResult := WORD#2;
    ExtensionSettingsRejectReason := WORD#11;
    ExtensionSettingsCRC32Local := UDINT#16#FFFFFFFF;
    FOR ExtensionSettingsIndexLocal := UINT#0 TO UINT#57 DO
        ExtensionSettingsCRC32Local := F_CRC32_FEED_WORD(
            ExtensionSettingsCRC32Local,
            ExtensionSettingsCandidate[ExtensionSettingsIndexLocal]);
    END_FOR;
    ExtensionSettingsCRC32Local := NOT ExtensionSettingsCRC32Local;
    ExtensionSettingsCandidateValidLocal :=
        (ExtensionSettingsTransactionId <> UDINT#0) AND
        (ExtensionSettingsRequestId <> UDINT#0) AND
        (ExtensionSettingsCRC32Local = ExtensionSettingsCandidateCRC32) AND
        (DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[28]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[29])) <> DINT#0) AND
        (ExtensionSettingsCandidate[0] = WORD#1) AND
        (ExtensionSettingsCandidate[1] = WORD#0) AND
        (ExtensionSettingsCandidate[27] = WORD#0) AND
        (ExtensionSettingsCandidate[39] = WORD#0) AND
        (ExtensionSettingsCandidate[50] = CalibrationVector[50]) AND
        (ExtensionSettingsCandidate[51] = CalibrationVector[51]) AND
        (ExtensionSettingsCandidate[51] = WORD#1) AND
        (ExtensionSettingsCandidate[52] = WORD#0) AND
        (ExtensionSettingsCandidate[53] = WORD#0) AND
        (ExtensionSettingsCandidate[54] = WORD#0) AND
        (ExtensionSettingsCandidate[55] = WORD#0) AND
        (((ExtensionSettingsCandidate[16] = WORD#16#FFFF) OR
          (ExtensionSettingsCandidate[16] = WORD#1))) AND
        (((ExtensionSettingsCandidate[17] = WORD#16#FFFF) OR
          (ExtensionSettingsCandidate[17] = WORD#1))) AND
        (((ExtensionSettingsCandidate[26] = WORD#0) OR
          (ExtensionSettingsCandidate[26] = WORD#1))) AND
        (((ExtensionSettingsCandidate[38] = WORD#16#FFFF) OR
          (ExtensionSettingsCandidate[38] = WORD#1))) AND
        (((ExtensionSettingsCandidate[50] = WORD#0) OR
          (ExtensionSettingsCandidate[50] = WORD#1))) AND
        (ExtensionSettingsCandidate[56] >= WORD#1) AND
        (ExtensionSettingsCandidate[56] <= WORD#3000) AND
        (ExtensionSettingsCandidate[57] >= WORD#1) AND
        (ExtensionSettingsCandidate[57] <= WORD#255);
    IF ExtensionSettingsCRC32Local <> ExtensionSettingsCandidateCRC32 THEN
        ExtensionSettingsRejectReason := WORD#3;
ELSIF UAOwnerActive OR NOT ExtensionSettingsApplyPermit OR ManualPermitted OR
          NOT StateIdle OR (FaultWord <> WORD#0) OR
          CommandPending OR (HomePhase <> WORD#0) OR
          StopAll OR StopRequestPending OR GuiApplySettings OR
          SaveSettings OR ManualEdgeSaveSettings THEN
        ExtensionSettingsRejectReason := WORD#11;
    ELSIF NOT ExtensionSettingsCandidateValidLocal THEN
        ExtensionSettingsRejectReason := WORD#9;
    ELSE
        (* Decode signed DINTs high-WORD first. SynchronizedArrival (50),
           planner contract (51), and reserved fields are identity data and
           deliberately remain untouched. *)
        Link1_cm := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[2]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[3])) / LREAL#10000.0;
        Link2_cm := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[4]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[5])) / LREAL#10000.0;
        MotorCountsPerRev := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[6]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[7])) / LREAL#1000.0;
        GearJ1 := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[8]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[9])) / LREAL#1000000.0;
        GearJ2 := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[10]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[11])) / LREAL#1000000.0;
        ZeroJ1_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[12]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[13]));
        ZeroJ2_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[14]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[15]));
        J1_CountSign := WORD_TO_SINT(ExtensionSettingsCandidate[16]);
        J2_CountSign := WORD_TO_SINT(ExtensionSettingsCandidate[17]);
        J1_Min_deg := DINT_TO_LREAL(DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[18]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[19]))) / LREAL#1000.0;
        J1_Max_deg := DINT_TO_LREAL(DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[20]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[21]))) / LREAL#1000.0;
        J2_Min_deg := DINT_TO_LREAL(DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[22]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[23]))) / LREAL#1000.0;
        J2_Max_deg := DINT_TO_LREAL(DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[24]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[25]))) / LREAL#1000.0;
        J2_CompEnabled := ExtensionSettingsCandidate[26] = WORD#1;
        J1_CompReference_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[28]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[29]));
        J2_Compensation_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[30]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[31]));
        Z_Pitch_mm := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[32]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[33])) / LREAL#1000.0;
        Z_Gear := UDINT_TO_LREAL(
            SHL(WORD_TO_UDINT(ExtensionSettingsCandidate[34]), 16) OR
            WORD_TO_UDINT(ExtensionSettingsCandidate[35])) / LREAL#1000000.0;
        Z_Zero_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[36]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[37]));
        Z_CountSign := WORD_TO_SINT(ExtensionSettingsCandidate[38]);
        Z_Min_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[40]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[41]));
        Z_Max_Count := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[42]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[43]));
        HomeOffset_Counts[0] := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[44]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[45]));
        HomeOffset_Counts[1] := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[46]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[47]));
        HomeOffset_Counts[2] := DWORD_TO_DINT(
            SHL(WORD_TO_DWORD(ExtensionSettingsCandidate[48]), 16) OR
            WORD_TO_DWORD(ExtensionSettingsCandidate[49]));
        Speed_RPM := WORD_TO_UINT(ExtensionSettingsCandidate[56]);
        Acceleration := WORD_TO_UINT(ExtensionSettingsCandidate[57]);
        CalibrationFingerprint := UDINT#0;
        CalibrationFingerprintValid := FALSE;
        ExtensionSettingsResult := WORD#1;
        ExtensionSettingsRejectReason := WORD#0;
    END_IF;
END_IF;
IF HomeRequestEdge THEN
    IF (ControlEnable OR UAControlEnabled) AND SequenceInitialized AND NOT CommandPending AND
       StateIdle AND (FaultWord = WORD#0) AND
       (HomeAxisMask <> WORD#0) AND ((HomeAxisMask AND WORD#16#FFF8) = WORD#0) AND
       ((OnlineMask AND HomeAxisMask) = HomeAxisMask) AND (HomePhase = WORD#0) AND
       (((ReleasedMask AND HomeAxisMask) = WORD#0) OR
        (UACommandAuthorized AND UAActionActiveLocal AND (UAOperation = WORD#17))) THEN
        HomeMaskPending := HomeAxisMask;
        IF UAHomeOffsetCycleLocal THEN
            HomedMask := HomedMask AND NOT HomeAxisMask;
        END_IF;
        HomeReadRemainingMask := HomeAxisMask;
        HomeReadAxisMask := WORD#0;
        HomeUseOffset := ManualEdgeHomeOffset OR
                         (UACommandAuthorized AND
                          ((UAOperation = WORD#11) OR (UAOperation = WORD#17)));
        IF NOT (UACommandAuthorized AND ((UAOperation = WORD#10) OR
                                         (UAOperation = WORD#11) OR
                                         (UAOperation = WORD#12))) THEN
            HomeTimeoutRequest_ms := Timeout_ms;
            FOR I := 0 TO 2 DO HomeSpeedRequest_RPM[I] := HomeSpeed_RPM[I]; END_FOR;
        END_IF;
        IF UACommandAuthorized AND UAActionActiveLocal AND
           (UAOperation = WORD#17) THEN
            (* Always establish fresh all-axis HOLD before config read or Home. *)
            HomePhase := WORD#5;
        ELSE
            HomePhase := WORD#10;
        END_IF;
        CommandRejected := FALSE;
        RejectReason := WORD#0;
    ELSE
        CommandRejected := TRUE;
        RejectReason := WORD#6;
    END_IF;
END_IF;

IF UAHomeOffsetCycleLocal AND UAActionActiveLocal AND
   (HomePhase <> WORD#0) THEN
    (* Ages are checked again inside the PLC during every stage. Pre-HOLD uses
       all axes; config/Home/post-HOLD use the selected axes. *)
    UAHomeOffsetLimitsValidLocal :=
        (PositionFeedbackAgeMs <> WORD#16#FFFF) AND
        (PositionFeedbackAgeMs < WORD#700);
    IF (HomePhase = WORD#5) OR (HomePhase = WORD#6) THEN
        UAHomeOffsetLimitsValidLocal := UAHomeOffsetLimitsValidLocal AND
                                        ((OnlineMask AND WORD#7) = WORD#7);
    ELSE
        UAHomeOffsetLimitsValidLocal := UAHomeOffsetLimitsValidLocal AND
                                        ((OnlineMask AND HomeMaskPending) = HomeMaskPending);
    END_IF;
    FOR I := 0 TO 2 DO
        IF (((HomePhase = WORD#5) OR (HomePhase = WORD#6)) AND
            ((WORD#7 AND SHL(WORD#1, I)) <> WORD#0)) OR
           (((HomePhase <> WORD#5) AND (HomePhase <> WORD#6)) AND
            ((HomeMaskPending AND SHL(WORD#1, I)) <> WORD#0)) THEN
            IF (StatusWords[27 + I] = WORD#16#FFFF) OR
               (StatusWords[27 + I] >= WORD#700) THEN
                UAHomeOffsetLimitsValidLocal := FALSE;
            END_IF;
        END_IF;
    END_FOR;
    IF NOT UAControlPermitted OR NOT UAControlEnabled OR
       NOT UAHomeOffsetLimitsValidLocal THEN
        StopRequestPending := TRUE;
        HomePhase := WORD#0;
        HomeReadRemainingMask := WORD#0;
        HomedMask := HomedMask AND NOT HomeMaskPending;
        UAHomeConfigOnly := FALSE;
        UAHomeOffsetOverride := FALSE;
        UAHomeOffsetCycleLocal := FALSE;
        UAActionFinalSequenceAssigned := FALSE;
        UAAckAxisMask := WORD#0;
        UAAckFirmwareCommand := WORD#0;
        UAAckFinalSequence := WORD#0;
        UAActionState := WORD#4;
        IF NOT UAControlPermitted OR NOT UAControlEnabled THEN UAActionReason := WORD#5;
        ELSE UAActionReason := WORD#3; END_IF;
        UAActionActiveLocal := FALSE;
    END_IF;
END_IF;

SelectedCommand := WORD#0;
SelectedMask := WORD#0;
MoveRequest := FALSE;
PreviewRequest := ManualEdgePreview;
IF ManualEdgeMoveXY OR ManualEdgeMoveXYZ THEN MoveRequest := TRUE; END_IF;
IF UAIsCountMove THEN MoveRequest := TRUE; END_IF;
IF EdgeStop.Q THEN
    StopRequestPending := TRUE;
    IF UAHomeOffsetCycleLocal THEN
        HomedMask := HomedMask AND NOT HomeMaskPending;
        UAHomeOffsetOverride := FALSE;
        UAHomeOffsetCycleLocal := FALSE;
    END_IF;
    HomePhase := WORD#0;
END_IF;
IF StopRequestPending THEN
    SelectedCommand := WORD#4; SelectedMask := WORD#16#0007;
ELSIF UACommandAuthorized AND (UAOperation = WORD#5) THEN
    SelectedCommand := WORD#2; SelectedMask := UAAxisMask;
ELSIF UACommandAuthorized AND (UAOperation = WORD#6) THEN
    SelectedCommand := WORD#3; SelectedMask := UAAxisMask;
ELSIF UACommandAuthorized AND (UAOperation = WORD#8) THEN
    SelectedCommand := WORD#7; SelectedMask := WORD#16#0007;
ELSIF (HomePhase = WORD#5) OR (HomePhase = WORD#40) THEN
    SelectedCommand := WORD#2;
    IF HomePhase = WORD#5 THEN SelectedMask := WORD#7;
    ELSE SelectedMask := HomeMaskPending; END_IF;
ELSIF ManualEdgeReset THEN
    SelectedCommand := WORD#7; SelectedMask := WORD#16#0007;
    IF UAHomeOffsetCycleLocal THEN
        HomedMask := HomedMask AND NOT HomeMaskPending;
        UAHomeOffsetOverride := FALSE;
        UAHomeOffsetCycleLocal := FALSE;
    END_IF;
    HomePhase := WORD#0;
ELSIF ManualEdgeEnable THEN
    SelectedCommand := WORD#2; SelectedMask := ControlAxisMask;
ELSIF ManualEdgeDisable THEN
    SelectedCommand := WORD#3; SelectedMask := ControlAxisMask;
ELSIF HomePhase = WORD#10 THEN
    SelectedCommand := WORD#8;
    IF (HomeReadRemainingMask AND WORD#1) <> WORD#0 THEN SelectedMask := WORD#1;
    ELSIF (HomeReadRemainingMask AND WORD#2) <> WORD#0 THEN SelectedMask := WORD#2;
    ELSE SelectedMask := WORD#4; END_IF;
    HomeReadAxisMask := SelectedMask;
ELSIF HomePhase = WORD#20 THEN
    SelectedCommand := WORD#11; SelectedMask := HomeMaskPending;
ELSIF HomePhase = WORD#30 THEN
    IF HomeUseOffset AND UAActionActiveLocal AND UAHomeOffsetOverride AND
       ((UAOperation = WORD#11) OR (UAOperation = WORD#17)) THEN
        UAHomeOffsetLimitsValidLocal := TRUE;
        IF NOT ConfigurationValid OR NOT ParametersValid THEN
            UAHomeOffsetLimitsValidLocal := FALSE;
            CommandRejected := TRUE; RejectReason := WORD#10;
        ELSIF ((HomeMaskPending AND WORD#3) <> WORD#0) AND
              ((CountPerDegreeJ1 <= LREAL#0.0) OR (CountPerDegreeJ2 <= LREAL#0.0)) THEN
            UAHomeOffsetLimitsValidLocal := FALSE;
            CommandRejected := TRUE; RejectReason := WORD#10;
        ELSIF (((HomeMaskPending AND WORD#3) = WORD#1) OR
               ((HomeMaskPending AND WORD#3) = WORD#2)) AND
              ((PositionFeedbackAgeMs = WORD#16#FFFF) OR
               (((UAOperation = WORD#17) AND
                 (PositionFeedbackAgeMs >= WORD#700)) OR
                ((UAOperation <> WORD#17) AND
                 (PositionFeedbackAgeMs >= WORD#700)))) THEN
            UAHomeOffsetLimitsValidLocal := FALSE;
            CommandRejected := TRUE; RejectReason := WORD#3;
        ELSE
            FOR I := 0 TO 2 DO
                IF (HomeMaskPending AND SHL(WORD#1, I)) <> WORD#0 THEN
                    TargetCounts[I] := UATargetCounts[I];
                ELSE
                    TargetCounts[I] := ActualCounts[I];
                END_IF;
            END_FOR;
            IF (HomeMaskPending AND WORD#3) <> WORD#0 THEN
                Joint1Candidate :=
                    (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) /
                    CountPerDegreeJ1 * SINT_TO_LREAL(J1_CountSign);
                Joint2CompensationDeltaLREAL := LREAL#0.0;
                IF J2_CompEnabled THEN
                    Joint2CompensationDeltaLREAL :=
                        (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) * CompRatio;
                END_IF;
                Joint2Candidate :=
                    ((DINT_TO_LREAL(TargetCounts[1]) - DINT_TO_LREAL(ZeroJ2_Count)) -
                     Joint2CompensationDeltaLREAL) /
                    CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign);
                IF (Joint1Candidate < J1_Min_deg) OR (Joint1Candidate > J1_Max_deg) OR
                   (Joint2Candidate < J2_Min_deg) OR (Joint2Candidate > J2_Max_deg) THEN
                    UAHomeOffsetLimitsValidLocal := FALSE;
                    CommandRejected := TRUE; RejectReason := WORD#10;
                END_IF;
            END_IF;
            IF ((HomeMaskPending AND WORD#4) <> WORD#0) AND
               ((TargetCounts[2] < Z_Min_Count) OR (TargetCounts[2] > Z_Max_Count)) THEN
                UAHomeOffsetLimitsValidLocal := FALSE;
                CommandRejected := TRUE; RejectReason := WORD#10;
            END_IF;
        END_IF;
        IF UAHomeOffsetLimitsValidLocal THEN
            MoveSpeedRequestRPM := HomeOffsetCommonSpeedRequest_RPM;
            MoveAccelerationRequest := HomeOffsetAccelerationRequest;
            SelectedCommand := WORD#10;
            SelectedMask := HomeMaskPending;
        ELSE
            HomePhase := WORD#0;
            HomeReadRemainingMask := WORD#0;
            IF UAHomeOffsetCycleLocal THEN
                HomedMask := HomedMask AND NOT HomeMaskPending;
                UAHomeOffsetCycleLocal := FALSE;
                UAHomeOffsetOverride := FALSE;
            END_IF;
            IF UAActionActiveLocal THEN
                UAActionState := WORD#3;
                UAActionReason := RejectReason;
                UAActionActiveLocal := FALSE;
            END_IF;
        END_IF;
    ELSIF HomeUseOffset THEN
        SelectedCommand := WORD#10;
        SelectedMask := HomeMaskPending;
    ELSE
        SelectedCommand := WORD#6;
        SelectedMask := HomeMaskPending;
    END_IF;
ELSIF ReleaseCommandPending AND NOT UAOwnerActive THEN
    SelectedCommand := WORD#3; SelectedMask := ReleaseMaskArmed;
ELSIF ManualEdgeHold THEN
    SelectedCommand := WORD#2; SelectedMask := WORD#16#0007;
    ReleasedMask := ReleasedMask AND NOT SelectedMask;
ELSIF ManualEdgeMoveSaved THEN
    IF (SelectedPoint >= USINT#1) AND (SelectedPoint <= USINT#8) THEN
        SaveIndex := USINT_TO_INT(SelectedPoint);
        IF TeachValid[SaveIndex] AND (HomedMask = WORD#16#0007) AND
           (OnlineMask = WORD#16#0007) AND StateIdle AND (FaultWord = WORD#0) AND
           (ReleasedMask = WORD#0) THEN
            TargetCounts[0] := TeachJ1_Counts[SaveIndex];
            TargetCounts[1] := TeachJ2_Counts[SaveIndex];
            TargetCounts[2] := TeachJ3_Counts[SaveIndex];
            SelectedMask := WORD#16#0007;
            Joint1Candidate := (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) /
                CountPerDegreeJ1 * SINT_TO_LREAL(J1_CountSign);
            Joint2Candidate := ((DINT_TO_LREAL(TargetCounts[1]) - DINT_TO_LREAL(ZeroJ2_Count)) -
                (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) * CompRatio) /
                CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign);
            IF (Joint1Candidate < J1_Min_deg) OR (Joint1Candidate > J1_Max_deg) OR
               (Joint2Candidate < J2_Min_deg) OR (Joint2Candidate > J2_Max_deg) OR
               (TargetCounts[2] < Z_Min_Count) OR (TargetCounts[2] > Z_Max_Count) THEN
                CommandRejected := TRUE; RejectReason := WORD#5;
            ELSIF (TargetCounts[0] <> ActualCounts[0]) OR (TargetCounts[1] <> ActualCounts[1]) OR
                  (TargetCounts[2] <> ActualCounts[2]) THEN
                SelectedCommand := WORD#1;
                MoveRequest := TRUE;
            END_IF;
        ELSE
            CommandRejected := TRUE; RejectReason := WORD#7;
        END_IF;
    ELSE
        CommandRejected := TRUE; RejectReason := WORD#7;
    END_IF;
ELSIF UAIsCountMove THEN
    SelectedCommand := WORD#1;
    SelectedMask := UAAxisMask;
    MoveRequest := TRUE;
    MoveAccelerationRequest := UAAcceleration;
    CommandTimeout_ms := UATimeout_ms;
    MoveSpeedRequestRPM := UINT#0;
    IF (SelectedMask = WORD#0) OR ((SelectedMask AND WORD#16#FFF8) <> WORD#0) THEN
        SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
    ELSE
        FOR I := 0 TO 2 DO
            IF (SelectedMask AND SHL(WORD#1, I)) <> WORD#0 THEN
                TargetCounts[I] := UATargetCounts[I];
                IF (UAAxisSpeed_RPM[I] < UINT#1) OR (UAAxisSpeed_RPM[I] > UINT#3000) THEN
                    SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
                END_IF;
                IF UAAxisSpeed_RPM[I] > MoveSpeedRequestRPM THEN
                    MoveSpeedRequestRPM := UAAxisSpeed_RPM[I];
                END_IF;
            ELSE
                TargetCounts[I] := ActualCounts[I];
            END_IF;
        END_FOR;
        IF (HomedMask AND SelectedMask) <> SelectedMask THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#6;
        END_IF;
        IF ((UAEnableKnownMask AND SelectedMask) <> SelectedMask) OR
           ((UAEnabledMask AND SelectedMask) <> SelectedMask) THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#6;
        END_IF;
        IF NOT ConfigurationValid OR NOT ParametersValid THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#7;
        END_IF;
        IF ((SelectedMask AND WORD#3) <> WORD#0) AND (CountPerDegreeJ1 > LREAL#0.0) AND
           (CountPerDegreeJ2 > LREAL#0.0) THEN
            Joint1Candidate := (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) /
                CountPerDegreeJ1 * SINT_TO_LREAL(J1_CountSign);
            Joint2CompensationDeltaLREAL := LREAL#0.0;
            IF J2_CompEnabled THEN
                Joint2CompensationDeltaLREAL :=
                    (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) * CompRatio;
            END_IF;
            Joint2Candidate := ((DINT_TO_LREAL(TargetCounts[1]) - DINT_TO_LREAL(ZeroJ2_Count)) -
                Joint2CompensationDeltaLREAL) /
                CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign);
            IF (Joint1Candidate < J1_Min_deg) OR (Joint1Candidate > J1_Max_deg) OR
               (Joint2Candidate < J2_Min_deg) OR (Joint2Candidate > J2_Max_deg) THEN
                SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
            END_IF;
        END_IF;
        IF ((SelectedMask AND WORD#4) <> WORD#0) AND
           ((UATargetCounts[2] < Z_Min_Count) OR (UATargetCounts[2] > Z_Max_Count)) THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
        END_IF;
    END_IF;
ELSIF UAIsJog OR ManualEdgeJ1Minus OR ManualEdgeJ1Plus OR ManualEdgeJ2Minus OR ManualEdgeJ2Plus OR ManualEdgeJ3Minus OR ManualEdgeJ3Plus THEN
    SelectedJogAxis := -1; DirectionSign := 0;
    IF UAIsJog AND (UAAxisMask = WORD#1) THEN SelectedJogAxis := 0;
    ELSIF UAIsJog AND (UAAxisMask = WORD#2) THEN SelectedJogAxis := 1;
    ELSIF UAIsJog AND (UAAxisMask = WORD#4) THEN SelectedJogAxis := 2;
    ELSIF ManualEdgeJ1Minus THEN SelectedJogAxis := 0; DirectionSign := -1;
    ELSIF ManualEdgeJ1Plus THEN SelectedJogAxis := 0; DirectionSign := 1;
    ELSIF ManualEdgeJ2Minus THEN SelectedJogAxis := 1; DirectionSign := -1;
    ELSIF ManualEdgeJ2Plus THEN SelectedJogAxis := 1; DirectionSign := 1;
    ELSIF ManualEdgeJ3Minus THEN SelectedJogAxis := 2; DirectionSign := -1;
    ELSIF ManualEdgeJ3Plus THEN SelectedJogAxis := 2; DirectionSign := 1;
    END_IF;
    IF UAIsJog AND (SelectedJogAxis >= 0) THEN
        IF UATargetCounts[0] < DINT#0 THEN DirectionSign := -1;
        ELSIF UATargetCounts[0] > DINT#0 THEN DirectionSign := 1;
        ELSE DirectionSign := 0; END_IF;
        MoveAccelerationRequest := UAAcceleration;
        CommandTimeout_ms := UATimeout_ms;
        IF UATimeout_ms = UDINT#0 THEN CommandTimeout_ms := Timeout_ms; END_IF;
        MoveSpeedRequestRPM := UAAxisSpeed_RPM[SelectedJogAxis];
    END_IF;
    IF (SelectedJogAxis >= 0) AND ParametersValid THEN
        SelectedCommand := WORD#1;
        SelectedMask := SHL(WORD#1, SelectedJogAxis);
        FOR I := 0 TO 2 DO TargetCounts[I] := ActualCounts[I]; END_FOR;
        IF UAIsJog THEN SignedDelta := DINT_TO_LINT(UATargetCounts[0]);
        ELSE SignedDelta := DINT_TO_LINT(StepCounts) * DINT_TO_LINT(DirectionSign); END_IF;
        CandidateCount := DINT_TO_LINT(ActualCounts[SelectedJogAxis]) + SignedDelta;
        IF (CandidateCount > LINT#2147483647) OR (CandidateCount < LINT#-2147483648) THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#7;
        ELSE
            TargetCounts[SelectedJogAxis] := LINT_TO_DINT(CandidateCount);
            IF (SelectedJogAxis = 0) AND ((HomedMask AND WORD#3) = WORD#3) AND J2_CompEnabled THEN
                CompCount := LREAL_TO_LINT(DINT_TO_LREAL(LINT_TO_DINT(SignedDelta)) * CompRatio);
                CandidateCount := DINT_TO_LINT(ActualCounts[1]) + CompCount;
                IF (CandidateCount > LINT#2147483647) OR (CandidateCount < LINT#-2147483648) THEN
                    SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#7;
                ELSE
                    TargetCounts[1] := LINT_TO_DINT(CandidateCount);
                    SelectedMask := WORD#3;
                END_IF;
            END_IF;
            IF UAIsJog AND (SelectedCommand = WORD#1) AND
               (((OnlineMask AND SelectedMask) <> SelectedMask) OR
                ((UAEnableKnownMask AND SelectedMask) <> SelectedMask)) THEN
                SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#6;
            ELSIF UAIsJog AND (SelectedCommand = WORD#1) AND
                  ((UAEnabledMask AND SelectedMask) <> SelectedMask) THEN
                SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
            END_IF;
            IF SelectedCommand = WORD#1 THEN
                IF (HomedMask AND SHL(WORD#1, SelectedJogAxis)) = WORD#0 THEN
                    IF ABS(SignedDelta) > DINT_TO_LINT(UnreferencedJogLimit) THEN
                        SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
                    END_IF;
                ELSIF SelectedJogAxis = 0 THEN
                    Joint1Candidate := (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) / CountPerDegreeJ1 * SINT_TO_LREAL(J1_CountSign);
                    Joint2CompensationDeltaLREAL := LREAL#0.0;
                    IF J2_CompEnabled THEN
                        Joint2CompensationDeltaLREAL :=
                            (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) * CompRatio;
                    END_IF;
                    Joint2Candidate := ((DINT_TO_LREAL(TargetCounts[1]) - DINT_TO_LREAL(ZeroJ2_Count)) -
                        Joint2CompensationDeltaLREAL) /
                        CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign);
                    IF (Joint1Candidate < J1_Min_deg) OR (Joint1Candidate > J1_Max_deg) OR
                       ((SelectedMask AND WORD#2) <> WORD#0 AND
                        ((Joint2Candidate < J2_Min_deg) OR (Joint2Candidate > J2_Max_deg))) THEN
                        SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
                    END_IF;
                ELSIF SelectedJogAxis = 1 THEN
                    Joint2CompensationDeltaLREAL := LREAL#0.0;
                    IF J2_CompEnabled THEN
                        Joint2CompensationDeltaLREAL :=
                            (DINT_TO_LREAL(TargetCounts[0]) - DINT_TO_LREAL(ZeroJ1_Count)) * CompRatio;
                    END_IF;
                    Joint2Candidate := ((DINT_TO_LREAL(TargetCounts[1]) - DINT_TO_LREAL(ZeroJ2_Count)) -
                        Joint2CompensationDeltaLREAL) /
                        CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign);
                    IF (Joint2Candidate < J2_Min_deg) OR (Joint2Candidate > J2_Max_deg) THEN
                        SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#5;
                    END_IF;
                ELSIF (TargetCounts[2] < Z_Min_Count) OR (TargetCounts[2] > Z_Max_Count) THEN
                    SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#4;
                END_IF;
            END_IF;
        END_IF;
    ELSE
        CommandRejected := TRUE; RejectReason := WORD#7;
    END_IF;
ELSIF AutoMoveZRequest AND NOT UAOwnerActive THEN
    AutoMoveZRequestHandled := TRUE;
    AutoMoveZValidationReason := WORD#0;
    IF AutoMoveZActionId = UDINT#0 THEN AutoMoveZValidationReason := WORD#2;
    ELSIF NOT AutoMoveZPermitted THEN AutoMoveZValidationReason := WORD#5;
    ELSIF NOT AutoMoveZMachineBindingValid OR NOT AutoMoveZTargetValidated THEN
        AutoMoveZValidationReason := WORD#10;
    ELSIF NOT AutoMoveZAxisReady THEN AutoMoveZValidationReason := WORD#11;
    ELSIF NOT ControlEnable THEN AutoMoveZValidationReason := WORD#1;
    ELSIF AutoMoveZStopConfirmed OR StopRequestPending OR AutoMoveZActive OR
          CommandPending OR NOT StateIdle OR (FaultWord <> WORD#0) OR
          (HomePhase <> WORD#0) THEN AutoMoveZValidationReason := WORD#6;
    ELSIF NOT SequenceInitialized THEN AutoMoveZValidationReason := WORD#12;
    ELSIF ((OnlineMask AND WORD#4) = WORD#0) OR ((HomedMask AND WORD#4) = WORD#0) THEN
        AutoMoveZValidationReason := WORD#6;
    ELSIF (ReleasedMask AND WORD#4) <> WORD#0 THEN AutoMoveZValidationReason := WORD#9;
    ELSIF NOT ConfigurationValid OR NOT ParametersValid OR
          (CountPerMmZ <= LREAL#0.0) THEN AutoMoveZValidationReason := WORD#7;
    ELSIF (AutoMoveZSpeed_RPM < UINT#1) OR (AutoMoveZSpeed_RPM > UINT#255) OR
          (AutoMoveZAcceleration < UINT#1) OR (AutoMoveZAcceleration > UINT#255) THEN
        AutoMoveZValidationReason := WORD#2;
    END_IF;

    IF AutoMoveZValidationReason = WORD#0 THEN
        (* Use exactly the same retained zero, count/mm and sign convention as
           the established MoveXYZ path, then enforce configured count limits
           before converting to DINT or constructing a mailbox. *)
        ZTargetCountReal := DINT_TO_LREAL(Z_Zero_Count) +
            AutoMoveZTarget_mm * CountPerMmZ * SINT_TO_LREAL(Z_CountSign);
        IF (ZTargetCountReal < DINT_TO_LREAL(Z_Min_Count)) OR
           (ZTargetCountReal > DINT_TO_LREAL(Z_Max_Count)) THEN
            AutoMoveZValidationReason := WORD#5;
        ELSE
            AutoMoveZTargetCountLocal := LREAL_TO_DINT(ZTargetCountReal);
            IF (AutoMoveZTargetCountLocal < Z_Min_Count) OR
               (AutoMoveZTargetCountLocal > Z_Max_Count) THEN
                AutoMoveZValidationReason := WORD#5;
            END_IF;
        END_IF;
    END_IF;

    IF AutoMoveZValidationReason <> WORD#0 THEN
        CommandRejected := TRUE;
        RejectReason := AutoMoveZValidationReason;
        VisualAcceptedActionId := AutoMoveZActionId;
        VisualAcceptedResult := WORD#2;
        VisualAcceptedReason := AutoMoveZValidationReason;
    ELSE
        FOR I := 0 TO 2 DO TargetCounts[I] := ActualCounts[I]; END_FOR;
        TargetCounts[2] := AutoMoveZTargetCountLocal;
        SelectedCommand := WORD#1;
        SelectedMask := WORD#4;
        MoveRequest := TRUE;
        MoveSpeedRequestRPM := AutoMoveZSpeed_RPM;
        MoveAccelerationRequest := AutoMoveZAcceleration;
        AutoMoveZCommandSelected := TRUE;
    END_IF;
ELSIF MoveRequest OR PreviewRequest THEN
    PreviewValid := FALSE;
    Reachable := FALSE;
    ElbowUpValid := FALSE;
    ElbowDownValid := FALSE;
    IF ConfigurationValid THEN
        U := -TargetX_cm;
        V := TargetY_cm;
        CosElbow := ((U * U) + (V * V) - (Link1_cm * Link1_cm) - (Link2_cm * Link2_cm)) /
            (2.0 * Link1_cm * Link2_cm);
        IF (CosElbow >= -1.00000001) AND (CosElbow <= 1.00000001) THEN
            Reachable := TRUE;
            IF CosElbow > 1.0 THEN CosElbow := 1.0; ELSIF CosElbow < -1.0 THEN CosElbow := -1.0; END_IF;
            SinElbow := SQRT(1.0 - (CosElbow * CosElbow));
            IF CosElbow > 0.0 THEN ElbowRad := ATAN(SinElbow / CosElbow);
            ELSIF SinElbow >= 0.0 THEN ElbowRad := ATAN(SinElbow / CosElbow) + 3.14159265358979;
            ELSE ElbowRad := ATAN(SinElbow / CosElbow) - 3.14159265358979;
            END_IF;
            IF U > 0.0 THEN AlphaRad := ATAN(V / U);
            ELSIF U < 0.0 THEN
                IF V >= 0.0 THEN AlphaRad := ATAN(V / U) + 3.14159265358979;
                ELSE AlphaRad := ATAN(V / U) - 3.14159265358979; END_IF;
            ELSIF V > 0.0 THEN AlphaRad := 1.5707963267949;
            ELSIF V < 0.0 THEN AlphaRad := -1.5707963267949;
            ELSE AlphaRad := 0.0; END_IF;
            (* q2 positive/elbow-up candidate *)
            Numer := Link2_cm * SinElbow;
            Denom := Link1_cm + Link2_cm * CosElbow;
            IF Denom > 0.0 THEN BetaRad := ATAN(Numer / Denom);
            ELSIF Denom < 0.0 THEN
                IF Numer >= 0.0 THEN BetaRad := ATAN(Numer / Denom) + 3.14159265358979;
                ELSE BetaRad := ATAN(Numer / Denom) - 3.14159265358979; END_IF;
            ELSIF Numer >= 0.0 THEN BetaRad := 1.5707963267949;
            ELSE BetaRad := -1.5707963267949; END_IF;
            Q1Plus := (AlphaRad - BetaRad) * 180.0 / 3.14159265358979;
            Q2Plus := ElbowRad * 180.0 / 3.14159265358979;
            (* q2 negative/elbow-down candidate *)
            Numer := -Link2_cm * SinElbow;
            Denom := Link1_cm + Link2_cm * CosElbow;
            IF Denom > 0.0 THEN BetaRad := ATAN(Numer / Denom);
            ELSIF Denom < 0.0 THEN
                IF Numer >= 0.0 THEN BetaRad := ATAN(Numer / Denom) + 3.14159265358979;
                ELSE BetaRad := ATAN(Numer / Denom) - 3.14159265358979; END_IF;
            ELSIF Numer >= 0.0 THEN BetaRad := 1.5707963267949;
            ELSE BetaRad := -1.5707963267949; END_IF;
            Q1Minus := (AlphaRad - BetaRad) * 180.0 / 3.14159265358979;
            Q2Minus := -ElbowRad * 180.0 / 3.14159265358979;
            ElbowUpValid := (Q1Plus >= J1_Min_deg) AND (Q1Plus <= J1_Max_deg) AND
                (Q2Plus >= J2_Min_deg) AND (Q2Plus <= J2_Max_deg);
            ElbowDownValid := (Q1Minus >= J1_Min_deg) AND (Q1Minus <= J1_Max_deg) AND
                (Q2Minus >= J2_Min_deg) AND (Q2Minus <= J2_Max_deg);
            IF ElbowMode = SINT#1 THEN SelectedElbowUp := TRUE;
            ELSIF ElbowMode = SINT#0 THEN SelectedElbowUp := FALSE;
            ELSIF ElbowUpValid AND ElbowDownValid THEN
                IF (HomedMask AND WORD#3) = WORD#3 THEN
                    CostPlus := ABS(Q1Plus - CurrentJ1) + ABS(Q2Plus - CurrentJ2);
                    CostMinus := ABS(Q1Minus - CurrentJ1) + ABS(Q2Minus - CurrentJ2);
                ELSE
                    CostPlus := ABS(Q1Plus) + ABS(Q2Plus);
                    CostMinus := ABS(Q1Minus) + ABS(Q2Minus);
                END_IF;
                IF ABS(CostPlus - CostMinus) > 0.01 THEN SelectedElbowUp := CostPlus < CostMinus;
                ELSE SelectedElbowUp := DefaultElbowUp; END_IF;
            ELSE SelectedElbowUp := ElbowUpValid;
            END_IF;
            IF SelectedElbowUp THEN SelectedJ1 := Q1Plus; SelectedJ2 := Q2Plus;
            ELSE SelectedJ1 := Q1Minus; SelectedJ2 := Q2Minus; END_IF;
            IF (SelectedElbowUp AND ElbowUpValid) OR ((NOT SelectedElbowUp) AND ElbowDownValid) THEN
                PreviewValid := TRUE;
                PreviewJ1_deg := SelectedJ1;
                PreviewJ2_deg := SelectedJ2;
                PreviewJ1_Counts := LREAL_TO_DINT(DINT_TO_LREAL(ZeroJ1_Count) +
                    SelectedJ1 * CountPerDegreeJ1 * SINT_TO_LREAL(J1_CountSign));
                CompCount := 0;
                IF J2_CompEnabled THEN
                    CompCount := LREAL_TO_LINT(DINT_TO_LREAL(PreviewJ1_Counts - ZeroJ1_Count) * CompRatio);
                END_IF;
                PreviewJ2_Counts := LINT_TO_DINT(LREAL_TO_LINT(DINT_TO_LREAL(ZeroJ2_Count) +
                    SelectedJ2 * CountPerDegreeJ2 * SINT_TO_LREAL(J2_CountSign)) + CompCount);
                IF ManualEdgeMoveXYZ THEN
                    PreviewJ3_Counts := LREAL_TO_DINT(DINT_TO_LREAL(Z_Zero_Count) +
                        TargetZ_mm * CountPerMmZ * SINT_TO_LREAL(Z_CountSign));
                ELSE
                    PreviewJ3_Counts := ActualCounts[2];
                END_IF;
                IF MoveRequest AND ControlEnable AND StateIdle AND (FaultWord = WORD#0) AND
                   (HomePhase = WORD#0) AND ((HomedMask AND WORD#3) = WORD#3) AND
                   ((ReleasedMask AND WORD#3) = WORD#0) AND
                   ((OnlineMask AND WORD#3) = WORD#3) AND
                   ((NOT ManualEdgeMoveXYZ) OR ((HomedMask AND WORD#4) <> WORD#0)) AND
                   ((NOT ManualEdgeMoveXYZ) OR ((OnlineMask AND WORD#4) <> WORD#0)) AND
                   (PreviewJ3_Counts >= Z_Min_Count) AND (PreviewJ3_Counts <= Z_Max_Count) THEN
                    TargetCounts[0] := PreviewJ1_Counts;
                    TargetCounts[1] := PreviewJ2_Counts;
                    TargetCounts[2] := PreviewJ3_Counts;
                    SelectedMask := WORD#3;
                    IF ManualEdgeMoveXYZ THEN SelectedMask := WORD#7; END_IF;
                    SelectedCommand := WORD#1;
                ELSIF MoveRequest THEN
                    CommandRejected := TRUE;
                    IF NOT ControlEnable THEN RejectReason := WORD#1;
                    ELSIF (FaultWord <> WORD#0) OR NOT StateIdle OR (HomePhase <> WORD#0) THEN RejectReason := WORD#6;
                    ELSIF ((HomedMask AND WORD#3) <> WORD#3) THEN RejectReason := WORD#6;
                    ELSE RejectReason := WORD#5; END_IF;
                END_IF;
            ELSE
                PreviewValid := FALSE;
            END_IF;
        END_IF;
    END_IF;
    IF MoveRequest AND NOT PreviewValid THEN CommandRejected := TRUE; RejectReason := WORD#3; END_IF;
END_IF;

(* If a higher-priority Manual command won this scan, reject the correlated
   AUTO intent rather than silently leaving the sequencer waiting for ACK. A
   priority STOP remains owned by the stop monitor and is not converted into
   an action rejection here. *)
IF AutoMoveZRequest AND NOT AutoMoveZRequestHandled AND NOT StopRequestPending THEN
    CommandRejected := TRUE;
    RejectReason := WORD#6;
    VisualAcceptedActionId := AutoMoveZActionId;
    VisualAcceptedResult := WORD#2;
    VisualAcceptedReason := WORD#6;
END_IF;

(* Acceleration-aware coordinated speed planning for Cartesian/point motion.
   MKS V1.0.9 increments/decrements speed by 1 RPM every
   (256-acc)*50 us. Convert that ramp to count/s^2, estimate a symmetric
   accel/cruise/decel travel time at the requested speed, then solve for a
   per-axis speed that targets the longest axis' travel time. RTU writes are
   still dispatched sequentially, so this estimates synchronized completion;
   it cannot make the drives start on the same instant. *)
IF (SelectedCommand = WORD#1) AND MoveRequest AND NOT UAIsCountMove THEN
    MaxDistance := 0.0;
    FOR I := 0 TO 2 DO
        Distance[I] := 0.0;
        IF (SelectedMask AND SHL(WORD#1, I)) <> WORD#0 THEN
            Distance[I] := ABS(DINT_TO_LREAL(TargetCounts[I]) - DINT_TO_LREAL(ActualCounts[I]));
            IF Distance[I] > MaxDistance THEN MaxDistance := Distance[I]; END_IF;
        END_IF;
    END_FOR;

    SpeedLimitCountsPerSecond := UINT_TO_LREAL(MoveSpeedRequestRPM) * MotorCountsPerRev / 60.0;
    AccelerationCountsPerSecond2 := 0.0;
    IF (MoveAccelerationRequest > UINT#0) AND (MoveAccelerationRequest < UINT#256) AND
       (MotorCountsPerRev > 0.0) THEN
        AccelerationCountsPerSecond2 := MotorCountsPerRev /
            (60.0 * (256.0 - UINT_TO_LREAL(MoveAccelerationRequest)) * 0.00005);
    END_IF;

    (* Find the slowest minimum-time axis at the requested speed. *)
    MaxTravelSeconds := 0.0;
    IF SpeedLimitCountsPerSecond > 0.0 THEN
        FOR I := 0 TO 2 DO
            AxisTravelSeconds := 0.0;
            IF ((SelectedMask AND SHL(WORD#1, I)) <> WORD#0) AND (Distance[I] > 0.0) THEN
                IF AccelerationCountsPerSecond2 <= 0.0 THEN
                    AxisTravelSeconds := Distance[I] / SpeedLimitCountsPerSecond;
                ELSE
                    AccelDistanceAtLimit :=
                        (SpeedLimitCountsPerSecond * SpeedLimitCountsPerSecond) /
                        AccelerationCountsPerSecond2;
                    IF Distance[I] <= AccelDistanceAtLimit THEN
                        AxisTravelSeconds := 2.0 * SQRT(Distance[I] / AccelerationCountsPerSecond2);
                    ELSE
                        AccelTimeAtLimit := SpeedLimitCountsPerSecond / AccelerationCountsPerSecond2;
                        AxisTravelSeconds := Distance[I] / SpeedLimitCountsPerSecond + AccelTimeAtLimit;
                    END_IF;
                END_IF;
                IF AxisTravelSeconds > MaxTravelSeconds THEN MaxTravelSeconds := AxisTravelSeconds; END_IF;
            END_IF;
        END_FOR;
    END_IF;

    (* For each axis, solve the lower-speed trapezoid root for the common
       duration. Quantization and the drive's 1 RPM minimum impose a small
       residual arrival-time error, especially for very short moves. *)
    FOR I := 0 TO 2 DO
        AxisCommandSpeed_RPM[I] := UINT#0;
        IF (SelectedMask AND SHL(WORD#1, I)) <> WORD#0 THEN
            IF SynchronizedArrival AND (MaxDistance > 0.0) THEN
                IF Distance[I] <= 0.0 THEN
                    (* A selected axis already at target must still pass the
                       firmware's non-zero per-axis speed validation. *)
                    SpeedCalc := UINT_TO_LREAL(MoveSpeedRequestRPM);
                ELSIF (MaxTravelSeconds > 0.0) AND (MotorCountsPerRev > 0.0) THEN
                    IF AccelerationCountsPerSecond2 <= 0.0 THEN
                        ProfileSpeedCountsPerSecond := Distance[I] / MaxTravelSeconds;
                    ELSE
                        ProfileDiscriminant :=
                            (AccelerationCountsPerSecond2 * MaxTravelSeconds) *
                            (AccelerationCountsPerSecond2 * MaxTravelSeconds) -
                            4.0 * AccelerationCountsPerSecond2 * Distance[I];
                        IF ProfileDiscriminant < 0.0 THEN ProfileDiscriminant := 0.0; END_IF;
                        ProfileRoot := SQRT(ProfileDiscriminant);
                        ProfileSpeedCountsPerSecond :=
                            0.5 * (AccelerationCountsPerSecond2 * MaxTravelSeconds - ProfileRoot);
                    END_IF;
                    SpeedCalc := ProfileSpeedCountsPerSecond * 60.0 / MotorCountsPerRev;
                ELSE
                    SpeedCalc := UINT_TO_LREAL(MoveSpeedRequestRPM);
                END_IF;
                IF SpeedCalc < 1.0 THEN SpeedCalc := 1.0; END_IF;
                IF SpeedCalc > UINT_TO_LREAL(MoveSpeedRequestRPM) THEN SpeedCalc := UINT_TO_LREAL(MoveSpeedRequestRPM); END_IF;
                IF SpeedCalc > 3000.0 THEN SpeedCalc := 3000.0; END_IF;
                AxisCommandSpeed_RPM[I] := LREAL_TO_UINT(SpeedCalc);
            ELSE
                AxisCommandSpeed_RPM[I] := MoveSpeedRequestRPM;
            END_IF;
        END_IF;
    END_FOR;

    (* Re-estimate from the quantized per-axis RPM values actually packed to
       the mailbox, so the displayed duration reflects the selected profile. *)
    TravelSeconds := 0.0;
    IF MotorCountsPerRev > 0.0 THEN
        FOR I := 0 TO 2 DO
            AxisTravelSeconds := 0.0;
            IF ((SelectedMask AND SHL(WORD#1, I)) <> WORD#0) AND
               (Distance[I] > 0.0) AND (AxisCommandSpeed_RPM[I] > UINT#0) THEN
                ProfileSpeedCountsPerSecond :=
                    UINT_TO_LREAL(AxisCommandSpeed_RPM[I]) * MotorCountsPerRev / 60.0;
                IF AccelerationCountsPerSecond2 <= 0.0 THEN
                    AxisTravelSeconds := Distance[I] / ProfileSpeedCountsPerSecond;
                ELSE
                    AccelDistanceAtLimit :=
                        (ProfileSpeedCountsPerSecond * ProfileSpeedCountsPerSecond) /
                        AccelerationCountsPerSecond2;
                    IF Distance[I] <= AccelDistanceAtLimit THEN
                        AxisTravelSeconds := 2.0 * SQRT(Distance[I] / AccelerationCountsPerSecond2);
                    ELSE
                        AccelTimeAtLimit := ProfileSpeedCountsPerSecond / AccelerationCountsPerSecond2;
                        AxisTravelSeconds := Distance[I] / ProfileSpeedCountsPerSecond + AccelTimeAtLimit;
                    END_IF;
                END_IF;
                IF AxisTravelSeconds > TravelSeconds THEN TravelSeconds := AxisTravelSeconds; END_IF;
            END_IF;
        END_FOR;
        EstimatedMove_ms := LREAL_TO_UDINT(TravelSeconds * 1000.0);
    END_IF;
END_IF;

(* Count MoveJ already carries the backend's synchronized per-axis RPM. *)
IF (SelectedCommand = WORD#1) AND MoveRequest AND UAIsCountMove THEN
    FOR I := 0 TO 2 DO
        AxisCommandSpeed_RPM[I] := UINT#0;
        IF (SelectedMask AND SHL(WORD#1, I)) <> WORD#0 THEN
            AxisCommandSpeed_RPM[I] := UAAxisSpeed_RPM[I];
        END_IF;
    END_FOR;
END_IF;

(* STOP and RESET may preempt an active move (but never overwrite an
   unacknowledged Modbus write). Other commands require terminal/idle state. *)
NewCommandReady := (SelectedCommand <> WORD#0) AND SequenceInitialized AND
    (NOT CommandPending) AND
    (StateIdle OR (SelectedCommand = WORD#4) OR (SelectedCommand = WORD#7));
IF NewCommandReady THEN
    IF (SelectedCommand <> WORD#4) AND (SelectedCommand <> WORD#7) THEN
        IF NOT (ControlEnable OR UAControlEnabled) THEN SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#1;
        ELSIF FaultWord <> WORD#0 THEN SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#6;
        ELSIF (RequireOnline AND ((OnlineMask AND SelectedMask) <> SelectedMask)) THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#6;
        ELSIF ((SelectedCommand = WORD#1) OR (SelectedCommand = WORD#6) OR
               (SelectedCommand = WORD#10) OR (SelectedCommand = WORD#11)) AND
              ((ReleasedMask AND SelectedMask) <> WORD#0) THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#9;
        ELSIF ((SelectedCommand = WORD#1) OR (SelectedCommand = WORD#10) OR
               (SelectedCommand = WORD#11)) AND NOT ParametersValid THEN
            SelectedCommand := WORD#0; CommandRejected := TRUE; RejectReason := WORD#7;
        END_IF;
    END_IF;
    IF SelectedCommand <> WORD#0 THEN
        FOR I := 0 TO 15 DO MotionImage[I] := WORD#0; END_FOR;
        Sequence := Sequence + WORD#1;
        IF Sequence = WORD#0 THEN Sequence := WORD#1; END_IF;
        IF UAActionActiveLocal THEN
            IF ((UAOperation = WORD#5) AND (SelectedCommand = WORD#2)) OR
               ((UAOperation = WORD#6) AND (SelectedCommand = WORD#3)) OR
               ((UAOperation = WORD#7) AND (SelectedCommand = WORD#4)) OR
               ((UAOperation = WORD#8) AND (SelectedCommand = WORD#7)) OR
               ((UAOperation = WORD#9) AND (SelectedCommand = WORD#1)) OR
               ((UAOperation = WORD#13) AND (SelectedCommand = WORD#1)) OR
               ((UAOperation = WORD#12) AND UAHomeConfigOnly AND
                (HomePhase = WORD#10) AND (SelectedCommand = WORD#8)) OR
               ((UAOperation = WORD#10) AND (HomePhase = WORD#30) AND
                (SelectedCommand = WORD#6)) OR
               ((UAOperation = WORD#11) AND (HomePhase = WORD#30) AND
                (SelectedCommand = WORD#10)) OR
               ((UAOperation = WORD#17) AND (HomePhase = WORD#40) AND
                (SelectedCommand = WORD#2)) THEN
                UAActionExpectedSequence := Sequence;
                UAActionExpectedCommand := SelectedCommand;
                UAActionExpectedMask := SelectedMask;
                UAActionStartRequestCount := RTUDiagnostics[0];
                UAActionFinalSequenceAssigned := TRUE;
                UAAckAxisMask := SelectedMask;
                UAAckFirmwareCommand := SelectedCommand;
                UAAckFinalSequence := Sequence;
            END_IF;
        END_IF;
        MotionImage[0] := Sequence;
        MotionImage[1] := SelectedCommand;
        MotionImage[2] := MoveAccelerationRequest;
        MotionImage[3] := MoveSpeedRequestRPM;
        IF (SelectedCommand = WORD#1) OR (SelectedCommand = WORD#6) OR
           (SelectedCommand = WORD#10) THEN
            IF SelectedCommand = WORD#1 THEN
                FOR I := 0 TO 2 DO
                    MotionImage[4 + I * 2] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(TargetCounts[I]), 16));
                    MotionImage[5 + I * 2] := DWORD_TO_WORD(DINT_TO_DWORD(TargetCounts[I]) AND DWORD#16#FFFF);
                END_FOR;
            ELSE
                FOR I := 0 TO 2 DO
                    IF UAHomeOffsetOverride AND
                       ((UAOperation = WORD#11) OR (UAOperation = WORD#17)) THEN
                        MotionImage[4 + I * 2] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(UATargetCounts[I]), 16));
                        MotionImage[5 + I * 2] := DWORD_TO_WORD(DINT_TO_DWORD(UATargetCounts[I]) AND DWORD#16#FFFF);
                    ELSE
                        MotionImage[4 + I * 2] := DWORD_TO_WORD(SHR(DINT_TO_DWORD(HomeOffset_Counts[I]), 16));
                        MotionImage[5 + I * 2] := DWORD_TO_WORD(DINT_TO_DWORD(HomeOffset_Counts[I]) AND DWORD#16#FFFF);
                    END_IF;
                END_FOR;
            END_IF;
            IF UAIsCountMove THEN
                MotionImage[10] := UDINT_TO_WORD(SHR(CommandTimeout_ms, 16));
                MotionImage[11] := UDINT_TO_WORD(CommandTimeout_ms AND UDINT#16#FFFF);
            ELSIF (UAOperation = WORD#10) OR (UAOperation = WORD#11) OR
                  (UAOperation = WORD#17) THEN
                MotionImage[10] := UDINT_TO_WORD(SHR(HomeTimeoutRequest_ms, 16));
                MotionImage[11] := UDINT_TO_WORD(HomeTimeoutRequest_ms AND UDINT#16#FFFF);
            ELSE
                MotionImage[10] := UDINT_TO_WORD(SHR(Timeout_ms, 16));
                MotionImage[11] := UDINT_TO_WORD(Timeout_ms AND UDINT#16#FFFF);
            END_IF;
        END_IF;
        MotionImage[12] := SelectedMask;
        IF SelectedCommand = WORD#11 THEN
            FOR I := 0 TO 2 DO MotionImage[13 + I] := UINT_TO_WORD(HomeSpeedRequest_RPM[I]); END_FOR;
        ELSIF (SelectedCommand = WORD#10) AND UAActionActiveLocal AND
              UAHomeOffsetOverride AND
              ((UAOperation = WORD#11) OR (UAOperation = WORD#17)) THEN
            FOR I := 0 TO 2 DO
                MotionImage[13 + I] := UINT_TO_WORD(HomeOffsetSpeedRequest_RPM[I]);
            END_FOR;
        ELSIF SelectedCommand = WORD#1 THEN
            (* Jog commands use a common speed; Cartesian commands use the
               precomputed proportional speed request for synchronized arrival. *)
            IF MoveRequest THEN
                FOR I := 0 TO 2 DO MotionImage[13 + I] := UINT_TO_WORD(AxisCommandSpeed_RPM[I]); END_FOR;
            ELSE
                FOR I := 0 TO 2 DO
                    IF (SelectedMask AND SHL(WORD#1, I)) <> WORD#0 THEN
                        MotionImage[13 + I] := UINT_TO_WORD(MoveSpeedRequestRPM);
                    END_IF;
                END_FOR;
            END_IF;
        END_IF;
        MotionCommit := TRUE;
        CommandPending := TRUE;
        IF AutoMoveZCommandSelected THEN
            AutoMoveZActionIdLocal := AutoMoveZActionId;
            AutoMoveZExpectedSequence := Sequence;
            AutoMoveZTargetCountLocal := TargetCounts[2];
            AutoMoveZAcknowledged := FALSE;
            AutoMoveZActive := TRUE;
        END_IF;
        IF SelectedCommand = WORD#4 THEN StopRequestPending := FALSE; END_IF;
        CommandAckTimedOut := FALSE;
        CommandRetryCount := USINT#0;
        Commit := TRUE;
        CommandRejected := FALSE;
        RejectReason := WORD#0;
        IF HomePhase = WORD#5 THEN HomePhase := WORD#6; HomeExpectedSequence := Sequence;
        ELSIF HomePhase = WORD#10 THEN HomePhase := WORD#11; HomeExpectedSequence := Sequence;
        ELSIF HomePhase = WORD#20 THEN HomePhase := WORD#21; HomeExpectedSequence := Sequence;
        ELSIF HomePhase = WORD#30 THEN HomePhase := WORD#31; HomeExpectedSequence := Sequence;
        ELSIF HomePhase = WORD#40 THEN HomePhase := WORD#41; HomeExpectedSequence := Sequence;
        END_IF;
        IF SelectedCommand = WORD#3 THEN ReleasedMask := ReleasedMask OR SelectedMask;
        ELSIF SelectedCommand = WORD#2 THEN ReleasedMask := ReleasedMask AND NOT SelectedMask;
        END_IF;
        IF SelectedCommand = WORD#3 THEN ReleaseCommandPending := FALSE; END_IF;
    END_IF;
ELSIF (SelectedCommand <> WORD#0) AND NOT StateIdle AND
      (SelectedCommand <> WORD#4) AND (SelectedCommand <> WORD#7) THEN
    CommandRejected := TRUE; RejectReason := WORD#6;
ELSIF (SelectedCommand <> WORD#0) AND NOT SequenceInitialized THEN
    CommandRejected := TRUE; RejectReason := WORD#12;
END_IF;

(* A validated visual intent can still be rejected by the common controller
   gates above; always return a correlated response instead of leaving the
   sequencer waiting for a dispatch ACK that was never committed. *)
IF AutoMoveZCommandSelected AND NOT AutoMoveZActive AND
   (VisualAcceptedActionId <> AutoMoveZActionId) THEN
    CommandRejected := TRUE;
    IF RejectReason = WORD#0 THEN RejectReason := WORD#6; END_IF;
    VisualAcceptedActionId := AutoMoveZActionId;
    VisualAcceptedResult := WORD#2;
    VisualAcceptedReason := RejectReason;
END_IF;

(* A visual MOVE_Z completion is correlated to the PSoC sequence allocated
   for that exact action. The bridge remains fail-closed, so these outputs are
   diagnostic plumbing until commissioning enables the upstream gates. *)
AutoMoveZDoneTimer(
    IN := AutoMoveZActive AND
          (Sequence = AutoMoveZExpectedSequence) AND
          (AcceptedSequence = AutoMoveZExpectedSequence) AND
          (State = WORD#3) AND (FaultWord = WORD#0),
    PT := T#250ms);
IF AutoMoveZActive THEN
    IF (FaultWord <> WORD#0) OR (State = WORD#4) THEN
        VisualTerminalActionId := AutoMoveZActionIdLocal;
        VisualTerminalResult := WORD#5;
        IF FaultWord <> WORD#0 THEN VisualTerminalReason := FaultWord;
        ELSE VisualTerminalReason := WORD#6; END_IF;
        AutoMoveZActive := FALSE;
        AutoMoveZAcknowledged := FALSE;
    ELSIF AutoMoveZStopConfirmed THEN
        VisualTerminalActionId := AutoMoveZActionIdLocal;
        VisualTerminalResult := WORD#4;
        VisualTerminalReason := WORD#0;
        AutoMoveZActive := FALSE;
        AutoMoveZAcknowledged := FALSE;
    ELSIF CommandAckTimedOut AND
          (Sequence = AutoMoveZExpectedSequence) AND
          (AcceptedSequence <> AutoMoveZExpectedSequence) THEN
        VisualTerminalActionId := AutoMoveZActionIdLocal;
        VisualTerminalResult := WORD#3;
        VisualTerminalReason := WORD#11;
        AutoMoveZActive := FALSE;
        AutoMoveZAcknowledged := FALSE;
    ELSIF (Sequence = AutoMoveZExpectedSequence) AND
          (AcceptedSequence = AutoMoveZExpectedSequence) THEN
        IF NOT AutoMoveZAcknowledged THEN
            VisualAcceptedActionId := AutoMoveZActionIdLocal;
            VisualAcceptedResult := WORD#1;
            VisualAcceptedReason := WORD#0;
            AutoMoveZAcknowledged := TRUE;
        END_IF;
        IF AutoMoveZDoneTimer.Q THEN
            VisualTerminalActionId := AutoMoveZActionIdLocal;
            VisualTerminalResult := WORD#1;
            VisualTerminalReason := WORD#0;
            AutoMoveZActive := FALSE;
            AutoMoveZAcknowledged := FALSE;
        END_IF;
    END_IF;
END_IF;

(* Bridge admission uses current coupling/reference state and refuses a new UA
   session while a legacy internal action remains pending. *)
UAJ1JogCouples := J2_CompEnabled AND ((HomedMask AND WORD#3) = WORD#3);
UALegacyActionPending := ReleaseCommandPending OR AutoMoveZActive;
