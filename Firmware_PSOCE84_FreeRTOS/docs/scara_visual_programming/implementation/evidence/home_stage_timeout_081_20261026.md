# Home stage timeouts — Studio 0.1.81 / CODESYS v73

## Behavior

OP17's request timeout is applied separately to pre-HOLD, each selected-axis
configuration read, CMD10 Home/Offset, and post-HOLD. Dispatch, firmware acceptance
and terminal completion share a stage timer; ACK does not restart it. A config
stage includes its existing250ms settle check. Legacy operations keep their
existing timers.

The bridge computes one outer budget:

`min(600000, (selected_axis_count + 3) * requested_stage_timeout_ms + 1000)`.

It passes the original stage timeout to the controller. Studio preserves that
value in the wire request and waits for the bounded outer budget plus2seconds.
For all three axes at60000ms, there are six stages and a361second PLC outer cap.
The overall ten-minute cap can still end a cycle before every stage consumes an
unusually large requested budget. Stage progress never extends that outer cap.

No frame-size/register-map, polling, watchdog,500ms freshness, physical command,
STOP priority or ACK/DONE identity change is included. CMD10 continues to group
physical homing and offset as one firmware operation.

## Verification

- Source-derived PLC timeout checks:7 passed.
- Initial focused Studio Home-cycle checks:24 passed.
- Broad offline Studio run:2244 passed,3 failed in599.70seconds. The four deferred
  PLC-owned SFC suites were excluded as in the delivery scope. This is not a clean
  full-suite pass.
- The three failures exposed existing wall-clock/scheduling dependencies in UI
  tests: a second legacy poll before queued stop delivery, sample age increasing
  during widget construction, and waiting for an armed label already cleared by
  an immediate failed poll. Test-only repairs retain the read-count, freshness,
  safety-state, log and no-cleanup-write assertions.
- A first affected-module rerun exposed two more setup-age dependencies. A current
  synthetic sample is now supplied immediately before ARM in the auto-disarm case;
  the manual-ACK offline Home valid-path case uses a fixed panel clock. Separate
  stale-feedback/cancellation tests remain active.
- Final affected modules (`test_legacy_telemetry`, `test_psoc_direct_panel`,
  `test_codesys_home_cycle`):117 passed in21.85seconds. No application source was
  changed in response to these test timing failures. The broad suite was not
  repeated after these test-only repairs.
- Independent source review:PASS_WITH_NOTES. Independent reviews of both sets of
  test-only changes:PASS_WITH_NOTES; no removed safety assertions.

The first broad run in the restricted host was stopped after its local OPC UA
test-server setup stalled; it is not counted as a complete regression. The next
run retained the offline network guard while using host loopback support. No PLC
endpoint was used by the regression tests.

## CODESYS artifact

One offline build ran in
`Codesys_File/studio_command_service_attempts/20261026_232340_322`.
Compiler:0errors/0warnings; additional checks:0errors. Saved/reopened source,
125-WORD mappings, I/O signatures and native export were verified.

Independent artifact review:PASS_WITH_NOTES. Only the controller and bridge
implementation blobs changed from pinned v72; declarations and device/channel
configuration subtrees are unchanged. Applying the v73 source patch to v72
reproduces both saved implementation blobs exactly. The scripting library emits
an `xmllib` deprecation warning; compiler diagnostics remain clean.

Published project:
`Codesys_File/studio_command_service/PSOC_E84_SCARA_Codesys_v73_StudioCommandService.project`

- Project SHA256:`72F5E8356053594AE2A01957985AFAB0F4A3D87C67CBA6C79CFBBE04E6B651AF`
- Native SHA256:`84A304E8D91015DF0DD81452AB3F1D4CDE96EDCB70EED2F66CFAA9D714C4F77E`
- Report:`Codesys_File/studio_command_service/studio_command_service_v73_build_report.txt`

## Studio packaging

Single standalone/installer build passed. App source inventory:
`tools/scara_studio/tmp/home081_source_manifest.json` (124 files).
Previous0.1.80 deployment was preserved at
`tools/scara_studio/build_archives/deployment.previous_20261026_234642_2640_75dfac83`.
Package build log:`tools/scara_studio/build_logs/home081_build_20261026.log`.

The installer compiler completed successfully in80.766seconds. Isolated offscreen
startup remained alive12seconds with empty stderr; the verifier then closed only
its own instance. Installer version0.1.81 and all124frozen app source hashes were
verified. Smoke report:
`tools/scara_studio/tmp/service0181_smoke_af1142bc8f5044c8bd593dcf8c70d3e2/result.json`.

- Installer:`tools/scara_studio/deployment/SCARAStudio-Setup-0.1.81.exe`
- Installer bytes:38087927
- Installer SHA256:`2DEA9280FB56A6ADD11480BA11C05574182A28F20757C0E3A47A90D24E240BAE`
- Standalone bytes:49920512
- Standalone SHA256:`C96833E6DE71BB96382666D6EB9E05AF094B8F16D40B20A13482BDC77E4F06D4`

Independent final package review:PASS_WITH_NOTES. Both binary hashes/sizes,
five synchronized version sources, installer ProductVersion, all124source hashes,
build logs and isolated smoke report were independently verified. The installer
has a nonblocking deprecated`x64`identifier warning. Standalone Windows file-version
fields are blank; application/installer version sources are0.1.81. No clean-host
installation or controller integration is claimed by the startup check.

## Remaining target issue

The reported PLC reason3 stale-feedback rejection is separate and remains
unresolved by this timeout update. See `home_rejection_freshness_20261026.md` for
raw versus derived ages and the100ms counter/channel timing investigation. Do
not treat this delivery as proof of physical Home completion or a stale fix.

No PLC download, firmware flash, Enable, motion or live output write was performed.
Evidence levels:OFFLINE_TESTED, BUILD_VERIFIED and ARTIFACT_VERIFIED for CODESYS
and Studio; independent package review is complete. Target commissioning remains
pending.
