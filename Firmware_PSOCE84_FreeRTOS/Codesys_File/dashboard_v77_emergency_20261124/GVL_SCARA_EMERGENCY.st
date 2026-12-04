VAR_GLOBAL
    (* Read-only emergency status derived from the independent PSoC telemetry
       image. Consumers must honor StatusValid before using the data. *)
    EmergencyInputActive : BOOL := TRUE;
    EmergencyLatched : BOOL := TRUE;
    StatusValid : BOOL := FALSE;
    LatchSupported : BOOL := FALSE;
    Safe : BOOL := FALSE;
    StatusSampleSequence : UDINT := UDINT#0;
END_VAR
