# Home cycle rejection and timeout diagnosis — 2026-10-26

Status: diagnosis in progress. No repair build or target motion is claimed.

## Evidence

The user's latest log (`006a12c3-b3cd-423b-8e20-d7cae8fe7d71/Pasted text.txt`)
reports OP17 request 3, session 3946160997, rejected with reason 3 (feedback
stale/unavailable). Its diagnostic frame has gateway age 325 ms, IR120 position
age 70 ms, axis status ages 29/5/55 ms, online mask 7, firmware sequence 0,
raw accepted sequence 11, raw state 2, raw active command 10 and local controller
sequence 12. The new pre-HOLD has no assigned final firmware sequence in that
result. The raw CMD10 belongs to the earlier controller state; this log alone
does not prove why that earlier command remained executing.

The saved v72 source contains two position freshness calculations:

- `FB_RobotCyclicPositionAge` accepts a new IR120 only on a changed IR58, seeds
  `FB_RobotPositionFeedbackAge` with IR120 plus a fixed 250 ms receipt allowance,
  and ages the accepted sample on later PLC scans. The controller requires this
  derived age to be at most 500 ms.
- The OPC UA bridge tracks a changed IR58 with an initial 100 ms gateway age and
  checks that age and raw IR120 separately against 500 ms.

For the same accepted sample, gateway 325 and position 70 imply an approximate
controller age of 70 + 250 + (325 - 100) = 545 ms. This explains how the displayed
raw fields may satisfy their checks while the controller rejects. It is not an
exact historical abort measurement: the terminal frame can follow another PLC
scan or sample update.

An authorized read-only OPC UA observation of 318 samples over 20 seconds found
a maximum published derived age of 473 ms, maximum gateway age 293 ms and no
unavailable derived ages while idle. Raw observations are saved in
`tmp/home_reject_readonly_20261026.json`. This confirms that the derived age is
substantially larger than IR120, but does not reproduce an active Home rejection.
No Enable, Home, STOP, output write, download or flash was performed.

## Timeout distinction

The saved v72 controller already resets `HomeTimeoutTimer` when `HomePhase`
changes. The OPC UA bridge's outer `ActiveTimeout_ms`, and Studio's wait limit,
still use one requested timeout across the composite OP17 cycle. A per-stage
change must align all three layers; changing only the controller timer does not
remove the outer cutoff. Freshness rejection (reason 3) and command deadline
expiration (reason 7) remain separate failures.

## Next work

1. Define the bounded outer budget for the existing internal stage timers and
   preserve single-request identity, STOP priority and no automatic retry.
2. Establish transport-age evidence before changing the fixed receipt allowance;
   preserve the 500 ms freshness limit.
3. Add a focused regression and independent review before the combined build.

## Source timing investigation

The saved v72 MainTask interval is 10ms. The primary FC04 channel reads125 words
every40ms; the dedicated telemetry FC04 channel reads125 words every100ms and has
a200ms response timeout. Firmware republishes the register map every10ms, but
IR58 is `uptime_ms / 100`, so its value advances only every100ms. Consequently,
the channel interval and sample-change marker have the same nominal period;
phase/jitter can delay observation of the next changed counter. IR58 cannot serve
as an exact response-receipt timestamp.

A dedicated50ms telemetry interval would be a multiple of the10ms task and would
increase the configured full-frame read rate from35/s to45/s. Unit100 local FC04
reads are served from RAM, outside the RTU forwarding path. This supports a bench
trial but does not establish the CODESYS driver's actual response/publication
bound or prove that a faster cycle eliminates this failure. No channel cycle or
freshness threshold was changed in the v73 timeout candidate.

The existing cyclic age FB has no request-start/response-receipt timing input;
idle observations therefore do not justify reducing its250ms allowance. Exact
stale-event diagnostics require a latched controller age/phase or an additive
diagnostic node. V1 Frame words156/157 are reserved and must remain zero.

## Per-stage repair progress

The separate timeout repair is prepared in `v73_source_patch.py` and Studio's
`opcua_control.py`. Seven PLC source/model checks and24 Studio checks passed;
independent source review returned PASS_WITH_NOTES. Actual compile, saved-artifact
verification and the integrated regression are in progress. This work does not
claim to resolve reason3 or prove physical Home completion.

Evidence levels: source inspection and read-only telemetry observation. Physical
Home completion is unverified.
