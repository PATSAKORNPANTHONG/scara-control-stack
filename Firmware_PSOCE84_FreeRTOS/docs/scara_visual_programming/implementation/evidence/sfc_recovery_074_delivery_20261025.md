# Studio 0.1.74 — SFC disconnect recovery and timing diagnostics

Status: **OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED** for recovery behavior, compiler output and same-host startup. No target operations; live FC04 delay cause remains open.

## Report and findings

The user reported a Direct map8 FC04 watchdog expiry after Run: prior FC04 47ms, next pending FC04 203ms, remaining transport deadline −10ms against the unchanged 250ms output lease. Their chart has three Steps in a loop, DI3 rising-edge transitions, Stable=1000ms, and no entry actions.

Two recovery defects were confirmed in source and reproduced offline: unresolved hosted ownership blocked the panel and main toolbar Connect routes even after the old worker ended; a DI-only chart with no physical child dispatch was classified as permanently unresolved after a natural socket loss.

The original slow/missed FC04 cause is **not established**. Offline timing reproduction shows that a prior 47ms FC04 leaves a 193ms pending transport budget and a deadline 10ms before lease expiry. Progress at the deadline produces a transport timeout; progress 10ms later reproduces the supplied watchdog diagnostic. This does not identify the live network, OS, Qt or GIL cause.

Stable=1000ms is a DI predicate dwell requirement, separate from the network watchdog. A fresh-monotonic offline DI3 timeline covers that wait without physical child dispatch. A transition timeout that is too short can independently fault the chart; it does not explain the supplied FC04 watchdog log.

## Changes

- Natural socket loss before any SFC child/STOP attempt ends only the local chart as FAILED, with a terminal FAULTED diagnostic snapshot and explicit no-dispatch/no-readback message. It does not claim confirmed controller STOP/output release.
- Any prior child/STOP attempt, explicit transport ending that may lead to worker STOP/disarm, or already-unresolved ownership retains UNRESOLVED. The uncertainty latch is set before dispatch and cannot be cleared by late callbacks.
- Transport-only reconnect is permitted after the old worker finishes, retaining the original host/runner/backend. Unresolved physical execution still blocks ARM, Reset, STOP replay and disarm; reconnect never resumes or arms automatically.
- Actual panel lifecycle coverage confirms DI-only natural disconnect, worker cleanup, reconnect unarmed, and distinct fresh-telemetry eligibility for ARM and fault Reset.
- Watchdog logs now include `advance_gap`, `io_ready` and `pending_deadline_lateness`. Lease duration, failure priority and transport deadlines are unchanged.

## Verification

- Focused transport tests: 171 passed; adapter tests: 25 passed; final reconnect lifecycle: 8 passed; root main-toolbar recovery regression included.
- Independent source and final coverage audit: PASS_WITH_NOTES; the full common regression condition is satisfied. The natural-loss panel lifecycle coverage gap was closed before packaging. No remaining source-level safety blocker reported.
- Source/build manifest: `tools/scara_studio/tmp/sfc_recovery_074_source_manifest.json`, 91 files.
- Final Direct/common regression: **1,841 passed, 1 skipped in 92.11s**, `tools/scara_studio/build_logs/sfc_recovery_074_integrated_final_20261025.log`. Deferred CODESYS/OPC UA/PLC-SFC test groups remain outside the same delivery scope as 0.1.73.

## Artifacts

Single build completed after the regression/audit. Previous deployment preserved at `tools/scara_studio/build_archives/deployment.previous_20261025_192606_39560_6be1fc50`.

| Artifact | Bytes | SHA-256 |
| --- | ---: | --- |
| `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe` | 49,723,392 | `3A15B241DE3BCDE7CD95545F6296A00F100B76E10476D37D518E9F54F719D484` |
| `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.74.exe` | 38,047,043 | `FC2AF947897743EA52E8A65489A2CA29A73AAC65F1A480FBB4F2815A3DDD0D57` |

- Build command: `tools/scara_studio/tmp/build_sfc_recovery_074.ps1`; Python 3.11.9, Nuitka 4.1.1 and MSVC x64; Inno Setup 6.7.3 reported successful compile in 31.719s. Installer ProductVersion reads back `0.1.74`.
- Standalone log: `tools/scara_studio/build_logs/build_windows_20261025_192606.log`; zero fatal/traceback/nested-failure markers. Installer success was observed in the build-session output, not that standalone-only log.
- Saved smoke report: `tools/scara_studio/tmp/sfc_recovery_074_smoke_aabb93c19f584945b94278f1d5d7f0c7/result.json`. Packaged AMD64 GUI stayed alive for 12s with isolated AppData, unrelated working directory and empty stderr. 32 bundled icon hashes, the Direct DI example, and all 91 frozen source/build hashes matched.
- No installer execution, clean-host installation/upgrade, live watchdog stability or robot commissioning test was performed. If the connection drops again, the new timing fields are evidence for the next diagnosis; this release must not be presented as a verified fix to the live FC04 latency.
