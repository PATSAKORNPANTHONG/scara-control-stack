# CODESYS hosted SFC: observation and evaluation clock ordering

## Evidence

User log attachment `7c15a7ca-7892-4427-941f-2dece53244a7` records successful
Home + Offset cycles, then six SFC Step 1 failures with `cause=future_receipt`.
The new observation elapsed ages were -94, -93, -78, -78, -78 and -94 ms.
Reported source ages were 350, 394, 392, 272, 300 and 230 ms respectively.
This is distinct from the earlier PLC OP17 age rejection and is not evidence
that DI exceeded the 500 ms age budget.

`StudioHostedSfcAdapter.tick(now_ms)` obtained a new observation from a supplier
which stamps receipt with the current host monotonic clock, then evaluated it
using `now_ms` captured before that call. CODESYS admission can also pass a tick
time captured before its remaining preflight checks. A receipt stamped 78–94 ms
later therefore looked like a future observation to the input tracker.
Both receipt and evaluation use the PC clock; this is not a PSoC/PC clock-sync
offset inferred from the producer timestamp.

## Scope and acceptance

The CODESYS host must read the same monotonic clock after preflight for runtime
entry and after observation acquisition for evaluation. It must account for real
elapsed acquisition time in age and step/transition deadlines. It must not clamp
negative elapsed values, use the observation's claimed receipt time as the clock,
or accept a genuinely future observation. Invalid/backward clocks and identity
changes during acquisition must fail closed. Direct PSoC's caller-clock path,
500 ms age, 250 ms continuity budget, STOP behavior, owner correlation and all PLC/
firmware thresholds remain unchanged.

Required regression: delayed supplier advances host clock by 94 ms, stamps the
observation and returns; the original host reproduces `future_receipt`, while the
fixed host accepts valid age and uses post-acquisition evaluation time. Also test
genuine future receipt, stale data after acquisition delay, deadline expiry,
clock error/regression and owner change during acquisition.

## Progress

| Work | Owner | State |
| --- | --- | --- |
| Clock-order reproduction and bounded source fix | executor_di_clock | OFFLINE_TESTED: 51 focused tests passed |
| Independent read-only review | audit_home700 | PASS after clock-failure liveness follow-up |
| Integrated tests | Coordinator | OFFLINE_TESTED: 244 passed in 17.72 s across 20 relevant test files |
| Standalone build | Coordinator | BUILD_VERIFIED: exit 0; AMD64 EXE verified, 50,098,176 bytes |
| Device commissioning | User | Not performed |

HomeAge700 already built in the preceding task does not need another build for
this Studio-only correction. No live PLC/robot/DO operation is authorized by this
diagnostic work.

## Final source behavior

Changed only `sfc/hosted_adapter.py` and its focused test file for this correction.
The CODESYS clock is sampled after preflight and observation acquisition; the
captured identities are checked again before consuming the observation. Direct
mode retains its explicit caller-clock behavior. A genuinely future receipt and
combined source age plus elapsed age of 500 ms still fail closed.

An invalid evaluation clock cannot leave the host active indefinitely: a caller
timestamp at or beyond the previous evaluation permits fault bookkeeping and the
existing correlated controlled STOP path. A caller timestamp behind the previous
evaluation latches UNRESOLVED. Neither path consumes the observation or substitutes
a timestamp for DI evaluation. STOPPING cannot resume actions when time recovers.

The regression reproduced the original delayed-supplier failure before the fix.
Tests cover a 94 ms acquisition delay, deadline accounting, genuine future and
stale receipts, owner changes during acquisition, one-shot STOP, no resume after
clock recovery, and the strict 250 + 250 = 500 ms age boundary. No PLC download,
firmware flash, enable, motion or live output operation was performed.

## Standalone artifact

User confirmed Studio saved and closed. `build_windows.ps1 -ReplaceExistingOutput`
completed successfully with the existing project environment, MSVC x64 and Nuitka
4.1.1. Log: `tools/scara_studio/build_logs/build_windows_20261030_194822.log`.
Output: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`.
SHA256: `AC3AB44C18F909959E6055909D42CB8FB94AAD3B3978FDDD57AEB3A3FA2547D8`.
Size: 50,098,176 bytes; last write 2026-10-30 19:52:59 +07:00.
PE signature and machine readback: PE / AMD64 (`0x8664`).
Previous deployment preserved at
`tools/scara_studio/build_archives/deployment.previous_20261030_194819_43184_92799084`.
No packaged startup or physical commissioning test was performed. Existing
HomeAge700 PLC artifact and firmware remain unchanged.
