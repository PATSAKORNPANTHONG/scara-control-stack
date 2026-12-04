# Trace 3: OP17 Home + Offset age-margin trial

## Input and observed behavior

User confirmed the running project is HomeAge600. Inputs are
`C:/Users/Acer/Downloads/trace3.trace` (SHA256
`D3EF534021C979F7A23AEA2ABC64B6CC75C84622BB8E8C3968A6742686E6BDC3`) and
the pasted Studio log attachment `2c982a14-3898-4a42-8614-839d1255c9e3`
(SHA256 `4E3775639E8573945070338DAF151648B957153C9B0F3585E00D21A9FF330EEF`).

The trace contains 14 channels, each with 10,000 samples and matching timestamps.
The recorded active interval is HomePhase 31 (1,346 samples) followed by phase 41
(38 samples), then idle. The trace records action ID 52 with reason 0 and successful
state transition. It does not contain the pasted log's request-25 reason-3 failure.
The log has no captured PLC-internal age or phase at the rejection scan. Therefore
these inputs cannot establish which age predicate rejected request 25.

| Active-cycle age (ms) | Minimum | Median | P95 | P99 | Maximum |
| --- | ---: | ---: | ---: | ---: | ---: |
| PLC effective PositionFeedbackAgeMs | 295 | 384 | 474 | 530 | 593 |
| Raw PSoC position age, IR120 | 45 | 72 | 143 | 153 | 166 |

Percentiles use nearest rank. In phase 31, 26/1,346 samples exceeded 500 ms,
8 exceeded 550 ms, and none exceeded 600 ms. Phase 41 peaked at 418 ms.
Controller status-age maxima for J1/J2/J3 were 148/145/152 ms. Online mask
remained 7 and control permitted/enabled remained true throughout the recording.
At effective-age peak 593 ms, raw IR120 was 134 ms and gateway age was 300 ms.
The PLC effective age and raw IR120 must not be treated as interchangeable.

## Requested trial scope

User requested an age-threshold adjustment. A separate HomeAge700 candidate will
change only the three existing OP17 effective-position-age predicates from 600 to
700 ms. The measured peak then has 107 ms of headroom instead of 7 ms, approximately
one 100 ms telemetry cycle. This is a margin-based experimental choice, not a
measured worst-case bound or proof that age >600 caused the separate rejection.
It permits up to 100 ms more effective age for this operation than HomeAge600.

Preserve unavailable-age rejection (65535), raw per-axis status-age guards at
500 ms, online/control checks, global pose validity at 500 ms, non-OP17 limits,
watchdog, STOP, command correlation and all I/O mappings. Firmware and Studio
need no change for this trial. Preserve the original HomeAge600 project.

## Acceptance and follow-up

Offline: exact source diff of three literals, boundary tests at 600/601/700/701/
65535, actual compiler diagnostics, saved/reopened project and critical mappings.
On-target remains user-operated and requires a trace covering the failing request.
If another reason-3 rejection occurs, do not keep increasing the threshold; capture
the deciding scan or add a PLC-side latched rejection record.

## Progress

| Work | Owner | State |
| --- | --- | --- |
| Trace parsing/statistics | trace3_analysis | OFFLINE_ANALYZED |
| Controller source/scope comparison | threshold_source | SOURCE |
| Isolated 700 ms candidate and boundary tests | executor_home700 | OFFLINE_TESTED: 6 tests, including helper namespace contract and explicit age boundaries, passed |
| Build and artifact readback | Coordinator | BUILD_VERIFIED / ARTIFACT_VERIFIED: 0 compiler errors/warnings, 0 additional-check errors, save/reopen source/mapping/Trace checks passed |
| Independent artifact review | audit_home700 | PASS_WITH_NOTES: exact controller diff, original source hash, mappings and Trace checked independently; no target verification |
| Physical repeat-cycle test | User | Pending |

## Subsequent CODESYS hosted SFC report

Attachment `d5d7636a-fd87-4a51-99fe-888376c22901` adds a separate failure.
The local Studio log places it at 15:41:36 on 2026-10-30: RUN_STARTED at .701,
Step 1 entered at .704, and a motion/map freshness safety stop at .707. No Step 2
Move was dispatched. OPC UA STOP was accepted at .776; the host later reported
changed control/transport identity at 15:41:37.335, before the user's later socket
disconnect at 15:42:33. This does not prove a physical transport failure.

The guard is Studio's 500 ms map/motion snapshot receipt-age check, separate from
the PLC OP17 effective-age cap. No failing snapshot ages were logged. Source
review found duplicate synchronous all-action preflight (29 actions in revision
52) and queued Qt telemetry as a plausible startup race, not a confirmed source
measurement failure. The CODESYS tracker backdates the source once by gateway
age; source review did not establish double-counting.

`sfc_codesys_gate` owns the bounded Studio change: preserve the 500 ms guard,
hand off pending CODESYS start only on a new queued source frame with pinned
identities and cancellation/deadline; keep child validation valid for chart and
runner settings; diagnose individual freshness failures. During intentional
STOP/disarm, same-transport release must defer outcome to the runner's correlated
terminal evidence, without treating release itself as successful STOP.
Studio implementation is OFFLINE_TESTED. CODESYS start now waits at most 1 second
for a distinct queued control-frame generation, then checks the coherent
snapshot/frame pair, map v8, existing <500 ms receipt freshness, captured backend/
control/transport identities, unchanged chart draft and confirmed motion axes.
Pending start cancels on STOP, disconnect, identity/backend/draft change or expiry.
There is no Action dispatch before admission. CODESYS child preflight is cached
only for the recursively immutable chart and matching runner backend/damaged-DO
policy; Direct retains full child preflight on start.

The adapter allows intentional CODESYS session release only while its correlated
STOP is in progress on the captured transport. It still waits for the existing
runner's terminal confirmation; a missing session is not successful STOP evidence.
Freshness diagnostics now distinguish missing/unsupported/aged required words.

Worker focused tests: 77 passed; broader 15-file SFC/UI selection: 151 passed.
Coordinator integrated 18-file SFC/reconnect/OP17/OPC UA/snapshot selection:
212 passed in 16.26 seconds. Initial independent Studio audit found a P1 gap:
the captured CODESYS control identity aliased the transport identity, allowing
a delayed prior-owner frame after release/reacquire on the same connection.
Packaging started at 16:14 was interrupted (exit 1); it is not a deliverable.
A follow-up pins the actual PLC owner session and checks incoming frame ownership.
The panel's CODESYS control identity now includes the public exact owned session
ID. Pending start passes captured control/transport/runtime identities into
`host.start`, which compares them before capturing the lease or ticking. The
DI adapter rejects an omitted, invalid or mismatched expected owner. Deterministic
tests cover delayed prior-owner frames on a reused connection, owner change at
the panel-to-host seam, active owner changes, and the unchanged 499/500 ms edge.

The coordinator completed the final owner-pin changes after the Executor stopped
at a usage limit. Final independent audit: PASS. Focused six-file regression:
115 passed. Final integrated 20-file selection: 234 passed in 15.95 seconds.
Final Studio packaging passed at 19:20 (Nuitka/MSVC, script exit 0).
Executable: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`;
SHA256 `EEEC3513F4056A348B86986E0C31A62EC2F3E3F3232904504585AB77F004C1EE`.
Build log: `tools/scara_studio/build_logs/build_windows_20261030_191548.log`.
Prior output was archived as `deployment.previous_20261030_191548_39032_eab03550`.
The packaged app was not launched, no project was downloaded to the PLC, and no
matching physical test or target verification has occurred.
HomeAge700 alone does not fix this Studio-side gate.

## HomeAge700 output

Candidate: `Codesys_File/position_age_fix_attempts/20261030_home_age700_trial/PSOC_E84_SCARA_v75_HomeAge700_trial_candidate.project`.
Project SHA256: `f2a10377b892cf14510d9425fa300b03f66558552e4ff4f071db1750ae8c996c`.
Source HomeAge600 project SHA256 before/after: `2e1f866a55c8ba23f2a641f2f4505cf9c3eae59c9955816058016f9eb6629c4d`.
Reports: `home_age700_candidate_build_report.txt` and `home_age700_candidate_validation_report.txt`
in the same candidate directory. Native export validator confirmed all 14 current
Trace variables/configuration and the exact controller diff.

Startup attempt without extended per-user IDE settings access produced no report;
two subsequent imports exposed helper namespace errors before compilation. Their
outputs are preserved in `launch_failure_001`, `failed_import_helper_002`, and
`failed_inventory_helper_003`. Added a comprehensive offline helper-namespace
contract check before the successful final isolated invocation. No prior output
or baseline was overwritten, no IDE process was terminated, and no PLC online
operation was performed. The successful build used the installed SP19 Patch 2
ScriptEngine with per-user settings access.
