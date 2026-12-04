FUNCTION_BLOCK FB_SCARA_EmergencyRearmRecovery
VAR_INPUT
    NowMs : UDINT;
    xRequest : BOOL;
    RequestGeneration : UDINT;
    xPreflightPermit : BOOL;
    xPreDispatchContinuePermit : BOOL;
    xDispatchPermit : BOOL;
    xBeforeAckPermit : BOOL;
    xVerifyPermit : BOOL;
    xPostAckStatusValid : BOOL;
    xTerminalGatesValid : BOOL;
    xStop : BOOL;
END_VAR
VAR_IN_OUT
    PrimarySlave : IoDrvModbusTCP.ModbusTCPSlave;
    PrimaryInput : ARRAY[0..124] OF WORD;
END_VAR
VAR_OUTPUT
    xReady : BOOL := FALSE;
    xQuiescent : BOOL := FALSE;
    xBusy : BOOL := FALSE;
    xDone : BOOL := FALSE;
    xFailed : BOOL := FALSE;
    xDispatchIssued : BOOL := FALSE;
    DispatchGeneration : UDINT := UDINT#0;
    xModbusErrorRecorded : BOOL := FALSE;
    ModbusErrorGeneration : UDINT := UDINT#0;
    xWriteAcknowledged : BOOL := FALSE;
    xPrimaryImageFresh : BOOL := FALSE;
    xPrimaryStatusValid : BOOL := FALSE;
    xPrimaryLatchActive : BOOL := TRUE;
    xPrimaryDI3Active : BOOL := TRUE;
    xPrimaryStopAcksValid : BOOL := FALSE;
    xPrimarySafeActive : BOOL := FALSE;
    xPrimaryStopTerminal : BOOL := FALSE;
    PrimarySampleSequence : UDINT := UDINT#0;
    PrimaryBootNonceSnapshot : ULINT := ULINT#0;
    TransactionError : IoDrvModbusTCP.MB_ErrorCodes;
END_VAR
VAR
    RecoveryRequest : IoDrvModbusTCP.ModbusRequest;
    RecoveryCommand : IoDrvModbusTCP.ModbusCommand;
    RecoveryData : ARRAY[0..0] OF WORD;
    RequestExecute : BOOL := FALSE;
    RequestAbort : BOOL := FALSE;
    (* 0 IDLE, 1 DISPATCH, 2 WAIT_ACK, 3 VERIFY, 4 DRAIN. *)
    RecoveryState : USINT := USINT#0;
    RequestOutputsReset : BOOL := FALSE;
    FreshResponseArmed : BOOL := FALSE;
    RequestGenerationSeen : BOOL := FALSE;
    LastRequestGeneration : UDINT := UDINT#0;
    PendingRequestGeneration : UDINT := UDINT#0;
    PrimaryBootNonce : ULINT := ULINT#0;
    LastObservedBootNonce : ULINT := ULINT#0;
    PendingBootNonce : ULINT := ULINT#0;
    PrimaryBootNonceSeen : BOOL := FALSE;
    LastPrimarySequence : UDINT := UDINT#0;
    LastPrimarySequenceTick : UDINT := UDINT#0;
    PrimarySequenceSeen : BOOL := FALSE;
    PrimarySequenceReceived : BOOL := FALSE;
    PrimaryImageAgeMs : UDINT := UDINT#16#FFFFFFFF;
    VerifyStartSequence : UDINT := UDINT#0;
    RequestStartedAtMs : UDINT := UDINT#0;
    VerifyStartedAtMs : UDINT := UDINT#0;
    ElapsedMs : UDINT := UDINT#0;
    RequestTimeoutMs : UDINT := UDINT#200;
    VerifyTimeoutMs : UDINT := UDINT#1500;
    PreflightIndex : INT := 0;
    PrimaryFeedbackValid : BOOL := FALSE;
    PrimaryQualityValid : BOOL := FALSE;
    PrimarySourceFresh : BOOL := FALSE;
END_VAR

(* The primary server's cyclic full-map FC04 input is the only verification
   source for this transaction. IR10/11 is the acquisition sequence; observing
   it advance locally proves a new primary image arrived. IR6/7 binds the
   attempt to one gateway boot so a reset cannot satisfy the sequence check. *)
PrimarySampleSequence :=
    SHL(WORD_TO_UDINT(PrimaryInput[10]), 16) OR
    WORD_TO_UDINT(PrimaryInput[11]);
PrimaryBootNonce :=
    SHL(WORD_TO_ULINT(PrimaryInput[6]), 48) OR
    SHL(WORD_TO_ULINT(PrimaryInput[7]), 32) OR
    SHL(WORD_TO_ULINT(PrimaryInput[8]), 16) OR
    WORD_TO_ULINT(PrimaryInput[9]);
PrimaryBootNonceSnapshot := PrimaryBootNonce;

IF NOT PrimaryBootNonceSeen THEN
    PrimaryBootNonceSeen := TRUE;
    LastObservedBootNonce := PrimaryBootNonce;
END_IF;
IF NOT PrimarySequenceSeen THEN
    PrimarySequenceSeen := TRUE;
    LastPrimarySequence := PrimarySampleSequence;
    LastPrimarySequenceTick := NowMs;
    PrimarySequenceReceived := FALSE;
ELSIF PrimaryBootNonce <> LastObservedBootNonce THEN
    (* A different firmware boot invalidates a pending one-shot request. *)
    LastObservedBootNonce := PrimaryBootNonce;
    LastPrimarySequence := PrimarySampleSequence;
    LastPrimarySequenceTick := NowMs;
    PrimarySequenceReceived := FALSE;
ELSIF PrimarySampleSequence <> LastPrimarySequence THEN
    LastPrimarySequence := PrimarySampleSequence;
    LastPrimarySequenceTick := NowMs;
    PrimarySequenceReceived := TRUE;
END_IF;

IF NowMs >= LastPrimarySequenceTick THEN
    PrimaryImageAgeMs := NowMs - LastPrimarySequenceTick;
ELSE
    PrimaryImageAgeMs :=
        (UDINT#16#FFFFFFFF - LastPrimarySequenceTick) + NowMs + UDINT#1;
END_IF;
xPrimaryImageFresh := PrimarySequenceReceived AND
                      (PrimaryImageAgeMs < UDINT#250);

PrimaryQualityValid :=
    ((PrimaryInput[80] = WORD#7) OR (PrimaryInput[80] = WORD#8)) AND
    ((PrimaryInput[71] AND WORD#16#0001) <> WORD#0) AND
    ((PrimaryInput[71] AND WORD#16#0008) = WORD#0) AND
    (PrimaryInput[90] <> WORD#16#FFFF) AND
    (PrimaryInput[90] <= WORD#100) AND
    ((PrimaryInput[14] AND WORD#16#0003) = WORD#16#0003) AND
    (PrimaryInput[15] = WORD#1) AND
    ((PrimaryInput[81] AND WORD#16#0400) <> WORD#0);
PrimaryFeedbackValid := TRUE;
FOR PreflightIndex := 0 TO 2 DO
    IF (PrimaryInput[91 + PreflightIndex] = WORD#16#FFFF) OR
       (PrimaryInput[91 + PreflightIndex] >= WORD#700) THEN
        PrimaryFeedbackValid := FALSE;
    END_IF;
END_FOR;
IF (PrimaryInput[120] = WORD#16#FFFF) OR
   (PrimaryInput[120] >= WORD#700) THEN
    PrimaryFeedbackValid := FALSE;
END_IF;
xPrimaryStatusValid := xPrimaryImageFresh AND PrimaryQualityValid AND
                       PrimaryFeedbackValid;
xPrimaryLatchActive := (PrimaryInput[81] AND WORD#16#0200) <> WORD#0;
xPrimaryDI3Active := (PrimaryInput[4] AND WORD#16#0004) = WORD#0;
xPrimaryStopAcksValid := (PrimaryInput[94] = WORD#7) AND
                         (PrimaryInput[95] = WORD#0);
xPrimarySafeActive := (PrimaryInput[81] AND WORD#16#0001) <> WORD#0;
xPrimaryStopTerminal := (PrimaryInput[97] = WORD#3) AND
                        (PrimaryInput[98] = WORD#0);
PrimarySourceFresh := xPrimaryStatusValid AND NOT xPrimaryDI3Active;

RequestExecute := FALSE;
RequestAbort := FALSE;
xDone := FALSE;
xFailed := FALSE;
xWriteAcknowledged := FALSE;
RequestOutputsReset := NOT RecoveryRequest.xBusy AND
                       NOT RecoveryRequest.xDone AND
                       NOT RecoveryRequest.xError AND
                       NOT RecoveryRequest.xAborted;

CASE RecoveryState OF
    USINT#0: (* IDLE; accept one strictly new request identity. *)
        IF xRequest THEN
            IF RequestGenerationSeen AND
               (RequestGeneration <= LastRequestGeneration) THEN
                xFailed := TRUE;
            ELSE
                xDispatchIssued := FALSE;
                DispatchGeneration := UDINT#0;
                xModbusErrorRecorded := FALSE;
                ModbusErrorGeneration := UDINT#0;
                RequestGenerationSeen := TRUE;
                LastRequestGeneration := RequestGeneration;
                IF (RequestGeneration <> UDINT#0) AND
                   NOT RecoveryRequest.xBusy AND xPreflightPermit AND
                   PrimarySourceFresh AND xPrimaryLatchActive AND
                   ((PrimaryInput[81] AND WORD#16#0001) <> WORD#0) AND
                   xPrimaryStopAcksValid THEN
                    PendingRequestGeneration := RequestGeneration;
                    PendingBootNonce := PrimaryBootNonce;
                    RecoveryState := USINT#1;
                ELSE
                    xFailed := TRUE;
                END_IF;
            END_IF;
        END_IF;

    USINT#1: (* DISPATCH exactly one Unit-100 FC06 HR95=KR. *)
        IF xStop OR NOT xPreDispatchContinuePermit OR
           (PendingBootNonce <> PrimaryBootNonce) THEN
            xFailed := TRUE;
            RecoveryState := USINT#0;
        ELSIF NOT xDispatchPermit THEN
            (* Keep this single accepted request pending while the bridge's
               shared bounded readiness timer waits for the exact gates. *)
            RequestExecute := FALSE;
        ELSIF NOT RecoveryRequest.xBusy THEN
            RecoveryCommand.FunctionCode := 6;
            RecoveryCommand.uiReadOffset := 0;
            RecoveryCommand.uiReadLen := 0;
            RecoveryCommand.uiWriteOffset := 95;
            RecoveryCommand.uiWriteLen := 1;
            RecoveryData[0] := WORD#16#4B52;
            RequestStartedAtMs := NowMs;
            FreshResponseArmed := RequestOutputsReset;
            RequestExecute := TRUE;
            xDispatchIssued := TRUE;
            DispatchGeneration := PendingRequestGeneration;
            RecoveryState := USINT#2;
        END_IF;

    USINT#2: (* WAIT_ACK; keep Execute low after the dispatch scan so
                  ModbusRequest can clear its terminal outputs. *)
        IF NowMs >= RequestStartedAtMs THEN
            ElapsedMs := NowMs - RequestStartedAtMs;
        ELSE
            ElapsedMs :=
                (UDINT#16#FFFFFFFF - RequestStartedAtMs) + NowMs + UDINT#1;
        END_IF;
        IF xStop OR NOT xBeforeAckPermit OR
           (PendingBootNonce <> PrimaryBootNonce) OR
           (ElapsedMs >= RequestTimeoutMs) THEN
            RequestAbort := TRUE;
            xFailed := TRUE;
            RecoveryState := USINT#4;
        ELSIF RecoveryRequest.xBusy OR RequestOutputsReset THEN
            (* A busy or cleared image after dispatch retires the old terminal. *)
            FreshResponseArmed := TRUE;
        ELSIF FreshResponseArmed AND
              (RecoveryRequest.xError OR RecoveryRequest.xAborted) THEN
            TransactionError := RecoveryRequest.ModbusError;
            xModbusErrorRecorded := RecoveryRequest.xError AND
                                    NOT RecoveryRequest.xAborted;
            ModbusErrorGeneration := PendingRequestGeneration;
            xFailed := TRUE;
            RecoveryState := USINT#4;
        ELSIF FreshResponseArmed AND RecoveryRequest.xDone THEN
            xWriteAcknowledged := TRUE;
            VerifyStartSequence := PrimarySampleSequence;
            VerifyStartedAtMs := NowMs;
            RecoveryState := USINT#3;
        END_IF;

    USINT#3: (* VERIFY a fresh primary FC04 image after the FC06 ACK. *)
        IF NowMs >= VerifyStartedAtMs THEN
            ElapsedMs := NowMs - VerifyStartedAtMs;
        ELSE
            ElapsedMs :=
                (UDINT#16#FFFFFFFF - VerifyStartedAtMs) + NowMs + UDINT#1;
        END_IF;
        IF xStop OR NOT xVerifyPermit OR
           (PendingBootNonce <> PrimaryBootNonce) OR
           (ElapsedMs >= VerifyTimeoutMs) THEN
            xFailed := TRUE;
            RecoveryState := USINT#4;
        ELSIF PrimarySampleSequence <> VerifyStartSequence THEN
            VerifyStartSequence := PrimarySampleSequence;
            IF PrimarySourceFresh AND NOT xPrimaryLatchActive AND
               xPrimaryStopAcksValid AND xPostAckStatusValid AND
               xTerminalGatesValid THEN
                xDone := TRUE;
                RecoveryState := USINT#4;
            END_IF;
        END_IF;

    USINT#4: (* DRAIN; ignore every late terminal from the previous request. *)
        IF NOT RecoveryRequest.xBusy THEN
            RecoveryState := USINT#0;
        END_IF;

ELSE
    RequestAbort := TRUE;
    xFailed := TRUE;
    RecoveryState := USINT#4;
END_CASE;

xBusy := (RecoveryState <> USINT#0) AND (RecoveryState <> USINT#4);
xReady := (RecoveryState = USINT#0) AND NOT RecoveryRequest.xBusy;
xQuiescent := ((RecoveryState = USINT#0) OR (RecoveryState = USINT#4)) AND
              NOT RecoveryRequest.xBusy AND NOT RequestExecute;
RecoveryRequest(
    Slave := PrimarySlave,
    xExecute := RequestExecute,
    xAbort := RequestAbort,
    usiUnitID := 100,
    ModbusCommand := RecoveryCommand,
    pSendData := ADR(RecoveryData),
    pRecvData := ADR(RecoveryData));
