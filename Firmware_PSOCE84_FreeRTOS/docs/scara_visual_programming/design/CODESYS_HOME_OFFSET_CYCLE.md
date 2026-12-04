# CODESYS-owned Home + Offset cycle

## Intent

Studio sends one Home + Offset command with parameters. A PLC-owned function-block path carries out preparation, configuration checks, the PSoC Home/Offset command and final HOLD. Studio displays Busy/Done/Error and retains STOP, without sequencing drive/configuration operations through UI timers. Direct PSoC keeps its existing implementation.

This supersedes the CODESYS UI workflow that issued OP_ENABLE, OP_READ_HOME_CONFIG, OP_HOME_OFFSET and a second OP_ENABLE. The existing PLC controller already implements the configuration reads and PSoC command10, so that logic must be reused rather than duplicated.

## Frozen external contract

- New operation17 `HOME_OFFSET_CYCLE` over the existing OPC UA Request32/Frame160 interface. Existing operations11 (Home + Offset primitive) and12 (Read Home Config) remain unchanged.
- Parameters: selected-axis mask1..7, three signed32-bit encoder-count targets, offset RPM1..3000 using the existing RPM fields, acceleration1..255, stage timeout1..600000ms. The per-stage policy below is a v73 source candidate; the delivered v72 still applies the requested value to its outer deadline.
- One session/request identity covers the whole cycle. There are no nested external mailbox requests or second writers to the Request array. Each logical stage receives its own requested time budget; a separate bounded outer deadline supervises the entire cycle.
- Busy remains active through pre-HOLD, configuration/Home and post-HOLD. Done requires the final post-HOLD firmware command2 on the requested mask, its exact accepted sequence, fresh selected-axis stopped feedback, and the matching outer session/request. Pre-HOLD, configuration reads and Home command10 cannot finish the outer request.
- Old runtimes reject operation17; Studio reports that v72 is required. No fallback to the former UI chain or automatic retry.

## PLC execution

1. Validate current owner/armed state, all-axis local feedback needed for all-axis pre-HOLD, parameter bounds and permissions.
2. Confirm HOLD for all three axes through firmware command2 and its correlated result.
3. Reuse the existing selected-axis Home configuration reads, validity/noLimit checks, calibration, soft limits and J2 compensation validation.
4. Issue PSoC command10 using the selected targets and offset RPM. Retained homing seek speed is preserved; do not use the optional HomePhase20 command11 HmSpeed-write path.
5. Require correlated Home completion, then confirm selected-axis post-HOLD with command2.
6. Publish Done plus confirmed enable/reference state only after all stages succeed.

StopId remains immediate and independent of outer command correlation. Stale local feedback, fault, owner/lease/permission loss, timeout and STOP abort the cycle, prevent later stages, and retire its identity. Internal stages must not restart the outer deadline or revive an aborted request. The v71 accepted-STOP sequence correlation repair remains intact.

## Per-stage timeout policy — v73 candidate

For OP17 only, one stage comprises dispatch and correlated completion of pre-HOLD,
one selected-axis configuration read (including its 250ms settling check), the
PSoC CMD10 Home/Offset operation, or post-HOLD. Moving from dispatch to ACK/DONE
waiting does not restart that stage's timer. Each configuration axis is a new
stage. Other operations retain their existing timeout semantics.

With `n` selected axes and requested stage timeout `T` milliseconds, the PLC outer
budget is `min(600000, (n + 3) * T + 1000)` milliseconds. The fixed margin covers
timer reset scans and final result publication. Studio waits for this bounded
budget plus two seconds of transport/result allowance. The wire request retains
the original `T`; it is not replaced with the computed outer budget.

For three axes and T=60000ms, each of the six stages has a 60-second budget and the
outer PLC cap is 361 seconds. The separate ten-minute hard cap can still end an
operation before every stage consumes a very large requested budget. Repeated
BUSY, duplicate ACKs or telemetry progress do not extend either deadline.

The CMD10 stage includes both physical homing and offset motion because PSoC
exposes them as one command. Splitting these two physical phases into separately
configurable external timeouts would require a firmware protocol change.

The feedback freshness limit (700 ms in the 2026-10-31 trial), the output watchdog lease and command mailbox
ACK limit are independent of these execution budgets. A reason-3 stale rejection
is not repaired by increasing an execution timeout.

## Studio execution

The CODESYS Home button confirms the requested target and queues one operation17. The service validates ownership, armed/current control-frame state and parameter bounds. The PLC owns local sensor/configuration checks; the UI does not duplicate those checks as a multi-stage 50ms Home watchdog while the PLC cycle is active. Monitoring still preserves source timestamps and displays stale values as unavailable. Transport loss, STOP and late/old-session results remain fail-closed.

The existing Direct PSoC Home sequence is unchanged. No firmware or register-map change is required. Offline model/tests/build evidence is separate from physical commissioning.
