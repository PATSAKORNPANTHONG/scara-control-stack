# Direct watchdog contract — Studio 0.1.85

## Incident and scope

On 2026-11-01 at 16:22:08, continuous Sequence cycle 14 lost its Direct TCP
connection. Studio logged a 250 ms output lease expiry during FC04 transaction
39359: request elapsed 219 ms, previous FC04 duration 31 ms, and advance gap
219 ms. PSoC subsequently logged `PEER_CLOSE_WAIT` on socket 0 at 6327203 ms;
its own 500 ms watchdog expired at 6327506 ms. This ordering supports a local
Studio lease close preceding the firmware safe action. The logs do not prove
whether the delayed FC04 originated in Windows scheduling, the worker, network,
or PSoC response handling.

Current firmware source: `GATEWAY_PLC_TIMEOUT_MS` is 500 in
`proj_cm33_ns/config/gateway_config.h`. Studio still had 250. The authorized fix
aligns Studio with this deployed 500 ms contract, retains the existing FC04
poll cadence and 100 ms legacy heartbeat interval, strict request-start
anchoring, STOP/disarm priority, late-result
rejection, and the existing freshness thresholds. This is a fixed paired
contract; the current register map does not negotiate the watchdog duration.
Older firmware with a different duration is not validated by this change.

The separate earlier relay socket 4 `SEND_TIMEOUT` incident is outside this
fix. No firmware or CODESYS change, flash, PLC download, robot motion, or live
I/O operation is authorized or performed by this task.

## Progress

| Task | Owner | State | Dependency / evidence |
| --- | --- | --- | --- |
| Timing contract and boundary regressions | executor_direct_lease | OFFLINE_TESTED | 231 passed: service, transport, deadline, and firmware-contract tests. RED before fix and GREEN logs retained. |
| Worker wakeup investigation | executor_worker_wakeup_review | Complete, read-only | Deadline/notifier paths inspected; no missing deadline arithmetic found. Four focused deadline tests and one Qt socket-readiness test passed offline. |
| Integration, version and package | Primary | BUILD_VERIFIED | 263 integrated tests passed; UI mock label updated and its 73 tests passed again. 0.1.85 standalone and Inno installer built successfully. |
| Independent correctness and artifact review | Auditor | PASS_WITH_NOTES | Source and final artifacts reviewed; independently matched both artifact hashes/sizes and all 130 source-manifest entries. No full-suite/install/target claim. |
| Package smoke | Primary | ARTIFACT_VERIFIED | Exact AMD64 EXE stayed alive 12 seconds offscreen with isolated user dirs, no stderr, and matching frozen source hashes. Not an install or target test. |

Evidence directory: `build_artifacts/direct_lease_085_20261101/` relative to the
application root. Previous source snapshots are under its `before/` directory.

The armed FC04 path immediately polls again after completion; it does not wait
100 ms between every FC04. No cadence change is included. A 219 ms advance gap
is compatible with waiting for socket readiness; the incident timer diagnostic
reports about 10 ms lateness, not proof of 219 ms CPU starvation. Worker tests
do not simulate real Windows timer lateness or identify its OS-level cause.

Production diff: watchdog timeout 250 to 500; independent pre-heartbeat cached
snapshot bound 250; dynamic lease text. The polling path, firmware, CODESYS,
register map, and payload-capture repeat fix are preserved. Tests were adjusted
to the new time boundaries rather than disabling expiry or late-result checks.
Tests also assert Studio's timeout equals the current firmware source macro so
future source drift is caught. This is not runtime duration negotiation.

Focused evidence: `red_regression.txt`, `red_contract.txt`,
`test_focused_round6.txt`, `integrated.log`, and `panel_final.log` in the evidence
directory. The earlier known broad-suite stale-position-age assertion failure
(500 ms versus current 700 ms policy) is outside this fix; a clean full-suite
result is not claimed.

## Delivery

- Standalone: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`,
  50,344,960 bytes, SHA-256
  `D93B05D503350A432DE16AC889104C82509E90FFB1316ED070A767C9FB60B3E1`.
- Installer: `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.85.exe`,
  38,185,095 bytes, SHA-256
  `DC772EA2BA4B2FE78C2E726B6BDCDE025C853E91F65588A4E1206662921EA468`.
- Standalone log: `tools/scara_studio/build_logs/build_windows_20261101_164336.log`.
  Full build/installer transcript: `package_build.log` in the evidence directory.
  Installer completed in 34.718 seconds; the existing Inno `x64` deprecation
  warning is retained.
- Previous 0.1.84 deployment preserved at
  `tools/scara_studio/build_archives/deployment.previous_20261101_164335_6608_1192da97`.
- `package_result.json` records startup, architecture, sizes and hashes.
  No installation, clean-host acceptance, packet capture, or robot operation
  was performed. No firmware flash is needed for the currently deployed
  500 ms firmware. Next target check: repeat the original continuous loop
  beyond its previous failure duration and inspect the precise fault if any;
  a future relay SEND_TIMEOUT remains a different incident.
