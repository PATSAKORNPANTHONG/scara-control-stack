# Automatic payload capture repeat fix — Studio 0.1.84

## Scope and cause

Direct PSoC automatic payload capture on Move Z. A first run succeeded; a second
run on the same TCP connection tried a new tag session without clearing the
previous owner's session. The firmware rejected its FC16 metadata write with
exception 6. The later peer close/watchdog event was a consequence.

The native reproduction uses the production Modbus server/map through the
existing stream-scheduling test fixture. It reproduces the second-session
rejection and confirms that same-owner CLEAR followed by a new capture session
is accepted. This is offline evidence, not a device test.

## Implementation

Owner: payload_repeat_fix Executor; primary owns integration and packaging.
For a fresh runner/shared SFC context, if its first tag operation is automatic
Move Z capture, queue one private CLEAR when execution reaches that capture.
Wait for the ordinary correlated action result before sending the picking tag
and Move Z. A failed CLEAR aborts; no automatic retry or later motion dispatch.
Multiple captured moves, repeats, sequence cycles, and SFC children retain their
shared session and increment trial IDs. Explicit authored tags and unannotated
Move Z keep their existing behavior. No firmware, PLC, register-map, watchdog,
freshness threshold, or user recipe edits are included.

## Progress and evidence

| Work | Owner | State | Evidence / next step |
| --- | --- | --- | --- |
| Reproduce retained-session rejection | Primary | OFFLINE_TESTED | `build_artifacts/payload_repeat_20261101/result.txt` |
| Runner fix and regression tests | Executor | OFFLINE_TESTED | 180 tests passed including payload transport; `focused.log` in the evidence directory |
| Broad regression | Primary | Incomplete | Initial full run stalled after 1008 result characters and was interrupted. Bounded `-x` rerun: 318 passed, 1 failed in old signed-feedback test expecting age 500 ms to be stale against current 700 ms policy. No full-suite pass claimed. |
| Independent review | Auditor | PASS_WITH_NOTES | End-to-end runner, transport revision rewrite/readback, and firmware admission reviewed. Notes retain incomplete full-suite and hardware evidence. |
| Windows package | Primary | BUILD_VERIFIED | Standalone and Inno installer built successfully; 9 packaging tests passed. Previous deployment archived at `tools/scara_studio/build_archives/deployment.previous_20261101_153413_12064_04e4b39f`; retry log `package_build_retry.log`. |
| Package startup | Primary | ARTIFACT_VERIFIED | AMD64 executable stayed alive 12 seconds with isolated APPDATA/LOCALAPPDATA, offscreen Qt, empty stderr; frozen source hashes matched. `package_result.json`. No installation or target test. |

Evidence directory: `build_artifacts/payload_repeat_20261101/` relative to the
application root. `regression_first_failure.log` contains the actual failure.
The broad test's stale-age assertion is outside this fix; it was not weakened.

## Built artifacts

- `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`:
  50,344,960 bytes; SHA-256
  `6714C36221F72769A5B755046E4256520629AEDC752907EDD2876A8368D6ED8F`.
- `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.84.exe`:
  38,186,490 bytes; SHA-256
  `1B08898B004771AB83E543217F008579EAF9C392AF23591AA5D263F765835754`.
- Standalone log: `tools/scara_studio/build_logs/build_windows_20261101_153413.log`.
  Full build/installer log: `package_build_retry.log` in the evidence directory.
  Inno warning: existing deprecated architecture identifier `x64`.
- Runtime, pyproject, Inno version, installer guard and egg metadata are 0.1.84.
  No package path scan or clean-host/install test is claimed.

## Target validation still required

After installing/running the new package, use the same Direct PSoC connection
to run the existing captured Move Z sequence at least three times. Check one
initial CLEAR per fresh run, successive capture metadata acceptance, correlated
Move Z completion, and CM55/DEEPCRAFT labels. No flash, PLC download, drive enable,
robot motion, live output writes, or hardware connection were performed here.
