VAR_GLOBAL
    (* Full signed DINT mg correction. Studio and PLC use the same value without clamping. *)
    PayloadOffsetMg : DINT := DINT#-60000;
    (* Raw and adjusted values are the last valid ABI frame, expressed in grams. *)
    PayloadRawWeightG : LREAL := 0.0;
    PayloadAdjustedWeightG : LREAL := 0.0;
    (* ABI/state validity; this does not prove the KeepLastValue frame is fresh. *)
    PayloadWeightValid : BOOL := FALSE;
END_VAR
