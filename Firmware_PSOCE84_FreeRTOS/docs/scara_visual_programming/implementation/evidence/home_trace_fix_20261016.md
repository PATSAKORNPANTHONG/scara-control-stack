# Home diagnostic trace repair — 2026-10-16

Status: delivered; independent source and artifact audits PASS. Studio0.1.46 and firmware marker suffix home-trace-v1 built and verified. This release diagnoses intermittent HOME/RTU faults; it does not establish that the underlying drive fault is resolved.

## Scope and ownership

- Firmware Executor: mks_motion_coordinator.c and native coordinator tests. Finish active HOME traces for malformed command ACKs in all HOME phases and before STOP replaces identity. Drain finalized traces at bounded terminal idle opportunities before background polling can starve them. Never print during active motion or safety activity, or defer STOP dispatch for logs.
- Studio Executor: psoc_direct.py and new diagnostics tests. Record original action identity/deadline before timeout STOP clears state; enrich safety closure with state/fault and RTU counter context. Last RTU diagnostics are observations, not proof of the causal failed transaction.
- Senior: gateway_app.c boot revision, five synchronized Studio version manifests, tests/build orchestration, HEX verification and documentation. Prior INA numeric-word rendering fix included: do not reject legal FFFF halves of signed current/uint32 power, while preserving metadata/freshness gates.
- Independent Luna Auditor: read-only integrated source and artifact review after source freeze.

No register-map, motion-planning, calibration, retries,60s HOME timeout,250ms watchdog, STOP priority or freshness-interlock changes are planned. No live hardware operations authorized/performed.

## Offline evidence and review checkpoints

- Firmware tests reproduce malformed ACK trace remaining captured rather than finalized; GO_HOME follow-up regression RED compile0/testfailure at `!motion_trace_capture`, then GREEN compile0/test0. Actual transcripts/executables retained under `tmp/home_trace_go_home_20261016/`.
- First source audit found GO_HOME missing from the malformed-ACK fix. Corrected before build and added GO_HOME regression; HOME_OFFSET SEEK/ENABLE/PRIME/MOVING and MOVE_J covered too. STOP preemption tests preserve original GO_HOME/HOME_OFFSET identity and existing stop dispatch. Active/safety/RTU guards and terminal polling drain tested.
- Final native integration:10 strict GCC C suites passed (`home_trace_native_full_final_20261016.log`). Earlier pre-GO_HOME integration log retained separately.
- Studio focused Executor selection:6passed,163deselected. Initial full integration1536passed1skipped87.03s; final full integration after diagnostic label regression1537passed1skipped85.03s (`tools/scara_studio/build_logs/home_trace_full_046_final_20261016.log`).
- Diagnostic DONE label clarified to `sequence_matching_done`: observed DONE plus accepted-sequence equality only, not a claim of complete command/mask/session correlation. Added mismatch-context label test. No execution-completion predicate changed.
- Previously unbuilt INA hardening retains valid negative current and legalFFFFnumeric halves; quality/age/per-word receipt checks remain enforced. User confirmed the reported INA3 event itself was a wiring error.
- Independent Luna/xhigh final source audit PASS after GO_HOME and DONE-label corrections. No safety gate changes found. Artifact review remains separate.
- Firmware initial tool launch failed before compilation: Cygwin `NtCreateDirectoryObject` sandbox denial0xC0000022 (`home_trace_release_20261016.log`). Same existing build command retried with approved escalation, no probe/program target; actual compile/sign/merge log is `home_trace_release_final_20261016.log`. This is a tooling-permission checkpoint, not a source regression.

## Build/artifact verification

- Firmware3core Release completed exit0, sign/relocation/merge passed. Candidate `scara_home_trace_v1_20261016_app_combined.hex`,1,062,600bytes, SHA256 `aed22b327dbe21216a254070adb923472f3ace250de9c46e1493c7afdf9db5f4`. Current `build/app_combined.hex` identical. All HEX record checksums valid; combined core maps match signedCM33S(27,272bytes), relocatedCM33NS(97,976bytes), CM55(252,504bytes). Marker `feedback-age-v2/logger-fairness-v1/home-trace-v1` found in CM33NS payload. `home_trace_firmware_verification_20261016.json`; three changed firmware source/test hashes unchanged during build.
- Studio single0.1.46 package build exit0;97 source hashes unchanged. Installer `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.46.exe`,31,049,029bytes, SHA256 `3E6BB9121BD39D360EC262CD88C9D450084867A2C83F16100378FD019B8E8FCB`.
- Portable launcher `deployment/SCARAStudio.dist/SCARAStudio.exe`,18,361,344bytes, SHA256 `C6EC0564552DE13D5321DC2CA0157B04FAA9637E57843D4C23A42B9DD39D3539`; use entire dist folder. Previous deployment archived at `build_archives/deployment.previous_20261016_123900_3808_472010b2`.
- Isolated packaged startup alive12s, AMD64 GUI subsystem2,32SVG hashes match, stdout/stderr empty. No actual installer installation, clean-host/native-DPI or robot test. Manifest/smoke reports `industrial_ui_046_artifacts_20261016.json` and `industrial_ui_046_packaged_smoke_20261016.json`. Inno x64 architecture deprecation warning is non-blocking and retained in build log.
- Independent Luna/xhigh artifact audit PASS: recomputed app and firmware sizes/hashes,97app and3firmware before/after/current hashes identical, archive exists; independently validated HEX checksums and combined map equals all three component maps, marker found. Smoke/build evidence inspected. Evidence levels: SOURCE / OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED. TARGET_UNVERIFIED; no installer installation, serial/probe/flash, enable, motion or I/O performed.

## Acceptance

1. Malformed SEEK/ENABLE/OFFSET response and interrupted Home produce a finalized trace retaining original command/sequence/axis/phase.
2. Finalized trace drains without background-poll starvation at permitted terminal idle opportunities; active motion, pending RTU and safety paths stay guarded. Existing500ms/record budget stays bounded.
3. Studio logs HOME timeout once per action before STOP, preserving original identity and distinguishing motion timeout from later TCP timeout. GUI fault message includes actual firmware state/fault code.
4. Focused and integrated offline tests pass, independent review passes,3core Release and one Studio package build pass; previous artifacts preserved and exact resulting files verified. Target reproduction remains unverified.

## Next target capture, after user installs candidates

- Confirm boot revision contains `feedback-age-v2/logger-fairness-v1/home-trace-v1` and Studio0.1.46.
- Start serial recording before Home. Retain complete `[MOTION-TRACE-BEGIN]` through `[MOTION-TRACE-END]` and `[MOTION-RTU]` packets, plus Studio's timestamped log. Do not reset/reconnect mid-drain if not otherwise necessary for safety.
- Trace rate is at most one record each500ms, up to176records; full drain can need roughly88s plus idle gating. A fixed3–5s capture is insufficient. Preserve boot and dropped counters too.
- Candidate does not authorize automatic Home repetition or fault suppression. Diagnose actual axis/unit/register/phase from resulting records.
