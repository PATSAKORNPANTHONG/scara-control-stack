# Sequence Move DONE-to-idle boundary

## User report and evidence

User reports four loop iterations, approximately one completing before Studio
aborts with `Direct service safety gate closed: Direct PSoC motion service is busy`.
Studio confirms a STOP exchange and service disarm, not measured physical stop.

The separate serial capture `decdb919-1e11-45ca-b84e-bf4386b1cb76/Pasted text.txt`
contains920lines with48periodic summaries after Ethernet establishment; logging
is no longer silent in this capture. Timing observations cover22155..109534ms.
There is one watchdog expiry at92462ms (last_valid_ADU92212ms), but no shared
Studio timestamp/run identity ties it to this service-busy abort. Diagnostic
queue drops rise0..452; absence of a logged FC16/MOTION event does not prove no
such request occurred. Do not infer robot completion from SEND_OK.

Saved revision23 was inspected read-only and has inner repeat count2, moves Home
and P1 at60RPM with2000ms waits, outer cycle1. The user's unsaved in-memory tree
may differ, so this is not evidence that four iterations were not selected.
The saved document was not changed.

## Source failure path

The worker event loop emits a qualifying DONE snapshot before publishing its
subsequent `drive_state_changed(...busy=False...)` state. The GUI snapshot handler
ticks the runner. A fresh, matching DONE completes the current block and clears
its motion ticket immediately. A later tick or wait block has no pending ticket,
while the panel can still have cached busy=True; the generic precondition then
aborts the runner's own command at the boundary. Throttled snapshot delivery can
reverse the order, explaining why this is timing-dependent.

## Frozen correction contract

Keep exact session/motion identity and block occurrence ownership while waiting
for the matching service-idle observation after controller DONE. Do not dispatch
the next leaf during that interval. Both DONE-before-idle and idle-before-DONE
orders must work; stale/mismatched/foreign identity or session must not unlock
it. Continue enforcing fresh supported telemetry, armed state, faults and a
bounded timeout with the existing single STOP/disarm path. No blind retry or
global busy exemption. Repeated iterations reuse block IDs and need occurrence
identity to avoid old-DONE reuse.

Implementation and offline verification complete; packaging in progress. Studio-only change; no firmware
source changes, serial/probe/flash, live I/O or robot operations authorized or
performed in this task.

## Additional user requirement: DI live status

User clarified DI means ON/OFF plus freshness and age, not editable damaged
hardware status. Add clearly identified DI1..DI16 values with Fresh/Stale/Unavailable
text and elapsed source age. Retain last values when stale/disconnected without
inventing OFF/zero. Damaged DO policy does not disable DI readback. A valid DI
bitmask0xFFFF means all16inputs ON; validity comes from the quality/age contract,
not rejecting that legitimate bit pattern as a sentinel. This is presentation
only and must not dispatch commands during refresh/language/navigation.

Ownership: di_live_status owns new pure presentation/cache module and focused
tests; Senior integrates its panel patch only after sequence_busy_boundary
releases panel ownership. One final0.1.45 installer build after both integrate.

## Integrated offline evidence — 0.1.45

- Boundary reproduction and focused fix: 22 passed; affected integration: 173 passed.
- Full regression: 1528 passed, 1 skipped in 87.06 s (`tools/scara_studio/build_logs/sequence_di_full_045_20261015.log`).
- DI pure presenter: 23 passed. DI panel integration: 4 passed, including explicit damaged DO1 / normal DO2 fixture (`build_logs/di_panel_damage_fixture_045_20261015.log`).
- Independent Luna/xhigh source audit: PASS_WITH_NOTES; no blocking findings.
- Offline English/Thai 1280x800 Digital I/O captures: all 16 rows visible, 720 px columns fit 748 px viewport, no horizontal/vertical table scrolling, no worker or commands. Images: `di_045_en_1280.png`, `di_045_th_1280.png`.
- Limitation: disconnected DI remains visibly stale, but the stopped freshness timer means displayed age may freeze at the disconnect rendering. Connected freshness updates remain active. No live input, robot loop, firmware flash, or installer execution verified.

## Build and artifact evidence

One 0.1.45 package build passed; 97 before/after source hashes unchanged. Installer: `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.45.exe`, 31,043,782 bytes, SHA256 `C45D0B8846A2D6CBB1E9B8DE99511406142297065EE8CB68FD9CA4CF235AB4F7`.

Portable launcher: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`, 18,334,720 bytes, SHA256 `5FB14C1D4E881AE239870A254DF7C900C180E36E85C966FEB7E8429AA6CF85D5`; distribute its entire folder. Previous deployment preserved at `tools/scara_studio/build_archives/deployment.previous_20261015_190301_15588_59d2cee6`.

Isolated packaged startup passed: alive for 12 seconds, AMD64 Windows GUI subsystem, all 32 SVG hashes match, empty stdout/stderr, no controller connection. Reports: `industrial_ui_045_artifacts_20261015.json`, `industrial_ui_045_packaged_smoke_20261015.json`, and source hash manifests. Independent Luna/xhigh artifact audit PASS: recomputed both sizes/hashes, 97 unique before/after/current source paths match with zero changes/missing files; archive exists. Verification is OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED; actual robot loop and live DI remain TARGET_UNVERIFIED. No new firmware needed for this Studio-only change.
