PROGRAM PLC_PRG
VAR
    (* Legacy PSoC E84 telemetry channels.  Each is mapped individually in
       Modbus Slave Channel, so a user can inspect/reuse it without unpacking
       one large raw array. *)
    DI_Bytes : ARRAY[0..1] OF BYTE;
    AI_Raw : ARRAY[0..3] OF WORD;
    AI_EngineeringWords : ARRAY[0..7] OF WORD;
    INA_Words : ARRAY[0..14] OF WORD;
    AO_BringupWords : ARRAY[0..13] OF WORD;
    StatusWords : ARRAY[0..31] OF WORD;

    (* Legacy write channels; offsets are unchanged. *)
    DO_Bytes : ARRAY[0..1] OF BYTE;
    AO_Command : ARRAY[0..3] OF WORD := [0, 0, 4000, 4000];
    Pulse_Command : ARRAY[0..16] OF WORD;
    Pulse_Commit : BOOL := FALSE;
    PWM_Command : ARRAY[0..9] OF WORD;

    (* SCARA gateway read/write images: IR96..113 and HR96..108. *)
    Motion_Status : ARRAY[0..17] OF WORD;
    Motion_Command : ARRAY[0..15] OF WORD;
    Motion_Commit : BOOL := FALSE;

    (* ---------------------------------------------------------------
       User interface: edit these values online, then pulse Execute TRUE.
       The one FB call below is the only SCARA application logic required.
       --------------------------------------------------------------- *)
    ScaraEnable : BOOL := FALSE;
    ScaraExecute : BOOL := FALSE;
    ScaraStop : BOOL := FALSE;
    ScaraSetCurrentZero : BOOL := FALSE;
    ScaraDriveEnable : BOOL := FALSE;
    ScaraDriveDisable : BOOL := FALSE;
    ScaraGoHome : BOOL := FALSE;
    ScaraResetFault : BOOL := FALSE;
    ScaraAutoSelectElbow : BOOL := FALSE;
    ScaraElbowUp : BOOL := FALSE;
    ScaraActualPositionValid : BOOL := FALSE;
    ScaraActualJ1_deg : LREAL := 0.0;
    ScaraActualJ2_deg : LREAL := 0.0;
    ScaraActualJ3_mm : LREAL := 20.0;
    ScaraTargetX_mm : LREAL := 0.0;
    ScaraTargetY_mm : LREAL := 200.0;
    ScaraTargetZ_mm : LREAL := 20.0;
    ScaraSpeed_RPM : UINT := 100;
    ScaraAcceleration : UINT := 100;
    ScaraTimeout_ms : UDINT := 10000;
    ScaraAxisMask : WORD := WORD#16#0007;
    ScaraRequireAxesOnline : BOOL := TRUE;
    Link1_mm : LREAL := 130.423;
    Link2_mm : LREAL := 128.16;
    J1_Min_deg : LREAL := -120.0;
    J1_Max_deg : LREAL := 45.0;
    J2_Min_deg : LREAL := -120.0;
    J2_Max_deg : LREAL := 120.0;
    Z_Min_mm : LREAL := 20.0;
    Z_Max_mm : LREAL := 120.0;
    SingularityMargin_deg : LREAL := 3.0;
    CostTieTolerance_deg : LREAL := 0.01;
    DefaultElbowUp : BOOL := FALSE;
    J1_GearRatio : LREAL := 5.18;
    J2_GearRatio : LREAL := 5.18;
    J3_GearRatio : LREAL := 1.0;
    EncoderCountsPerMotorRev : LREAL := 16384.0;
    ZScrewLead_mmPerRev : LREAL := 8.0;
    J1_Invert : BOOL := FALSE;
    J2_Invert : BOOL := FALSE;
    J3_Invert : BOOL := FALSE;
    J1_HomeOffsetCounts : DINT := 0;
    J2_HomeOffsetCounts : DINT := 0;
    J3_HomeOffsetCounts : DINT := 0;

    (* Output diagnostics from fbScara. *)
    ScaraReachable : BOOL;
    ScaraCommandValid : BOOL;
    ScaraCommandRejected : BOOL;
    ScaraRejectReason : WORD;
    ScaraAccepted : BOOL;
    ScaraFault : BOOL;
    ScaraState : WORD;
    ScaraFaultWord : WORD;
    ScaraOnlineMask : WORD;
    ScaraAcceptedSequence : WORD;
    ScaraCommandAge_ms : WORD;
    ScaraJ1_deg : LREAL;
    ScaraJ2_deg : LREAL;
    ScaraJ3_mm : LREAL;
    ScaraJ1_Counts : DINT;
    ScaraJ2_Counts : DINT;
    ScaraJ3_Counts : DINT;
    ScaraAcceptedJ1_Counts : DINT;
    ScaraAcceptedJ2_Counts : DINT;
    ScaraAcceptedJ3_Counts : DINT;
    ScaraMeasuredJ1_deg : LREAL;
    ScaraMeasuredJ2_deg : LREAL;
    ScaraMeasuredJ3_mm : LREAL;
    ScaraFeedbackPositionValid : BOOL;
    ScaraAxisCommandSpeed_RPM : ARRAY[0..2] OF UINT;
    ScaraAxisStatus : ARRAY[0..2] OF WORD;
    ScaraAxisSpeed_RPM : ARRAY[0..2] OF INT;
    ScaraSelectedElbowUp : BOOL;
    ScaraElbowUpValid : BOOL;
    ScaraElbowDownValid : BOOL;
    ScaraSelectionReference : WORD;
    ScaraNearSingularity : BOOL;
    ScaraJ1_ElbowUp_deg : LREAL;
    ScaraJ2_ElbowUp_deg : LREAL;
    ScaraJ1_ElbowDown_deg : LREAL;
    ScaraJ2_ElbowDown_deg : LREAL;

    fbScara : FB_PSoC_E84_SCARA;
END_VAR

(* Library-style call.  Existing users only need to configure inputs above.
   Motion_Commit becomes TRUE for precisely one scan and triggers FC16. *)
fbScara(
    Enable := ScaraEnable,
    Execute := ScaraExecute,
    Stop := ScaraStop,
    SetCurrentZero := ScaraSetCurrentZero,
    DriveEnable := ScaraDriveEnable,
    DriveDisable := ScaraDriveDisable,
    GoHome := ScaraGoHome,
    ResetFault := ScaraResetFault,
    AutoSelectElbow := ScaraAutoSelectElbow,
    ElbowUp := ScaraElbowUp,
    ActualPositionValid := ScaraActualPositionValid,
    ActualJ1_deg := ScaraActualJ1_deg,
    ActualJ2_deg := ScaraActualJ2_deg,
    ActualJ3_mm := ScaraActualJ3_mm,
    TargetX_mm := ScaraTargetX_mm,
    TargetY_mm := ScaraTargetY_mm,
    TargetZ_mm := ScaraTargetZ_mm,
    Speed_RPM := ScaraSpeed_RPM,
    Acceleration := ScaraAcceleration,
    Timeout_ms := ScaraTimeout_ms,
    AxisMask := ScaraAxisMask,
    RequireAxesOnline := ScaraRequireAxesOnline,
    Link1_mm := Link1_mm,
    Link2_mm := Link2_mm,
    J1_Min_deg := J1_Min_deg,
    J1_Max_deg := J1_Max_deg,
    J2_Min_deg := J2_Min_deg,
    J2_Max_deg := J2_Max_deg,
    Z_Min_mm := Z_Min_mm,
    Z_Max_mm := Z_Max_mm,
    SingularityMargin_deg := SingularityMargin_deg,
    CostTieTolerance_deg := CostTieTolerance_deg,
    DefaultElbowUp := DefaultElbowUp,
    J1_GearRatio := J1_GearRatio,
    J2_GearRatio := J2_GearRatio,
    J3_GearRatio := J3_GearRatio,
    EncoderCountsPerMotorRev := EncoderCountsPerMotorRev,
    ZScrewLead_mmPerRev := ZScrewLead_mmPerRev,
    J1_Invert := J1_Invert,
    J2_Invert := J2_Invert,
    J3_Invert := J3_Invert,
    J1_HomeOffsetCounts := J1_HomeOffsetCounts,
    J2_HomeOffsetCounts := J2_HomeOffsetCounts,
    J3_HomeOffsetCounts := J3_HomeOffsetCounts,
    StatusImage := Motion_Status,
    MotionImage := Motion_Command);

Motion_Commit := fbScara.Commit;
ScaraReachable := fbScara.Reachable;
ScaraCommandValid := fbScara.CommandValid;
ScaraCommandRejected := fbScara.CommandRejected;
ScaraRejectReason := fbScara.RejectReason;
ScaraAccepted := fbScara.Accepted;
ScaraFault := fbScara.Fault;
ScaraState := fbScara.State;
ScaraFaultWord := fbScara.FaultWord;
ScaraOnlineMask := fbScara.OnlineMask;
ScaraAcceptedSequence := fbScara.AcceptedSequence;
ScaraCommandAge_ms := fbScara.CommandAge_ms;
ScaraJ1_deg := fbScara.J1_deg;
ScaraJ2_deg := fbScara.J2_deg;
ScaraJ3_mm := fbScara.J3_mm;
ScaraJ1_Counts := fbScara.J1_Counts;
ScaraJ2_Counts := fbScara.J2_Counts;
ScaraJ3_Counts := fbScara.J3_Counts;
ScaraAcceptedJ1_Counts := fbScara.AcceptedJ1_Counts;
ScaraAcceptedJ2_Counts := fbScara.AcceptedJ2_Counts;
ScaraAcceptedJ3_Counts := fbScara.AcceptedJ3_Counts;
ScaraMeasuredJ1_deg := fbScara.MeasuredJ1_deg;
ScaraMeasuredJ2_deg := fbScara.MeasuredJ2_deg;
ScaraMeasuredJ3_mm := fbScara.MeasuredJ3_mm;
ScaraFeedbackPositionValid := fbScara.FeedbackPositionValid;
ScaraAxisCommandSpeed_RPM[0] := fbScara.AxisCommandSpeed_RPM[0];
ScaraAxisCommandSpeed_RPM[1] := fbScara.AxisCommandSpeed_RPM[1];
ScaraAxisCommandSpeed_RPM[2] := fbScara.AxisCommandSpeed_RPM[2];
ScaraSelectedElbowUp := fbScara.SelectedElbowUp;
ScaraElbowUpValid := fbScara.ElbowUpValid;
ScaraElbowDownValid := fbScara.ElbowDownValid;
ScaraSelectionReference := fbScara.SelectionReference;
ScaraNearSingularity := fbScara.NearSingularity;
ScaraJ1_ElbowUp_deg := fbScara.J1_ElbowUp_deg;
ScaraJ2_ElbowUp_deg := fbScara.J2_ElbowUp_deg;
ScaraJ1_ElbowDown_deg := fbScara.J1_ElbowDown_deg;
ScaraJ2_ElbowDown_deg := fbScara.J2_ElbowDown_deg;
ScaraAxisStatus[0] := fbScara.AxisStatus[0];
ScaraAxisStatus[1] := fbScara.AxisStatus[1];
ScaraAxisStatus[2] := fbScara.AxisStatus[2];
ScaraAxisSpeed_RPM[0] := fbScara.AxisSpeed_RPM[0];
ScaraAxisSpeed_RPM[1] := fbScara.AxisSpeed_RPM[1];
ScaraAxisSpeed_RPM[2] := fbScara.AxisSpeed_RPM[2];
