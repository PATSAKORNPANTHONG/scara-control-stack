# CODESYS Home + Offset repeat-cycle diagnostics

## Question and evidence boundary

The first OP17 cycle completed; the next cycle returned PLC reason 3 (feedback
stale or unavailable). The rejection received by Studio showed gateway age 132 ms,
raw status ages 138/89/37 ms and raw position age 122 ms. These are observations
when Studio received the result, not a retained snapshot of the PLC rejection scan.
They do not establish the PLC's internal position age at that earlier scan.

Scope: Studio diagnostic logging only. No firmware, PLC mapping, watchdog,
freshness limit, control ownership or motion acceptance changes. No target operations.

Studio records an OP17 pre-write baseline frame after the request write returns,
and a terminal success/rejection observation. Each record includes session/request
identity, selected axes, observed frame identity, raw/effective source ages and
freshness, plus elapsed time since submission returned. Rejection details also
reach the Studio Messages error text. No additional OPC UA reads or per-poll logs
are introduced. Diagnostic formatting/emission is best-effort and cannot replace
the correlated terminal rejection or prevent success state cleanup.

## CODESYS Trace setup

Use the Application already loaded for this test. Sample on MainTask every cycle
(5 ms if MainTask is configured for 5 ms; do not change the task period). Start
recording before the first Home + Offset, retain both the successful cycle and
the failing repeat, then stop and save the native `.trace` file. A 20–60 second
window is useful; increase storage for longer physical cycles. Use separate Y axes
for ages and state codes. Do not force or write any of these variables.

Add these expressions (copy one expression per Trace variable):

```text
Device.Application.PLC_PRG.PositionFeedbackAgeMs
Device.Application.PLC_PRG.fbScara.HomePhase
Device.Application.PLC_PRG.fbScara.UAActionState
Device.Application.PLC_PRG.fbScara.UAActionReason
Device.Application.PLC_PRG.fbScara.UAActionRequestId
Device.Application.PLC_PRG.fbScara.UAControlPermitted
Device.Application.PLC_PRG.fbScara.UAControlEnabled
Device.Application.PLC_PRG.fbScara.UAHomeOffsetLimitsValidLocal
Device.Application.PLC_PRG.fbScara.OnlineMask
Device.Application.PLC_PRG.fbScara.StatusWords[27]
Device.Application.PLC_PRG.fbScara.StatusWords[28]
Device.Application.PLC_PRG.fbScara.StatusWords[29]
Device.Application.PLC_PRG.Telemetry_Registers[120]
Device.Application.PLC_PRG.fbScaraUAControl.RawGatewayAge_ms
```

The expressions are grounded in the saved controller and PLC integration sources.
If the installed project's symbol browser cannot resolve an expression, select
the same member through Input Assistant; report the missing member rather than
substituting another age or editing the running PLC. Some CODESYS expression
editors display paths relative to Application and omit `Device.Application.`.

| Signal | Purpose |
| --- | --- |
| `PositionFeedbackAgeMs` | Effective position age used by PLC checks, in ms; 65535 means unavailable. |
| `Telemetry_Registers[120]` | Raw PSoC position age from the telemetry image, in ms; a separate observation from effective PLC age. |
| `fbScara.StatusWords[27..29]` | Controller's J1/J2/J3 status ages; compare the actual inputs used by the gate, not just another telemetry image. |
| `HomePhase` | Stage before failure; phase can reset to zero during cancellation. |
| `UAActionState`, `UAActionReason`, `UAActionRequestId` | Identify the operation result and correlate the successful/failing request. Reason 3 is stale/unavailable feedback. |
| `UAControlPermitted`, `UAControlEnabled` | Detect ownership/control loss alongside feedback changes. |
| `UAHomeOffsetLimitsValidLocal`, `OnlineMask` | Detect a rejected stage gate and loss of selected-axis availability. The local validity variable is reused; interpret it with phase and result. |
| `RawGatewayAge_ms` | Age of the upstream image observed by the OPC UA bridge. |

For an optional triggered capture, trigger on the rising edge of
`Device.Application.PLC_PRG.fbScara.UAActionReason = WORD#3` with about 80% pre-trigger
history. Continuous recording is sufficient if expression triggers are unavailable.
A trace sample may still miss assignments overwritten within the same scan; it is
not equivalent to a dedicated latched rejection record inside the PLC.

## Interpretation

- An effective PLC position age above the configured limit while raw age remains
  low points to the PLC image/age path; inspect its receipt clock and mapping.
- Status ages above the limit or 65535 point to unavailable controller feedback.
- Loss of permit/enabled with otherwise valid ages points to control/session loss.
- If all captured gate inputs remain valid, inspect ordering within the scan and
  add a PLC-side latched rejection snapshot before changing any safety threshold.

Send the native trace and Studio log for the same two cycles. A screenshot alone
cannot show the short transition before the rejection.

## Progress / ownership

| Work | Owner | State | Evidence / next step |
| --- | --- | --- | --- |
| Studio OP17 diagnostic logging | executor_home_log | OFFLINE_TESTED | 30 focused tests passed. Integrated home-cycle/control/snapshot tests: 61 passed in 2.52 s. |
| Independent read-only audit | audit_home_log | PASS_WITH_NOTES | Initial P2 diagnostic-exception issue fixed; injected formatter/logger failures covered. No remaining blocker. |
| Windows application package | Primary coordinator | BUILD_VERIFIED | `build_windows.ps1 -ReplaceExistingOutput` exited 0; actual Nuitka/MSVC standalone build verified by script. No packaged startup or target test performed. |
| Trace expressions and interpretation | Primary coordinator | SOURCE | Compared with saved PLC/controller integration; target symbol availability remains unverified. |
| Repeated physical cycle | User | Pending | User-operated test after receiving the candidate. |

Package: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`.
SHA256: `5108F64BAADFD98F828244FD7E6259C3D5BFDFF0B07D3271EDC7007B5CBAB8B1`.
Build log: `tools/scara_studio/build_logs/build_windows_20261030_145948.log`.
Previous output: `tools/scara_studio/build_archives/deployment.previous_20261030_145948_29108_db1b7155`.
The first archive attempt was blocked by a locked output; the user closed Studio
before the successful retry. No process was terminated by the agent.
