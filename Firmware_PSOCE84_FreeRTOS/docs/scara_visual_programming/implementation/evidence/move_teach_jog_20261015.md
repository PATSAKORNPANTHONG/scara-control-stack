# Direct Move feedback, Teach drive controls, and Jog

## User evidence

Input: Studio 0.1.42 log attachment `3bf879d6-9b46-4182-ab24-c4c491a0ffb9/Pasted text.txt`.
The saved program was inspected read-only; it was not modified. Failing block
`d8b14a26c31e` is Move XY to saved Home J1=-54018, J2=187000 counts,
RPM=60, acceleration=100, timeout=60000 ms, inside a two-iteration loop.

Three separate failures occur in the log:

1. Home ALL reports PSoC safety fault without IR97/IR98 details.
2. An FC04 exchange waits 500 ms and the 250 ms output lease expires.
3. Move XY aborts locally because motion feedback is stale/unavailable.

These are not sufficient to identify one common root cause. The reported STOP
exchange confirms transport-level completion, not measured physical stopping.

## Source findings and scope

- IR91..93 are per-axis status ages. IR120 is the worst encoder age across all
  three axes; 0xFFFF means at least one encoder age is unavailable. The current
  register contract does not allow Studio to prove J1/J2 encoder freshness while
  ignoring J3. Global and selected-axis freshness checks remain enforced.
- The runner tests freshness before accepting a post-ACK sample. Stale/missing
  feedback causes STOP immediately; this change does not add a grace period.
- Full Unit-100 FC04 reads are handled locally, bypassing the RTU bridge. The
  long FC04 wait therefore does not by itself prove a motor RTU timeout.
- Detailed bounded runner diagnostics expose freshness predicates, ages,
  selected axes, signed counts, controller state and correlation identities.
- Teach Release/Hold uses the existing controller worker and command mailbox;
  telemetry refresh and workspace navigation must not dispatch commands.
- Larger Jog requests remain subject to signed target bounds and calibration
  limits. An unreferenced axis retains the 1000-count limit.

## Implemented behavior

- Teach has Release selected, Hold selected, and Hold ALL, defaulting to J1/J2
  selection with J3 clear. Release requires two presses within five seconds and
  selected axes freshly stopped with confirmed enable state. Explicit Hold can
  recover unknown state. ACK is not displayed as DONE.
- Any Disable submission latches a Hold ALL requirement. Motion, Home and Jog
  stay blocked until correlated all-axis Enable DONE. The panel restores this
  requirement when recreating a worker after disconnect within the app session.
- Jog UI exposes the larger count range only after a confirmed reference; the
  service independently retains the 1000-count unreferenced guard. Signed target
  overflow and calibrated travel limits are still rejected.
- Firmware emits buffered per-offending-axis `FEEDBACK_STALE` records at command
  rejection and in-motion abort. `lastRTU` is global last-transaction evidence,
  not proof that that transaction caused the particular axis to age out.

## Verification

- OFFLINE_TESTED: **1479 passed, 1 skipped**, 113.90 s;
  `tools/scara_studio/build_logs/move_teach_jog_full_044_final_20261015.log`.
  First run had 1478 pass/1 skip/1 stale SimpleNamespace-fixture failure; fixture
  was updated explicitly, without adding a production fallback or relaxing an
  assertion. The failed run is retained in `move_teach_jog_full_044_20261015.log`.
- Native MSVC coordinator compile/run: exit 0/0, exact command/output in
  `move_teach_native_motion_20261015.log`.
- BUILD_VERIFIED firmware Release: all three cores, sign/relocate/merge passed.
  Initial sandbox Cygwin startup was denied before compilation; the reviewed
  build-only retry succeeded. Both logs are retained.
- ARTIFACT_VERIFIED firmware: Intel HEX checksums and every byte of all three
  core inputs matched the combined HEX. See `move_teach_firmware_verification_20261015.json`.
  Candidate `scara_move_feedback_trace_20261015_app_combined.hex`, SHA256
  `655a2b5c4a983055ce959ac35221f9a6dc66a962ae560206d164625142042e03`.
- EN/TH offline Teach captures: `tools/scara_studio/tmp/teach_controls_en_044.png`
  and `teach_controls_th_044.png` at 1280x800 logical; native display/DPI interaction
  was not tested. Pre-existing app/test-wide Ruff warnings remain outside this
  focused change; this is not a clean full lint claim.
- Independent source/offline/firmware audit: **PASS_WITH_NOTES**, no blocking
  source/safety findings. Existing CODESYS Teach cached-value presentation is
  pre-existing/outside this Direct PSoC change.
  No flash, live I/O, drive
  enable, robot motion or installer execution was performed. Actual Move XY fault
  resolution remains TARGET_UNVERIFIED pending telemetry from the instrumented build.

## Application delivery

- One successful archive-preserving standalone/installer build, package exit0.
  All 96 source-file hashes match before/after packaging. Manifest:
  `industrial_ui_044_artifacts_20261015.json`; build log:
  `tools/scara_studio/build_logs/move_teach_package_044_20261015.log`.
- Installer: `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.44.exe`,
  31032044 bytes, SHA256
  `7038E1A0D7284D159748C3F20656288A23624F5E7DCA7184722EBCEB7C9D4DD7`.
- Portable delivery is the entire `deployment/SCARAStudio.dist` directory,
  not only its launcher. Launcher: 18278912 bytes, SHA256
  `6D1AE341443CA355B2FADA355E894478FEED976802FC12B3D052DBBD90EF987B`.
- Isolated packaged startup remained alive12s; empty stdout/stderr; AMD64 GUI
  subsystem2; all32 SVG assets match source. Evidence:
  `industrial_ui_044_packaged_smoke_20261015.json`.
- Previous0.1.43 deployment retained at
  `tools/scara_studio/build_archives/deployment.previous_20261015_135819_14708_4ab92955`.
- Independent package audit **PASS_WITH_NOTES**:96before/after/current hashes
  match, both executable hashes/sizes match, previous archive exists, build and
  smoke records are consistent. Installer/clean-host/native DPI/target operation was not
  performed. Firmware artifact above is the matching diagnostics candidate,
  not evidence that the live Move XY fault has been resolved.
