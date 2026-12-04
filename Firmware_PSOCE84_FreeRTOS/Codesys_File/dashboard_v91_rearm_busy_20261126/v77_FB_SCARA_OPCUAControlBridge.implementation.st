(* Dedicated V1 control bridge. The one-second UA owner lease is intentionally
   independent of the PSoC RTU watchdog. TIME() wrap-safe subtraction is used
   for both the lease and the raw gateway receipt-age estimate. *)
NowMs := TO_UDINT(TIME());
UARequestPulse := FALSE;
PriorityStopPulse := FALSE;
PayloadTagCommit := FALSE;
PayloadTagReadbackMatches := TRUE;
FOR PayloadTagIndex := 0 TO 11 DO
    IF PayloadTagReadback[PayloadTagIndex] <> PayloadTagWords[PayloadTagIndex] THEN
        PayloadTagReadbackMatches := FALSE;
    END_IF;
END_FOR;
UAReferenceResetPulse := FALSE;
RawCounterRollbackDetected := FALSE;
AcceptedSequenceResetDetected := FALSE;
RawCounterDeltaLocal := UDINT#0;
RawCounterExpectedTicksLocal := UDINT#0;

IF NOT Initialized THEN
    Initialized := TRUE;
    LastCommandTransportReady := CommandTransportReady;
    LastCommitId := CommitId;
    PayloadTagClearRequired := FALSE;
    PayloadTagArmed := FALSE;
    PayloadTagMoveActive := FALSE;
    PayloadTagConsumed := FALSE;
    PayloadTagPending := FALSE;
    PayloadOwnerWasActive := FALSE;
    LastStopId := StopId;
    ActiveSessionId := UDINT#0;
    OwnerActive := FALSE;
    Armed := FALSE;
    EnabledMask := WORD#0;
    EnableKnownMask := WORD#0;
    ReferencedMask := WORD#0;
    TeachHoldRequired := TRUE;
    RawCounterSeen := FALSE;
    RawReceiptEstablished := FALSE;
    DownstreamStaleEpisode := FALSE;
    RawAgeLocal := UDINT#16#FFFFFFFF;
    Frame[149] := WORD#16#FFFF;
END_IF;

(* IR58 is a gateway uptime counter that advances every 100 ms, not an ADU
   counter. A PLC restart starts unavailable; only a newly observed advance
   establishes receipt, conservatively at least one counter period old. The
   low WORD wraps every 6553.6 seconds. Accept a decrease as wrap only for a
   high-to-low boundary crossing whose modulo advance fits elapsed 100 ms ticks
   plus two quantization counts; a reboot at that exact boundary is ambiguous.
   RawInput is the last complete 125-WORD ADU image: KeepLastValue can repeat a
   value but cannot replace a previously observed nonzero IR96 with an older
   zero. Therefore a nonzero-to-zero accepted-sequence transition is fresh
   reset evidence even if IR58 is equal or ahead after reboot. *)
(* Firmware mailbox sequences skip zero. Check the complete raw image each PLC
   scan so a reset is detected immediately, including when IR58 aliases its
   previous value. The transition itself establishes freshness; repeated zero
   values do not retrigger after the baseline has been updated. *)
IF (LastObservedAcceptedSequence <> WORD#0) AND (RawInput[96] = WORD#0) THEN
    AcceptedSequenceResetDetected := TRUE;
END_IF;
LastObservedAcceptedSequence := RawInput[96];

NewRawCounter := RawInput[58];
IF NOT RawCounterSeen THEN
    RawCounterSeen := TRUE;
    LastRawCounter := NewRawCounter;
    LastRawTick := NowMs;
    RawReceiptEstablished := FALSE;
    RawAgeLocal := UDINT#16#FFFFFFFF;
ELSIF NewRawCounter <> LastRawCounter THEN
    ElapsedLocal := NowMs - LastRawTick;
    RawCounterDeltaLocal :=
        ((WORD_TO_UDINT(NewRawCounter) + UDINT#65536 - WORD_TO_UDINT(LastRawCounter)) MOD UDINT#65536);
    IF NewRawCounter < LastRawCounter THEN
        RawCounterExpectedTicksLocal := ElapsedLocal / UDINT#100;
        IF (LastRawCounter < WORD#16#FFF0) OR
           (NewRawCounter > WORD#16#000F) OR
           (ElapsedLocal > UDINT#500) OR
           (RawCounterDeltaLocal > (RawCounterExpectedTicksLocal + UDINT#2)) OR
           ((RawCounterDeltaLocal + UDINT#2) < RawCounterExpectedTicksLocal) THEN
            RawCounterRollbackDetected := TRUE;
        END_IF;
    END_IF;
    LastRawCounter := NewRawCounter;
    LastRawTick := NowMs;
    IF RawCounterRollbackDetected THEN
        RawReceiptEstablished := FALSE;
        RawAgeLocal := UDINT#16#FFFFFFFF;
    ELSE
        RawReceiptEstablished := TRUE;
        RawAgeLocal := UDINT#100;
    END_IF;
ELSIF RawReceiptEstablished THEN
    ElapsedLocal := NowMs - LastRawTick;
    IF ElapsedLocal > UDINT#65434 THEN
        RawAgeLocal := UDINT#65534;
    ELSE
        RawAgeLocal := UDINT#100 + ElapsedLocal;
    END_IF;
ELSE
    RawAgeLocal := UDINT#16#FFFFFFFF;
END_IF;
IF RawAgeLocal = UDINT#16#FFFFFFFF THEN
    RawGatewayAge_ms := WORD#16#FFFF;
ELSIF RawAgeLocal > UDINT#65534 THEN
    RawGatewayAge_ms := WORD#65534;
ELSE
    RawGatewayAge_ms := UDINT_TO_WORD(RawAgeLocal);
END_IF;

(* A stale receipt, non-wrap IR58 rollback, or accepted-sequence reset
   invalidates reference authority
   once per outage/reboot episode. Preserve the confirmed enabled mask, but
   disarm, invalidate enable/reference knowledge, clear controller homing, and
   fail any active request without replaying its payload. A startup with no
   established receipt can invalidate no active owner and must not pulse STOP. *)
IF (RawCounterRollbackDetected OR AcceptedSequenceResetDetected OR
    (RawReceiptEstablished AND
     ((RawGatewayAge_ms = WORD#16#FFFF) OR (RawGatewayAge_ms >= WORD#700)))) AND
   NOT DownstreamStaleEpisode THEN
    DownstreamStaleEpisode := TRUE;
    Armed := FALSE;
    EnableKnownMask := WORD#0;
    ReferencedMask := WORD#0;
    TeachHoldRequired := TRUE;
    UAReferenceResetPulse := TRUE;
    IF OwnerActive OR ActionActive OR ControllerCommandPending OR ControllerLegacyActionPending THEN
        PriorityStopPending := TRUE;
    END_IF;
    IF ActionActive THEN
        ActionActive := FALSE;
        DispatchPending := FALSE;
        IOControllerAccepted := FALSE;
        IOAcceptedSessionId := UDINT#0;
        IOAcceptedRequestId := UDINT#0;
        IOAcceptedRawCounter := WORD#0;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#3;
        LastReason := WORD#3;
    END_IF;
ELSIF RawReceiptEstablished AND (RawGatewayAge_ms <> WORD#16#FFFF) AND
      (RawGatewayAge_ms < WORD#700) THEN
    DownstreamStaleEpisode := FALSE;
END_IF;

(* A primary command transport loss invalidates this owner's execution
   authority even if the separate telemetry connection remains fresh. The
   edge is one-shot; reconnect never replays the interrupted ticket or arms. *)
IF OwnerActive AND LastCommandTransportReady AND NOT CommandTransportReady THEN
    Armed := FALSE;
    EnabledMask := WORD#0;
    EnableKnownMask := WORD#0;
    ReferencedMask := WORD#0;
    TeachHoldRequired := TRUE;
    UAReferenceResetPulse := TRUE;
    PriorityStopPending := TRUE;
    IF ActionActive THEN
        ActionActive := FALSE;
        DispatchPending := FALSE;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#6;
        LastReason := WORD#6;
    END_IF;
END_IF;
LastCommandTransportReady := CommandTransportReady;

(* A reported controller fault always disarms this UA owner and invalidates
   only the controller-enable knowledge. Confirmed enabled/reference state is
   preserved until an operation with an exact terminal result changes it. *)
IF (ControllerFault <> WORD#0) OR (ControllerState = WORD#4) THEN
    Armed := FALSE;
    EnableKnownMask := WORD#0;
    TeachHoldRequired := TRUE;
END_IF;

(* A changed nonzero StopId is always priority and never depends on owner,
   arm, fresh feedback, or a normal command gate. *)
IF (StopId <> UDINT#0) AND (StopId <> LastStopId) THEN
    LastStopId := StopId;
    PriorityStopPending := TRUE;
    Armed := FALSE;
    (* StopId is an unacknowledged fallback. Preserve reported values and
       invalidate only enable knowledge because its outcome is uncertain. *)
    EnableKnownMask := WORD#0;
    TeachHoldRequired := TRUE;
    IF ActionActive AND ActionNeedsController AND (ActiveOperation <> WORD#7) THEN
        (* An unacknowledged StopId pulse interrupts the old ticket as unknown;
           it is never allowed to masquerade as that action's DONE. *)
        ActionActive := FALSE;
        DispatchPending := FALSE;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#6;
        LastReason := WORD#6;
    END_IF;
END_IF;
IF PriorityStopPending THEN
    PriorityStopPulse := TRUE;
    IF PayloadTagPending OR PayloadTagArmed OR PayloadTagMoveActive THEN
        PayloadTagClearRequired := TRUE;
    END_IF;
    IF PayloadTagPending THEN
        PayloadTagPending := FALSE;
        PayloadTagCommit := FALSE;
        ActionActive := FALSE;
        DispatchPending := FALSE;
        AckFirmwareCommandLocal := WORD#0;
        AckFinalSequenceLocal := WORD#0;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#6;
        LastReason := WORD#6;
    END_IF;
    PayloadTagCommit := FALSE;
    PayloadTagArmed := FALSE;
    PayloadTagMoveActive := FALSE;
    PriorityStopPending := FALSE;
END_IF;

(* Owner lease expires on the PLC's cyclic clock. Its STOP preempts even if
   the shared manual arbiter has not granted the normal command path. *)
IF OwnerActive AND ((NowMs - LastLeaseTick) > UDINT#1000) THEN
    PriorityStopPending := TRUE;
    Armed := FALSE;
    ActiveSessionId := UDINT#0;
    LastRequestId := UDINT#0;
    LastHeartbeatToken := UDINT#0;
    ActionActive := FALSE;
    DispatchPending := FALSE;
    OwnerActive := FALSE;
    (* Lease loss cannot prove that the PSoC accepted the fallback STOP. *)
    EnableKnownMask := WORD#0;
    TeachHoldRequired := TRUE;
    ResultLocal := WORD#4;
    ReasonLocal := WORD#11;
    LastReason := WORD#11;
END_IF;
IF PriorityStopPending THEN
    PriorityStopPulse := TRUE;
    IF PayloadTagPending OR PayloadTagArmed OR PayloadTagMoveActive THEN
        PayloadTagClearRequired := TRUE;
    END_IF;
    IF PayloadTagPending THEN
        PayloadTagPending := FALSE;
        PayloadTagCommit := FALSE;
        ActionActive := FALSE;
        DispatchPending := FALSE;
        AckFirmwareCommandLocal := WORD#0;
        AckFinalSequenceLocal := WORD#0;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#6;
        LastReason := WORD#6;
    END_IF;
    PayloadTagCommit := FALSE;
    PayloadTagArmed := FALSE;
    PayloadTagMoveActive := FALSE;
    PriorityStopPending := FALSE;
END_IF;

(* Heartbeats are an exact-owner, strictly increasing U32 token. Replays do
   not refresh the owner lease. *)
HeartbeatSessionLocal := SHL(WORD_TO_UDINT(HeartbeatImage[0]), 16) OR
                         WORD_TO_UDINT(HeartbeatImage[1]);
HeartbeatTokenLocal := SHL(WORD_TO_UDINT(HeartbeatImage[2]), 16) OR
                       WORD_TO_UDINT(HeartbeatImage[3]);
IF OwnerActive AND (HeartbeatSessionLocal = ActiveSessionId) AND
   (HeartbeatTokenLocal > LastHeartbeatToken) THEN
    LastHeartbeatToken := HeartbeatTokenLocal;
    LastLeaseTick := NowMs;
END_IF;

(* Keep the shared arbiter's ManualAcquire held for the entire owner session.
   UA commands are released only after the PLC controller finishes its exact
   correlated action. *)
ManualRequestPending := OwnerActive;
ControlEnabled := OwnerActive AND Armed;
IOArmed := OwnerActive AND Armed;
UAControlPermitted := OwnerActive AND ManualPermitted AND CommandTransportReady;

(* Keep the controller's one-scan command identity bound to the accepted
   bridge ticket. These values are cleared when ownership ends. *)

(* Do not accept a new request while the current ticket is unresolved. A
   competing session cannot mutate the active owner's acknowledgement. *)
IF (CommitId <> UDINT#0) AND (CommitId <> LastCommitId) THEN
    CommitBefore := CommitId;
    LastCommitId := CommitBefore;
    RequestStable := TRUE;
    FOR SnapshotIndex := 0 TO 31 DO
        RequestSnapshot[SnapshotIndex] := RequestImage[SnapshotIndex];
    END_FOR;
    CommitAfter := CommitId;
    IF CommitBefore <> CommitAfter THEN RequestStable := FALSE; END_IF;
    RequestIdLocal := SHL(WORD_TO_UDINT(RequestSnapshot[4]), 16) OR
                      WORD_TO_UDINT(RequestSnapshot[5]);
    RequestSessionLocal := SHL(WORD_TO_UDINT(RequestSnapshot[2]), 16) OR
                           WORD_TO_UDINT(RequestSnapshot[3]);
    InputValid := RequestStable AND (RequestSnapshot[0] = WORD#16#5343) AND
                  (RequestSnapshot[1] = WORD#1) AND
                  (RequestSnapshot[30] = WORD#0) AND
                  (RequestSnapshot[31] = WORD#0) AND
                  (RequestSnapshot[24] = WORD#0) AND
                  (RequestSnapshot[25] = WORD#0) AND
                  (RequestSnapshot[26] = WORD#0) AND
                  (RequestSnapshot[27] = WORD#0) AND
                  (CommitAfter = RequestIdLocal) AND
                  (CommitBefore = RequestIdLocal) AND
                  (RequestIdLocal <> UDINT#0);
    CrcLocal := UDINT#16#FFFFFFFF;
    FOR SnapshotIndex := 0 TO 27 DO
        CrcLocal := F_CRC32_FEED_WORD(CrcLocal, RequestSnapshot[SnapshotIndex]);
    END_FOR;
    CrcLocal := NOT CrcLocal;
    IF NOT InputValid THEN
        LastReason := WORD#1;
    ELSIF CrcLocal <> (SHL(WORD_TO_UDINT(RequestSnapshot[28]), 16) OR
                       WORD_TO_UDINT(RequestSnapshot[29])) THEN
        LastReason := WORD#12;
    ELSIF ActionActive AND (RequestSnapshot[6] <> WORD#7) THEN
        (* Preserve the in-flight owner's ticket until its terminal result. *)
        LastReason := WORD#4;
    ELSIF RequestSnapshot[6] = WORD#1 THEN
        IF OwnerActive OR (RequestSessionLocal = UDINT#0) OR
           (RequestSessionLocal = LastClientSessionId) THEN
            LastReason := WORD#13;
        ELSIF NOT CommandTransportReady THEN
            LastReason := WORD#6;
        ELSIF (RawGatewayAge_ms = WORD#16#FFFF) OR
              (RawGatewayAge_ms >= WORD#700) OR
              (RawInput[120] = WORD#16#FFFF) OR (RawInput[120] >= WORD#700) OR
              (RawInput[91] = WORD#16#FFFF) OR (RawInput[91] >= WORD#700) OR
              (RawInput[92] = WORD#16#FFFF) OR (RawInput[92] >= WORD#700) OR
              (RawInput[93] = WORD#16#FFFF) OR (RawInput[93] >= WORD#700) THEN
            LastReason := WORD#3;
        ELSIF (ControllerCommandPending OR ControllerLegacyActionPending OR
               ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3) AND
                NOT ((ControllerState = WORD#4) AND (ControllerFault <> WORD#0))) OR
               (((ControllerState = WORD#0) OR (ControllerState = WORD#3)) AND
                (ControllerFault <> WORD#0)) OR
               (ControllerHomePhase <> WORD#0)) THEN
            LastReason := WORD#4;
        ELSE
            ActiveSessionId := RequestSessionLocal;
            LastClientSessionId := RequestSessionLocal;
            OwnerActive := TRUE;
            Armed := FALSE;
            LastRequestId := RequestIdLocal;
            LastHeartbeatToken := UDINT#0;
            LastLeaseTick := NowMs;
            ActiveRequestId := RequestIdLocal;
            LastAcknowledgedRequestId := RequestIdLocal;
            LastAcknowledgedOperation := WORD#1;
            AckAxisMaskLocal := WORD#0;
            AckFirmwareCommandLocal := WORD#0;
            AckFinalSequenceLocal := WORD#0;
            ResultLocal := WORD#2;
            ReasonLocal := WORD#0;
            LastReason := WORD#0;
        END_IF;
    ELSIF RequestSessionLocal <> ActiveSessionId THEN
        (* An unowned or stale client is deliberately invisible to the owner's
           single-ticket response channel. *)
        LastReason := WORD#2;
    ELSIF RequestIdLocal <= LastRequestId THEN
        LastReason := WORD#13;
    ELSIF RequestSessionLocal = UDINT#0 THEN
        LastReason := WORD#2;
    ELSIF (RequestSnapshot[6] = WORD#7) AND
          (RequestSnapshot[7] <> WORD#7) AND ActionActive THEN
        (* Reject malformed STOP before it can replace or orphan the current
           ticket. The owner request ID is consumed, but the old action remains
           the sole correlated acknowledgement and no STOP is dispatched. *)
        LastRequestId := RequestIdLocal;
        LastReason := WORD#10;
    ELSE
        LastRequestId := RequestIdLocal;
        ActiveOperation := RequestSnapshot[6];
        ActiveRequestId := RequestIdLocal;
        ActiveRequestSession := RequestSessionLocal;
        ActiveAxisMask := RequestSnapshot[7];
        ActiveIOChannel := USINT#0;
        ActiveIOValue := RequestSnapshot[21];
        ActiveDOGroupMask := RequestSnapshot[22];
        IOControllerAccepted := FALSE;
        IOAcceptedSessionId := UDINT#0;
        IOAcceptedRequestId := UDINT#0;
        IOAcceptedRawCounter := WORD#0;
        TimeoutRequestLocal := SHL(WORD_TO_UDINT(RequestSnapshot[18]), 16) OR
                               WORD_TO_UDINT(RequestSnapshot[19]);
        ActiveTimeout_ms := TimeoutRequestLocal;
        IF ActiveOperation = WORD#7 THEN
            (* STOP cannot inherit a client-supplied long or malformed deadline. *)
            ActiveTimeout_ms := UDINT#5000;
        ELSIF ActiveTimeout_ms > UDINT#600000 THEN
            (* Keep every ticket deadline bounded even while rejecting a raw value. *)
            ActiveTimeout_ms := UDINT#600000;
        END_IF;
        IF (ActiveOperation <> WORD#7) AND (ActiveTimeout_ms = UDINT#0) THEN
            IF (ActiveOperation = WORD#14) OR (ActiveOperation = WORD#15) OR
               (ActiveOperation = WORD#16) THEN
                (* I/O tickets use short finite defaults when omitted. *)
                ActiveTimeout_ms := UDINT#5000;
            ELSE
                (* The controller deadline is bounded even if a client omits
                   the optional timeout; the public maximum is ten minutes. *)
                ActiveTimeout_ms := UDINT#600000;
            END_IF;
        END_IF;
        IF (ActiveOperation = WORD#17) AND
           (TimeoutRequestLocal >= UDINT#1) AND
           (TimeoutRequestLocal <= UDINT#600000) THEN
            (* OP17's request timeout is per logical stage. The complete-cycle
               deadline covers pre-HOLD, each selected config read, CMD10,
               post-HOLD, and a fixed terminal/publication margin. *)
            ActiveTimeout_ms := TimeoutRequestLocal * UDINT#3;
            IF (RequestSnapshot[7] AND WORD#1) <> WORD#0 THEN
                ActiveTimeout_ms := ActiveTimeout_ms + TimeoutRequestLocal;
            END_IF;
            IF (RequestSnapshot[7] AND WORD#2) <> WORD#0 THEN
                ActiveTimeout_ms := ActiveTimeout_ms + TimeoutRequestLocal;
            END_IF;
            IF (RequestSnapshot[7] AND WORD#4) <> WORD#0 THEN
                ActiveTimeout_ms := ActiveTimeout_ms + TimeoutRequestLocal;
            END_IF;
            ActiveTimeout_ms := ActiveTimeout_ms + UDINT#1000;
            IF ActiveTimeout_ms > UDINT#600000 THEN
                ActiveTimeout_ms := UDINT#600000;
            END_IF;
        END_IF;
        ActiveStartTick := NowMs;
        ActiveFirmwareSequence := WORD#0;
        PrecedingFirmwareSequence := ControllerSequence;
        ActiveFirmwareCommand := WORD#0;
        ActiveFirmwareAxisMask := WORD#0;
        ActionNeedsController := FALSE;
        ActionNeedsIOFeedback := FALSE;
        ResultLocal := WORD#3;
        ReasonLocal := WORD#0;
        LastAcknowledgedRequestId := RequestIdLocal;
        LastAcknowledgedOperation := ActiveOperation;
        ExpectedFirmwareCommandLocal := WORD#0;
        CASE ActiveOperation OF
            WORD#5: ExpectedFirmwareCommandLocal := WORD#2;
            WORD#6: ExpectedFirmwareCommandLocal := WORD#3;
            WORD#7: ExpectedFirmwareCommandLocal := WORD#4;
            WORD#8: ExpectedFirmwareCommandLocal := WORD#7;
            WORD#9: ExpectedFirmwareCommandLocal := WORD#1;
            WORD#10: ExpectedFirmwareCommandLocal := WORD#6;
            WORD#11: ExpectedFirmwareCommandLocal := WORD#10;
            WORD#12: ExpectedFirmwareCommandLocal := WORD#8;
            WORD#13: ExpectedFirmwareCommandLocal := WORD#1;
            WORD#17: ExpectedFirmwareCommandLocal := WORD#2;
        END_CASE;
        ExpectedAckMaskLocal := ActiveAxisMask;
        IF (ActiveOperation = WORD#9) AND (ActiveAxisMask = WORD#1) AND
           ControllerJ1JogCouples THEN
            ExpectedAckMaskLocal := WORD#3;
        END_IF;
        AckAxisMaskLocal := ExpectedAckMaskLocal;
        AckFirmwareCommandLocal := ExpectedFirmwareCommandLocal;
        AckFinalSequenceLocal := WORD#0;
        HomeConfigAxisLocal := WORD#16#FFFF;
        HomeConfigSequenceLocal := WORD#0;

        FeedbackMaskLocal := ActiveAxisMask;
        RequiresPositionFeedback := (ActiveOperation = WORD#3) OR
                                    (ActiveOperation = WORD#7) OR
                                    (ActiveOperation = WORD#9) OR
                                    (ActiveOperation = WORD#10) OR
                                    (ActiveOperation = WORD#11) OR
                                    (ActiveOperation = WORD#13) OR
                                    (ActiveOperation = WORD#17);
        IF (ActiveOperation = WORD#3) OR (ActiveOperation = WORD#8) OR
           (ActiveOperation = WORD#17) THEN
            (* OP17 pre-HOLD requires all axes fresh; its terminal
               feedback mask is narrowed to the requested axes. *)
            FeedbackMaskLocal := WORD#7;
        ELSIF (ActiveOperation = WORD#12) THEN
            IF RequestSnapshot[23] <= WORD#2 THEN
                FeedbackMaskLocal := SHL(WORD#1, WORD_TO_INT(RequestSnapshot[23]));
            ELSE
                FeedbackMaskLocal := WORD#0;
            END_IF;
        ELSIF (ActiveOperation = WORD#9) AND (ActiveAxisMask = WORD#1) AND
              ControllerJ1JogCouples THEN
            FeedbackMaskLocal := WORD#3;
        END_IF;
        FeedbackReadyLocal := (RawGatewayAge_ms <> WORD#16#FFFF) AND
                              (RawGatewayAge_ms < WORD#700);
        FOR AxisIndex := 0 TO 2 DO
            IF (FeedbackMaskLocal AND SHL(WORD#1, AxisIndex)) <> WORD#0 THEN
                IF (RawInput[91 + AxisIndex] = WORD#16#FFFF) OR
                   (RawInput[91 + AxisIndex] >= WORD#700) THEN
                    FeedbackReadyLocal := FALSE;
                END_IF;
            END_IF;
        END_FOR;
        IF RequiresPositionFeedback AND
           ((RawInput[120] = WORD#16#FFFF) OR (RawInput[120] >= WORD#700)) THEN
            FeedbackReadyLocal := FALSE;
        END_IF;

        IF ActiveOperation = WORD#7 THEN
            (* Authenticated STOP is allowed to supersede an active ticket,
               regardless of arm/busy state.  Its request identity becomes
               the sole published acknowledgement until the exact PSoC STOP
               sequence reaches terminal DONE. *)
            IF PayloadTagPending OR PayloadTagArmed OR PayloadTagMoveActive THEN
                PayloadTagClearRequired := TRUE;
            END_IF;
            PayloadTagPending := FALSE;
            PayloadTagCommit := FALSE;
            PayloadTagArmed := FALSE;
            PayloadTagMoveActive := FALSE;
            IF (RequestSnapshot[7] <> WORD#7) OR
               ((RequestSnapshot[7] AND WORD#16#FFF8) <> WORD#0) THEN
                ActionActive := FALSE;
                DispatchPending := FALSE;
                ResultLocal := WORD#3;
                ReasonLocal := WORD#10;
                LastReason := WORD#10;
            ELSE
                Armed := FALSE;
                TeachHoldRequired := TRUE;
                ActionActive := TRUE;
                ActionNeedsController := TRUE;
                ActionNeedsIOFeedback := FALSE;
                ResultLocal := WORD#1;
                DispatchPending := TRUE;
            END_IF;
        ELSIF ActiveOperation = WORD#2 THEN
            IF (ControllerCommandPending OR
                ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR
                (ControllerFault <> WORD#0)) THEN
                ResultLocal := WORD#3; ReasonLocal := WORD#4;
            ELSE
                Armed := FALSE;
                OwnerActive := FALSE;
                ActiveSessionId := UDINT#0;
                LastHeartbeatToken := UDINT#0;
                EnabledMask := WORD#0;
                EnableKnownMask := WORD#0;
                ReferencedMask := WORD#0;
                TeachHoldRequired := TRUE;
                ResultLocal := WORD#2;
            END_IF;
        ELSIF ActiveOperation = WORD#3 THEN
            IF NOT CommandTransportReady THEN
                ReasonLocal := WORD#6;
            ELSIF (RawGatewayAge_ms = WORD#16#FFFF) OR
               (RawGatewayAge_ms >= WORD#700) OR NOT FeedbackReadyLocal THEN
                ReasonLocal := WORD#3;
            ELSIF (ControllerFault <> WORD#0) OR
                  ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR
                  ((ControllerOnlineMask AND WORD#16#0007) <> WORD#16#0007) THEN
                ReasonLocal := WORD#6;
            ELSE
                Armed := TRUE;
                ResultLocal := WORD#2;
            END_IF;
        ELSIF ActiveOperation = WORD#4 THEN
            IF ControllerCommandPending OR
               ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) THEN
                ReasonLocal := WORD#4;
            ELSE
                Armed := FALSE;
                IOArmed := FALSE;
                ResultLocal := WORD#2;
            END_IF;
        ELSIF NOT CommandTransportReady THEN
            ReasonLocal := WORD#6;
        ELSIF ActiveOperation = WORD#18 THEN
            (* OP18 is metadata only. Request words 8..19 are the exact tag;
               the wire revision always comes from retained HR129 readback. *)
            PayloadTagRequestValid :=
                (RequestSnapshot[7] = WORD#0) AND
                (RequestSnapshot[8] = WORD#1) AND
                (RequestSnapshot[16] = WORD#0) AND
                (RequestSnapshot[17] = WORD#0) AND
                (RequestSnapshot[18] = WORD#0) AND
                (RequestSnapshot[19] = WORD#0) AND
                (RequestSnapshot[20] = WORD#0) AND
                (RequestSnapshot[21] = WORD#0) AND
                (RequestSnapshot[22] = WORD#0) AND
                (RequestSnapshot[23] = WORD#0) AND
                (RequestSnapshot[24] = WORD#0) AND
                (RequestSnapshot[25] = WORD#0) AND
                (RequestSnapshot[26] = WORD#0) AND
                (RequestSnapshot[27] = WORD#0);
            PayloadTagIsClear :=
                (RequestSnapshot[14] = WORD#0) AND
                (RequestSnapshot[15] = WORD#0) AND
                (RequestSnapshot[10] = WORD#0) AND
                (RequestSnapshot[11] = WORD#0) AND
                (RequestSnapshot[12] = WORD#0) AND
                (RequestSnapshot[13] = WORD#0);
            IF NOT PayloadTagIsClear THEN
                PayloadTagRequestValid := PayloadTagRequestValid AND
                    (RequestSnapshot[14] = WORD#1) AND
                    (RequestSnapshot[15] = WORD#6) AND
                    ((RequestSnapshot[10] <> WORD#0) OR
                     (RequestSnapshot[11] <> WORD#0)) AND
                    ((RequestSnapshot[12] <> WORD#0) OR
                     (RequestSnapshot[13] <> WORD#0));
            END_IF;
            IF NOT PayloadTagRequestValid THEN
                ReasonLocal := WORD#10;
            ELSIF (RawInput[81] AND WORD#16#0100) = WORD#0 THEN
                ReasonLocal := WORD#6;
            ELSIF PayloadTagReadback[0] <> WORD#1 THEN
                ReasonLocal := WORD#6;
            ELSIF (RawGatewayAge_ms = WORD#16#FFFF) OR
                  (RawGatewayAge_ms >= WORD#700) THEN
                ReasonLocal := WORD#3;
            ELSIF PriorityStopPulse OR PriorityStopPending THEN
                ReasonLocal := WORD#6;
            ELSIF ControllerCommandPending OR ControllerLegacyActionPending OR
                  (ControllerHomePhase <> WORD#0) OR
                  ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3) AND
                   NOT (PayloadTagIsClear AND (ControllerState = WORD#4))) THEN
                ReasonLocal := WORD#4;
            ELSIF NOT PayloadTagIsClear AND
                  (PayloadTagClearRequired OR PayloadTagArmed OR NOT Armed OR
                   ((NOT PayloadTagConsumed OR NOT PayloadTagReadbackMatches) AND
                    (PayloadTagReadback[6] = WORD#1) AND
                    ((PayloadTagReadback[7] AND WORD#2) <> WORD#0))) THEN
                ReasonLocal := WORD#5;
            ELSE
                IF PayloadTagReadback[1] = WORD#16#FFFF THEN
                    PayloadTagNextRevision := WORD#1;
                ELSE
                    PayloadTagNextRevision := PayloadTagReadback[1] + WORD#1;
                    IF PayloadTagNextRevision = WORD#0 THEN
                        PayloadTagNextRevision := WORD#1;
                    END_IF;
                END_IF;
                FOR PayloadTagIndex := 0 TO 11 DO
                    PayloadTagWords[PayloadTagIndex] := RequestSnapshot[8 + PayloadTagIndex];
                END_FOR;
                PayloadTagWords[1] := PayloadTagNextRevision;
                PayloadTagCommit := TRUE;
                PayloadTagPending := TRUE;
                PayloadTagConsumed := FALSE;
                PayloadTagStartTick := NowMs;
                (* Tag words 18..19 are reserved; use a fixed bounded deadline. *)
                ActiveTimeout_ms := UDINT#5000;
                ActionActive := TRUE;
                ActionNeedsController := FALSE;
                ActionNeedsIOFeedback := FALSE;
                ResultLocal := WORD#1;
                AckAxisMaskLocal := WORD#0;
                AckFirmwareCommandLocal := WORD#0;
                AckFinalSequenceLocal := WORD#0;
            END_IF;
        ELSIF ActiveOperation = WORD#8 THEN
            (* Fault reset is deliberately available while disarmed and while
               the coordinator reports FAULT, but never over a live mailbox or
               unfinished Home transaction. *)
            IF RequestSnapshot[7] <> WORD#7 THEN
                ReasonLocal := WORD#10;
            ELSIF Armed THEN
                ReasonLocal := WORD#4;
            ELSIF TimeoutRequestLocal > UDINT#600000 THEN
                ReasonLocal := WORD#10;
            ELSIF NOT FeedbackReadyLocal THEN
                ReasonLocal := WORD#3;
            ELSIF ControllerCommandPending OR (ControllerHomePhase <> WORD#0) THEN
                ReasonLocal := WORD#4;
            ELSE
                DispatchPending := TRUE;
                ActionActive := TRUE;
                ActionNeedsController := TRUE;
                ActionNeedsIOFeedback := FALSE;
                ResultLocal := WORD#1;
            END_IF;
        ELSIF ActiveOperation = WORD#12 THEN
            (* Reading retained Home Config is non-actuating and does not need
               ARM, but it still requires a fresh selected-axis status sample. *)
            IF TimeoutRequestLocal > UDINT#600000 THEN
                ReasonLocal := WORD#10;
            ELSIF RequestSnapshot[23] > WORD#2 THEN
                ReasonLocal := WORD#10;
            ELSIF ActiveAxisMask <> SHL(WORD#1, WORD_TO_INT(RequestSnapshot[23])) THEN
                ReasonLocal := WORD#10;
            ELSIF NOT FeedbackReadyLocal THEN
                ReasonLocal := WORD#3;
            ELSIF ControllerCommandPending OR (ControllerHomePhase <> WORD#0) OR
                  ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) THEN
                ReasonLocal := WORD#4;
            ELSE
                DispatchPending := TRUE;
                ActionActive := TRUE;
                ActionNeedsController := TRUE;
                ActionNeedsIOFeedback := FALSE;
                ResultLocal := WORD#1;
            END_IF;
        ELSIF PayloadTagClearRequired AND
              ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
               (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
               (ActiveOperation = WORD#17)) THEN
            (* A possibly unconsumed tag must be explicitly cleared first. *)
            ReasonLocal := WORD#6;
        ELSIF PayloadTagArmed AND (ActiveOperation = WORD#13) AND
              (ActiveAxisMask = WORD#4) AND
              ((ControllerAcceptedSequence <> PayloadTagArmSequence) OR
               NOT PayloadTagReadbackMatches) THEN
            (* Recheck tag echo and baseline sequence before dispatching OP13. *)
            PayloadTagClearRequired := TRUE;
            PayloadTagArmed := FALSE;
            ReasonLocal := WORD#6;
        ELSIF NOT PayloadTagArmed AND
              (PayloadTagReadback[0] = WORD#1) AND
              (PayloadTagReadback[6] = WORD#1) AND
              ((PayloadTagReadback[7] AND WORD#2) <> WORD#0) AND
              ((NOT PayloadTagConsumed) OR NOT PayloadTagReadbackMatches) AND
              ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
               (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
               (ActiveOperation = WORD#17)) THEN
            (* Readback positively identifies a foreign/orphan inference arm. *)
            ReasonLocal := WORD#6;
        ELSIF PayloadTagArmed AND
              ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
               (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
               (ActiveOperation = WORD#17)) AND
              NOT ((ActiveOperation = WORD#13) AND (ActiveAxisMask = WORD#4)) THEN
            (* Only the separately correlated J3 MoveJ can consume this tag. *)
            ReasonLocal := WORD#4;
        ELSIF NOT Armed THEN
            ReasonLocal := WORD#5;
        ELSIF (RawGatewayAge_ms = WORD#16#FFFF) OR
              (RawGatewayAge_ms >= WORD#700) THEN
            ReasonLocal := WORD#3;
        ELSIF (ActiveOperation < WORD#5) OR (ActiveOperation > WORD#18) THEN
            ReasonLocal := WORD#9;
        ELSIF ((ActiveOperation = WORD#5) OR (ActiveOperation = WORD#6)) AND
              (TimeoutRequestLocal > UDINT#600000) THEN
            ReasonLocal := WORD#10;
        ELSIF ((ControllerState <> WORD#0) AND (ControllerState <> WORD#3)) OR
              ControllerCommandPending OR ControllerLegacyActionPending OR
              (ControllerHomePhase <> WORD#0) THEN
            ReasonLocal := WORD#4;
        ELSIF (ControllerFault <> WORD#0) THEN
            ReasonLocal := WORD#8;
        ELSIF ((ActiveOperation = WORD#5) OR (ActiveOperation = WORD#6) OR
               (ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
               (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
               (ActiveOperation = WORD#17)) AND
              ((RequestSnapshot[7] = WORD#0) OR
               ((RequestSnapshot[7] AND WORD#16#FFF8) <> WORD#0)) THEN
            ReasonLocal := WORD#10;
        ELSIF ((ActiveOperation = WORD#5) OR (ActiveOperation = WORD#6) OR
               (ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
               (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
               (ActiveOperation = WORD#17)) AND
              NOT FeedbackReadyLocal THEN
            ReasonLocal := WORD#3;
        ELSIF ((ActiveOperation = WORD#5) OR (ActiveOperation = WORD#6)) AND
              (ActiveAxisMask = WORD#0) THEN
            ReasonLocal := WORD#10;
        ELSIF ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#11) OR
               (ActiveOperation = WORD#13)) AND
              TeachHoldRequired THEN
            ReasonLocal := WORD#5;
        ELSIF (ActiveOperation = WORD#9) AND
              ((ActiveAxisMask <> WORD#1) AND (ActiveAxisMask <> WORD#2) AND
               (ActiveAxisMask <> WORD#4)) THEN
            ReasonLocal := WORD#10;
        ELSIF (ActiveOperation = WORD#9) AND
              ((RequestSnapshot[17] = WORD#0) OR (RequestSnapshot[17] > WORD#255)) THEN
            ReasonLocal := WORD#10;
        ELSIF ((ActiveOperation = WORD#10) OR (ActiveOperation = WORD#11) OR
               (ActiveOperation = WORD#13) OR (ActiveOperation = WORD#17)) AND
              (ActiveAxisMask = WORD#0) THEN
            ReasonLocal := WORD#10;
        ELSIF (ActiveOperation = WORD#9) AND
              (ActiveTimeout_ms <> UDINT#0) AND
              (ActiveTimeout_ms > UDINT#600000) THEN
            ReasonLocal := WORD#10;
        ELSIF ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
               (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
               (ActiveOperation = WORD#17)) AND
              ((TimeoutRequestLocal = UDINT#0) OR
               (TimeoutRequestLocal > UDINT#600000) OR
               (RequestSnapshot[17] = WORD#0) OR
               (RequestSnapshot[17] > WORD#255)) THEN
            ReasonLocal := WORD#10;
        ELSIF (ActiveOperation = WORD#12) AND
              (RequestSnapshot[23] > WORD#2) THEN
            ReasonLocal := WORD#10;
        ELSIF (ActiveOperation = WORD#14) AND
              ((RequestSnapshot[20] > WORD#15) OR (ActiveIOValue > WORD#1)) THEN
            ReasonLocal := WORD#10;
        ELSIF (ActiveOperation = WORD#15) AND
              ((RequestSnapshot[20] > WORD#3) OR
               (((RequestSnapshot[20] < WORD#2) AND (ActiveIOValue > WORD#10000))) OR
               ((RequestSnapshot[20] >= WORD#2) AND
                ((ActiveIOValue < WORD#4000) OR (ActiveIOValue > WORD#20000)))) THEN
            ReasonLocal := WORD#10;
        ELSIF (ActiveOperation = WORD#16) AND
              ((ActiveDOGroupMask = WORD#0) OR
               ((ActiveDOGroupMask AND DamagedChannelMask) <> WORD#0) OR
               (ActiveIOValue > WORD#1) OR
               ((TimeoutRequestLocal <> UDINT#0) AND
                (TimeoutRequestLocal > UDINT#600000))) THEN
            ReasonLocal := WORD#10;
        ELSIF ((ActiveOperation = WORD#14) OR (ActiveOperation = WORD#15)) AND
              ((TimeoutRequestLocal <> UDINT#0) AND
               (TimeoutRequestLocal > UDINT#600000)) THEN
            ReasonLocal := WORD#10;
        ELSE
            IF (ActiveOperation = WORD#17) AND
               ((ControllerOnlineMask AND WORD#7) <> WORD#7) THEN
                ReasonLocal := WORD#6;
            ELSIF ((ActiveOperation = WORD#5) OR (ActiveOperation = WORD#6) OR
                (ActiveOperation = WORD#9) OR (ActiveOperation = WORD#10) OR
                (ActiveOperation = WORD#11) OR (ActiveOperation = WORD#13) OR
                (ActiveOperation = WORD#17)) AND
               ((ControllerOnlineMask AND ActiveAxisMask) <> ActiveAxisMask) THEN
                ReasonLocal := WORD#6;
            ELSIF (ActiveOperation = WORD#9) AND (ActiveAxisMask = WORD#1) AND
                  ControllerJ1JogCouples AND
                  (((ControllerOnlineMask AND WORD#3) <> WORD#3) OR
                   ((EnableKnownMask AND WORD#3) <> WORD#3)) THEN
                ReasonLocal := WORD#6;
            ELSIF (ActiveOperation = WORD#9) AND (ActiveAxisMask = WORD#1) AND
                  ControllerJ1JogCouples AND ((EnabledMask AND WORD#3) <> WORD#3) THEN
                ReasonLocal := WORD#5;
            ELSIF ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#13)) AND
                  ((EnableKnownMask AND ActiveAxisMask) <> ActiveAxisMask) THEN
                ReasonLocal := WORD#6;
            ELSIF ((ActiveOperation = WORD#9) OR (ActiveOperation = WORD#13)) AND
                  ((EnabledMask AND ActiveAxisMask) <> ActiveAxisMask) THEN
                ReasonLocal := WORD#5;
            ELSIF ((ActiveOperation = WORD#14) OR (ActiveOperation = WORD#16)) AND
                  ((RawInput[81] AND WORD#1) <> WORD#0) THEN
                ReasonLocal := WORD#6;
            ELSE
                IOReady := TRUE;
                IF (ActiveOperation = WORD#14) OR (ActiveOperation = WORD#16) THEN
                    IOReady := (RequestSnapshot[20] <= WORD#15) AND
                               ((ActiveOperation = WORD#16) OR
                                ((SHL(WORD#1, WORD_TO_INT(RequestSnapshot[20])) AND
                                  DamagedChannelMask) = WORD#0));
                    (* IR81 bit 7 is LAN relay transport readiness only; it does not
   confirm the physical output state. Keep IR80 map-v7 validation. *)
IOReady := IOReady AND ((RawInput[81] AND WORD#16#0080) <> WORD#0) AND
                               ((RawInput[80] = WORD#7) OR (RawInput[80] = WORD#8));
                    IF ActiveOperation = WORD#16 THEN
                        (* Masked group writes require the PSoC's explicit
                           IR81 bit 6 capability plus the separate IR81 bit 7 transport-ready indication. *)
                        IOReady := IOReady AND
                                   ((RawInput[81] AND WORD#16#0040) <> WORD#0);
                    END_IF;
                ELSIF ActiveOperation = WORD#15 THEN
                    IOReady := ((RawInput[79] AND WORD#4) <> WORD#0) AND
                               ((RawInput[80] = WORD#7) OR (RawInput[80] = WORD#8));
                END_IF;
                IF NOT IOReady THEN
                    ReasonLocal := WORD#6;
                ELSE
                    DispatchPending := TRUE;
                    ActionActive := TRUE;
                    ResultLocal := WORD#1;
                    ActionNeedsController := ActiveOperation <> WORD#14 AND
                                             ActiveOperation <> WORD#15 AND
                                             ActiveOperation <> WORD#16;
                    ActionNeedsIOFeedback := (ActiveOperation = WORD#14) OR
                                              (ActiveOperation = WORD#15) OR
                                              (ActiveOperation = WORD#16);
                    PayloadTagMoveActive :=
                        (ActiveOperation = WORD#13) AND PayloadTagArmed;
                    IF (ActiveOperation = WORD#5) OR (ActiveOperation = WORD#6) THEN
                        EnableKnownMask := EnableKnownMask AND NOT ActiveAxisMask;
                        EnabledMask := EnabledMask AND NOT ActiveAxisMask;
                        IF ActiveOperation = WORD#6 THEN TeachHoldRequired := TRUE; END_IF;
                    END_IF;
                    IF ActiveOperation = WORD#11 THEN
                        EnableKnownMask := EnableKnownMask AND NOT ActiveAxisMask;
                        EnabledMask := EnabledMask AND NOT ActiveAxisMask;
                        ReferencedMask := ReferencedMask AND NOT ActiveAxisMask;
                    ELSIF ActiveOperation = WORD#17 THEN
                        (* The all-axis pre-HOLD may change enable state;
                           discard knowledge until final CMD2 confirmation. *)
                        EnableKnownMask := WORD#0;
                        ReferencedMask := ReferencedMask AND NOT ActiveAxisMask;
                        TeachHoldRequired := TRUE;
                    END_IF;
                END_IF;
            END_IF;
        END_IF;
        IF (ResultLocal = WORD#3) THEN
            ReasonLocal := ReasonLocal;
            LastReason := ReasonLocal;
            LastAcknowledgedRequestId := RequestIdLocal;
            LastAcknowledgedOperation := ActiveOperation;
        ELSIF NOT ActionActive THEN
            LastReason := WORD#0;
            LastAcknowledgedRequestId := RequestIdLocal;
            LastAcknowledgedOperation := ActiveOperation;
        END_IF;
        IF ActionActive THEN
            ActiveStartTick := NowMs;
            ActiveFirmwareSequence := WORD#0;
            ActiveFirmwareCommand := WORD#0;
            ActiveFirmwareAxisMask := WORD#0;
            AckAxisMaskLocal := ExpectedAckMaskLocal;
            AckFirmwareCommandLocal := ExpectedFirmwareCommandLocal;
            AckFinalSequenceLocal := WORD#0;
            HomeConfigAxisLocal := WORD#16#FFFF;
            HomeConfigSequenceLocal := WORD#0;
        END_IF;
    END_IF;
END_IF;

(* Translate only a previously validated, owned request after the shared
   ManualPermitted arbiter grant. No Cartesian adapter is involved. *)
IF DispatchPending AND ((ActiveOperation = WORD#7) OR
    (CommandTransportReady AND ManualPermitted)) THEN
    UAOperation := ActiveOperation;
    UAAxisMask := ActiveAxisMask;
    UATargetCounts[0] := DWORD_TO_DINT(
        SHL(WORD_TO_DWORD(RequestSnapshot[8]), 16) OR WORD_TO_DWORD(RequestSnapshot[9]));
    UATargetCounts[1] := DWORD_TO_DINT(
        SHL(WORD_TO_DWORD(RequestSnapshot[10]), 16) OR WORD_TO_DWORD(RequestSnapshot[11]));
    UATargetCounts[2] := DWORD_TO_DINT(
        SHL(WORD_TO_DWORD(RequestSnapshot[12]), 16) OR WORD_TO_DWORD(RequestSnapshot[13]));
    UAAxisSpeed_RPM[0] := WORD_TO_UINT(RequestSnapshot[14]);
    UAAxisSpeed_RPM[1] := WORD_TO_UINT(RequestSnapshot[15]);
    UAAxisSpeed_RPM[2] := WORD_TO_UINT(RequestSnapshot[16]);
    UAAcceleration := WORD_TO_UINT(RequestSnapshot[17]);
    IF ActiveOperation = WORD#17 THEN
        (* Preserve the per-stage request timeout inside the controller. *)
        UATimeout_ms := TimeoutRequestLocal;
    ELSE
        UATimeout_ms := ActiveTimeout_ms;
    END_IF;
    UAIOChannel := WORD_TO_USINT(RequestSnapshot[20]);
    ActiveIOChannel := UAIOChannel;
    UAIOValue := RequestSnapshot[21];
    UADOGroupMask := RequestSnapshot[22];
    UAHomeConfigAxis := WORD_TO_USINT(RequestSnapshot[23]);
    UARequestPulse := TRUE;
    DispatchPending := FALSE;
    IF ActiveOperation = WORD#7 THEN
        PriorityStopPulse := TRUE;
    END_IF;
END_IF;

(* Assigned after commit processing so the controller call later in this PLC
   scan receives the exact newly accepted owner/ticket identity. *)
UASessionId := ActiveSessionId;
UARequestId := ActiveRequestId;

(* Correlate only this owner's exact request and the controller's final
   firmware command. Intermediate HOME config/speed phases remain accepted;
   only final HOME/HOME+OFFSET DONE can complete those actions. *)
IF ActionActive AND ActionNeedsController AND (ActiveOperation <> WORD#7) AND
   (ControllerActiveCommand = WORD#4) AND
   (ControllerSequence <> WORD#0) AND
   (ControllerSequence <> PrecedingFirmwareSequence) AND
   (ControllerAcceptedSequence = ControllerSequence) THEN
    (* A new, nonmatching firmware STOP sequence supersedes this action.
       Its STOP completion is not the old action's correlated completion. *)
    ActionActive := FALSE;
    DispatchPending := FALSE;
    Armed := FALSE;
    EnableKnownMask := WORD#0;
    TeachHoldRequired := TRUE;
    ResultLocal := WORD#4;
    ReasonLocal := WORD#6;
    LastReason := WORD#6;
END_IF;

IF ActionActive AND ActionNeedsController AND
   (ControllerUASessionId = ActiveRequestSession) AND
   (ControllerUARequestId = ActiveRequestId) THEN
    ActionIdentityMatches :=
        (ControllerUAAckFinalSequence <> WORD#0) AND
        (ControllerUAAckFinalSequence <> PrecedingFirmwareSequence) AND
        (ControllerUAAckFirmwareCommand = ExpectedFirmwareCommandLocal) AND
        (ControllerUAAckAxisMask = ExpectedAckMaskLocal) AND
        (ControllerSequence = ControllerUAAckFinalSequence) AND
        (ControllerAcceptedSequence = ControllerUAAckFinalSequence) AND
        (ControllerActiveCommand = ExpectedFirmwareCommandLocal);
    IF ControllerUAAckFinalSequence <> WORD#0 THEN
        ActiveFirmwareSequence := ControllerUAAckFinalSequence;
        ActiveFirmwareCommand := ControllerUAAckFirmwareCommand;
        ActiveFirmwareAxisMask := ControllerUAAckAxisMask;
        AckAxisMaskLocal := ControllerUAAckAxisMask;
        AckFirmwareCommandLocal := ControllerUAAckFirmwareCommand;
        AckFinalSequenceLocal := ControllerUAAckFinalSequence;
    END_IF;
    IF ControllerUAActionState = WORD#3 THEN
        ActionActive := FALSE;
        IF ActiveOperation = WORD#7 THEN EnableKnownMask := WORD#0; END_IF;
        IF ActiveOperation = WORD#17 THEN
            Armed := FALSE;
            EnableKnownMask := WORD#0;
            TeachHoldRequired := TRUE;
        END_IF;
        ResultLocal := WORD#3;
        ReasonLocal := ControllerUAActionReason;
        LastReason := ControllerUAActionReason;
    ELSIF ControllerUAActionState = WORD#4 THEN
        ActionActive := FALSE;
        Armed := FALSE;
        EnableKnownMask := WORD#0;
        TeachHoldRequired := TRUE;
        ResultLocal := WORD#4;
        ReasonLocal := ControllerUAActionReason;
        LastReason := ControllerUAActionReason;
    ELSE
        IF (ControllerUAActionState = WORD#2) THEN
            (* Terminal completion requires current feedback for the action's
               selected axes and position age only when that operation uses it. *)
            IF ActiveOperation = WORD#17 THEN
                FeedbackMaskLocal := ActiveAxisMask;
            END_IF;
            FeedbackReadyLocal := (RawGatewayAge_ms <> WORD#16#FFFF) AND
                                  (RawGatewayAge_ms < WORD#700);
            FOR AxisIndex := 0 TO 2 DO
                IF (FeedbackMaskLocal AND SHL(WORD#1, AxisIndex)) <> WORD#0 THEN
                    IF (RawInput[91 + AxisIndex] = WORD#16#FFFF) OR
                       (RawInput[91 + AxisIndex] >= WORD#700) THEN
                        FeedbackReadyLocal := FALSE;
                    END_IF;
                END_IF;
            END_FOR;
            IF RequiresPositionFeedback AND
               ((RawInput[120] = WORD#16#FFFF) OR (RawInput[120] >= WORD#700)) THEN
                FeedbackReadyLocal := FALSE;
            END_IF;
            IF ActionIdentityMatches AND FeedbackReadyLocal THEN
                ActionActive := FALSE;
                ResultLocal := WORD#2;
                ReasonLocal := WORD#0;
                LastReason := WORD#0;
                IF (ActiveOperation = WORD#13) AND PayloadTagMoveActive THEN
                    PayloadTagArmed := FALSE;
                    PayloadTagMoveActive := FALSE;
                    PayloadTagConsumed := TRUE;
                END_IF;
                IF ActiveOperation = WORD#5 THEN
                    EnabledMask := EnabledMask OR ActiveAxisMask;
                    EnableKnownMask := EnableKnownMask OR ActiveAxisMask;
                    IF ActiveAxisMask = WORD#7 THEN TeachHoldRequired := FALSE; END_IF;
                ELSIF ActiveOperation = WORD#6 THEN
                    EnabledMask := EnabledMask AND NOT ActiveAxisMask;
                    EnableKnownMask := EnableKnownMask OR ActiveAxisMask;
                    TeachHoldRequired := TRUE;
                ELSIF ActiveOperation = WORD#10 THEN
                    ReferencedMask := ReferencedMask AND NOT ActiveAxisMask;
                    TeachHoldRequired := TRUE;
                ELSIF ActiveOperation = WORD#11 THEN
                    ReferencedMask := ReferencedMask OR ActiveAxisMask;
                ELSIF ActiveOperation = WORD#17 THEN
                    (* Pre-HOLD covers every axis; post-HOLD covers the
                       request mask. Only final CMD2 proves this state. *)
                    EnabledMask := WORD#7;
                    EnableKnownMask := WORD#7;
                    ReferencedMask := ReferencedMask OR ActiveAxisMask;
                    TeachHoldRequired := FALSE;
                ELSIF ActiveOperation = WORD#8 THEN
                    Armed := FALSE;
                    EnabledMask := WORD#0;
                    EnableKnownMask := WORD#0;
                    ReferencedMask := WORD#0;
                    TeachHoldRequired := TRUE;
                ELSIF ActiveOperation = WORD#7 THEN
                    (* STOP proves motion stopped, not that drives were
                       disabled or that their references were lost. *)
                    TeachHoldRequired := TRUE;
                END_IF;
                IF ActiveOperation = WORD#12 THEN
                    HomeConfigAxisLocal := ControllerUAHomeConfigAxis;
                    HomeConfigSequenceLocal := ControllerUAHomeConfigSequence;
                END_IF;
            ELSE
                ActionActive := FALSE;
                Armed := FALSE;
                EnableKnownMask := WORD#0;
                TeachHoldRequired := TRUE;
                PriorityStopPending := TRUE;
                ResultLocal := WORD#4;
                ReasonLocal := WORD#6;
                LastReason := WORD#6;
            END_IF;
        END_IF;
    END_IF;
END_IF;

(* Release/lease expiry must not leave stale identifiers on the typed bridge
   pins, even when the previously published Frame still contains its result. *)
IF NOT OwnerActive THEN
    UASessionId := UDINT#0;
    UARequestId := UDINT#0;
END_IF;

(* The output register 5 is the commanded DO mirror. IR48..55 is the PSoC's
   AO_APPLIED image: command accepted after DAC I2C acknowledgement, not a
   claim that field voltage/current has been measured. *)
IF ActionActive AND ActionNeedsIOFeedback THEN
    ActionFeedbackMatches := FALSE;
    IF (ControllerUASessionId = ActiveRequestSession) AND
       (ControllerUARequestId = ActiveRequestId) AND
       (((((ActiveOperation = WORD#14) OR (ActiveOperation = WORD#16)) AND
          ControllerDOWriteAccepted) OR
         ((ActiveOperation = WORD#15) AND ControllerAOWriteAccepted))) AND
       (NOT IOControllerAccepted OR
        (IOAcceptedSessionId <> ActiveRequestSession) OR
        (IOAcceptedRequestId <> ActiveRequestId)) THEN
        IOControllerAccepted := TRUE;
        IOAcceptedSessionId := ActiveRequestSession;
        IOAcceptedRequestId := ActiveRequestId;
        IOAcceptedRawCounter := NewRawCounter;
    END_IF;
    IF (ControllerUASessionId = ActiveRequestSession) AND
       (ControllerUARequestId = ActiveRequestId) AND
       IOControllerAccepted AND
       (IOAcceptedSessionId = ActiveRequestSession) AND
       (IOAcceptedRequestId = ActiveRequestId) AND
       (NewRawCounter <> IOAcceptedRawCounter) AND
       (RawGatewayAge_ms <> WORD#16#FFFF) AND (RawGatewayAge_ms < WORD#700) THEN
        IF (ActiveOperation = WORD#14) OR (ActiveOperation = WORD#16) THEN
            IF ActiveOperation = WORD#14 THEN
                SelectedBit := SHL(WORD#1, WORD_TO_INT(ActiveIOChannel));
                ActionFeedbackMatches :=
                    (((RawInput[5] AND SelectedBit) <> WORD#0) =
                     (ActiveIOValue = WORD#1));
            ELSE
                ActionFeedbackMatches :=
                    ((RawInput[5] AND ActiveDOGroupMask) =
                     (ActiveIOValue * ActiveDOGroupMask));
            END_IF;
        ELSIF ActiveOperation = WORD#15 THEN
            AxisIndex := USINT_TO_INT(ActiveIOChannel);
            ExpectedFeedback := WORD_TO_UDINT(ActiveIOValue);
            ActualFeedback := SHL(WORD_TO_UDINT(RawInput[48 + AxisIndex * 2]), 16) OR
                              WORD_TO_UDINT(RawInput[49 + AxisIndex * 2]);
            ActionFeedbackMatches := ActualFeedback = ExpectedFeedback;
        END_IF;
    END_IF;
    IF ActionFeedbackMatches THEN
        ActionActive := FALSE;
        ResultLocal := WORD#2;
        ReasonLocal := WORD#0;
        LastReason := WORD#0;
    ELSIF ((NowMs - ActiveStartTick) > ActiveTimeout_ms) AND
          (ActiveTimeout_ms <> UDINT#0) THEN
        ActionActive := FALSE;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#7;
        LastReason := WORD#7;
    END_IF;
END_IF;

IF ActionActive AND ActionNeedsController AND
   ((NowMs - ActiveStartTick) > ActiveTimeout_ms) AND
   (ActiveTimeout_ms <> UDINT#0) THEN
    PriorityStopPending := TRUE;
    ActionActive := FALSE;
    Armed := FALSE;
    EnableKnownMask := WORD#0;
    TeachHoldRequired := TRUE;
    ResultLocal := WORD#4;
    ReasonLocal := WORD#7;
    LastReason := WORD#7;
END_IF;

IF PayloadTagPending THEN
    PayloadTagReadbackMatches := TRUE;
    FOR PayloadTagIndex := 0 TO 11 DO
        IF PayloadTagReadback[PayloadTagIndex] <> PayloadTagWords[PayloadTagIndex] THEN
            PayloadTagReadbackMatches := FALSE;
        END_IF;
    END_FOR;
    IF NOT OwnerActive OR NOT CommandTransportReady OR PriorityStopPulse OR
       (ControllerFault <> WORD#0) OR (ControllerState = WORD#4) THEN
        PayloadTagPending := FALSE;
        PayloadTagCommit := FALSE;
        PayloadTagClearRequired := TRUE;
        PayloadTagArmed := FALSE;
        PayloadTagMoveActive := FALSE;
        ActionActive := FALSE;
        AckFirmwareCommandLocal := WORD#0;
        AckFinalSequenceLocal := WORD#0;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#6;
        LastReason := WORD#6;
    ELSIF (NowMs - PayloadTagStartTick) > UDINT#5000 THEN
        PayloadTagPending := FALSE;
        PayloadTagCommit := FALSE;
        PayloadTagClearRequired := TRUE;
        PayloadTagArmed := FALSE;
        PayloadTagMoveActive := FALSE;
        ActionActive := FALSE;
        AckFirmwareCommandLocal := WORD#0;
        AckFinalSequenceLocal := WORD#0;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#7;
        LastReason := WORD#7;
    ELSIF PayloadTagReadbackMatches THEN
        PayloadTagPending := FALSE;
        ActionActive := FALSE;
        ResultLocal := WORD#2;
        ReasonLocal := WORD#0;
        LastReason := WORD#0;
        AckFirmwareCommandLocal := PayloadTagNextRevision;
        AckFinalSequenceLocal := WORD#0;
        IF PayloadTagIsClear THEN
            PayloadTagArmed := FALSE;
            PayloadTagMoveActive := FALSE;
            PayloadTagConsumed := FALSE;
            PayloadTagClearRequired := FALSE;
        ELSE
            PayloadTagArmed := TRUE;
            PayloadTagConsumed := FALSE;
            PayloadTagClearRequired := FALSE;
            PayloadTagArmSequence := ControllerAcceptedSequence;
        END_IF;
    END_IF;
END_IF;

IF PayloadTagArmed AND NOT PayloadTagMoveActive AND
   ((NOT OwnerActive) OR NOT Armed OR NOT CommandTransportReady OR
    PriorityStopPulse OR (ControllerFault <> WORD#0) OR
    (ControllerAcceptedSequence <> PayloadTagArmSequence)) THEN
    PayloadTagClearRequired := TRUE;
    PayloadTagArmed := FALSE;
END_IF;
IF PayloadTagMoveActive AND NOT ActionActive THEN
    (* A failed, timed-out, interrupted, or uncorrelated OP13 is uncertain. *)
    PayloadTagClearRequired := TRUE;
    PayloadTagArmed := FALSE;
    PayloadTagMoveActive := FALSE;
END_IF;
IF PayloadTagMoveActive AND ActionActive AND
   (ControllerAcceptedSequence <> PayloadTagArmSequence) AND
   NOT ((ControllerUASessionId = ActiveRequestSession) AND
        (ControllerUARequestId = ActiveRequestId)) THEN
    (* A different producer changed the accepted sequence before our action. *)
    PayloadTagClearRequired := TRUE;
    PayloadTagArmed := FALSE;
    PayloadTagMoveActive := FALSE;
    ActionActive := FALSE;
    DispatchPending := FALSE;
    PriorityStopPending := TRUE;
    ResultLocal := WORD#4;
    ReasonLocal := WORD#6;
    LastReason := WORD#6;
END_IF;
IF PayloadOwnerWasActive AND NOT OwnerActive AND
   (PayloadTagPending OR PayloadTagArmed OR PayloadTagMoveActive) THEN
    PayloadTagClearRequired := TRUE;
    PayloadTagArmed := FALSE;
    PayloadTagMoveActive := FALSE;
    IF PayloadTagPending THEN
        PayloadTagPending := FALSE;
        PayloadTagCommit := FALSE;
        ActionActive := FALSE;
        AckFirmwareCommandLocal := WORD#0;
        AckFinalSequenceLocal := WORD#0;
        ResultLocal := WORD#4;
        ReasonLocal := WORD#11;
        LastReason := WORD#11;
    END_IF;
END_IF;
PayloadOwnerWasActive := OwnerActive;
IF NOT ActionActive THEN
    IOControllerAccepted := FALSE;
    IOAcceptedSessionId := UDINT#0;
    IOAcceptedRequestId := UDINT#0;
    IOAcceptedRawCounter := WORD#0;
END_IF;

(* Publish a coherent seqlock frame with the actual 125-word PSoC input image. *)
Generation := Generation + UDINT#2;
IF Generation = UDINT#0 THEN Generation := UDINT#2; END_IF;
NowEven := Generation;
Frame[2] := UDINT_TO_WORD(SHR(NowEven - UDINT#1, 16));
Frame[3] := UDINT_TO_WORD(NowEven - UDINT#1);
Frame[158] := Frame[2];
Frame[159] := Frame[3];
Frame[0] := WORD#16#5344;
Frame[1] := WORD#1;
Frame[4] := UDINT_TO_WORD(SHR(ActiveSessionId, 16));
Frame[5] := UDINT_TO_WORD(ActiveSessionId);
Frame[6] := UDINT_TO_WORD(SHR(LastAcknowledgedRequestId, 16));
Frame[7] := UDINT_TO_WORD(LastAcknowledgedRequestId);
Frame[8] := ResultLocal;
Frame[9] := ReasonLocal;
Frame[10] := LastAcknowledgedOperation;
Frame[11] := EnabledMask AND WORD#16#0007;
Frame[12] := EnableKnownMask AND WORD#16#0007;
Frame[13] := ReferencedMask AND WORD#16#0007;
Frame[14] := BOOL_TO_WORD(Armed);
Frame[15] := RawGatewayAge_ms;
FOR SnapshotIndex := 0 TO 124 DO
    Frame[16 + SnapshotIndex] := RawInput[SnapshotIndex];
END_FOR;
Frame[141] := ControllerAOCommand[0];
Frame[142] := ControllerAOCommand[1];
Frame[143] := ControllerAOCommand[2];
Frame[144] := ControllerAOCommand[3];
FOR SnapshotIndex := 0 TO 3 DO
    Frame[145 + SnapshotIndex] := RawInput[121 + SnapshotIndex];
END_FOR;
Frame[149] := HomeConfigAxisLocal;
Frame[150] := HomeConfigSequenceLocal;
Frame[151] := ControllerSequence;
Frame[152] := BOOL_TO_WORD(TeachHoldRequired);
Frame[153] := AckAxisMaskLocal;
Frame[154] := AckFirmwareCommandLocal;
Frame[155] := AckFinalSequenceLocal;
Frame[156] := WORD#0;
Frame[157] := WORD#0;
Frame[2] := UDINT_TO_WORD(SHR(NowEven, 16));
Frame[3] := UDINT_TO_WORD(NowEven);
Frame[158] := Frame[2];
Frame[159] := Frame[3];
