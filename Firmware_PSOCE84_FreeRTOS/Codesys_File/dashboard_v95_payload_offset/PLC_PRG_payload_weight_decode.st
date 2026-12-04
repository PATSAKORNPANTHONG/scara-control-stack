(* Decode the existing FC04 IR125..IR156 payload frame. The mass is a signed
   32-bit mg value in local frame words 14 (high) and 15 (low). Do not write
   back into PayloadFrame: it remains the raw ABI image exposed to Studio. *)
GVL_SCARA_PAYLOAD_WEIGHT.PayloadWeightValid :=
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[0] = WORD#16#504C) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[1] = WORD#1) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[2] = WORD#3) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[3] = WORD#0) AND
    (((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[4] = WORD#1) AND
      (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[5] = WORD#150)) OR
     ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[4] = WORD#2) AND
      (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[5] = WORD#75)) OR
     ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[4] = WORD#3) AND
      (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[5] = WORD#55))) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[6] <> WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[7] <> WORD#0) AND
    ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[8] <> WORD#0) OR
     (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[9] <> WORD#0)) AND
    ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[10] <> WORD#0) OR
     (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[11] <> WORD#0)) AND
    ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[12] <> WORD#0) OR
     (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[13] <> WORD#0)) AND
    ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[24] <> WORD#0) OR
     (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[25] <> WORD#0)) AND
    ((GVL_SCARA_OPCUA_CONTROL.PayloadFrame[25] AND WORD#1) = WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[26] = WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[27] = WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[28] = WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[29] = WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[30] = WORD#0) AND
    (GVL_SCARA_OPCUA_CONTROL.PayloadFrame[31] = WORD#0);

IF GVL_SCARA_PAYLOAD_WEIGHT.PayloadWeightValid THEN
    PayloadWeightMassMg := DWORD_TO_DINT(
        SHL(WORD_TO_DWORD(GVL_SCARA_OPCUA_CONTROL.PayloadFrame[14]), 16) OR
        WORD_TO_DWORD(GVL_SCARA_OPCUA_CONTROL.PayloadFrame[15]));
    GVL_SCARA_PAYLOAD_WEIGHT.PayloadRawWeightG :=
        DINT_TO_LREAL(PayloadWeightMassMg) / 1000.0;
    GVL_SCARA_PAYLOAD_WEIGHT.PayloadAdjustedWeightG :=
        (DINT_TO_LREAL(PayloadWeightMassMg) +
         DINT_TO_LREAL(GVL_SCARA_PAYLOAD_WEIGHT.PayloadOffsetMg)) / 1000.0;
END_IF;
