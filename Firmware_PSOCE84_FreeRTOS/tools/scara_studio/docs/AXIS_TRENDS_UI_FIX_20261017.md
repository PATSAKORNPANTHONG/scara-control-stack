# Direct PSoC Trends: current and readable chart layout

## Scope and cause

The deployed 0.1.51 Trends widget painted four chart bands across its whole
rectangle while Qt placed the toolbar, legend and note as children inside the
same rectangle. The drawing and child layouts had no shared geometry contract;
titles, values and prose could overlap. Current was omitted from that widget.

The correction gives each metric a layout-owned title/readout header and a
dedicated child canvas. Only the canvas draws chart axes and curves. A single
scroll viewport contains the charts: current spans the full row, then speed /
command speed and encoder / position error form two columns at widths >=920
logical pixels. Narrow viewports use one column. Details are collapsed by
default; the window, pause and clear controls are outside chart space.

## Telemetry contract

- No new polling, workers, controller commands or firmware/register changes.
- INA1/2/3 map to J1/2/3 drive supply current. Signed IR32..37 represent microamps
  (mA x1000); displayed amperes divide by 1,000,000.
- A current sample requires valid/calibrated quality, no overrange/stale flag,
  fresh status/value/age words and effective source age below 500 ms. Current
  quality is independent of motor status/position quality. Unavailable is a gap.
- Drive RPM/encoder retain their existing freshness gates. Position error and
  command RPM use published Studio request references only while fresh schema,
  accepted-sequence and command-code words match that request. Command speed
  additionally requires a fresh DISPATCHING/EXECUTING state. Home seek RPM is
  unavailable in the current map. The Details text explains this limitation.
- A UI-only 250 ms timer expires live readouts when frames stop for 500 ms and
  advances the live time axis, leaving a visible gap after the last sample.
  Pause/disconnect deliberately retain the historical display.
- Pause freezes display while bounded collection continues; Clear history keeps
  the current command reference; starting a session clears references/history.

## Ownership and progress

| Work | Owner | State / evidence |
|---|---|---|
| Production chart layout/current/localization | Senior | Source complete |
| Focused tests and visual matrix | Luna/xhigh Executor | Complete: 35 tests pass; synthetic screenshots inspected |
| Independent read-only review | Luna/xhigh Auditor | PASS_WITH_NOTES: source/offline visual scope, no blocking findings |
| Version/package integration | Senior | Complete: 0.1.52 standalone/installer BUILD_VERIFIED; artifacts hashed; packaged startup passed |

Integration checkpoint: 46 navigation/workspace/dispatch/packaging/runtime tests
passed in 19.57 s. An earlier native crash was reduced to a string attribute
named `metric` shadowing the Qt `QPaintDevice.metric` virtual method. Renaming
it `metric_key` fixed styled construction/show/resize; the crash logs are kept
in `build_logs/axis_trends_integration_0_1_52_20261017.log` and
`build_logs/axis_trends_navigation_0_1_52_20261017.log`. Viewport reflow is queued
after the Qt resize transaction to avoid recursive layout mutation.

Existing broader regression limitations are recorded in
`MOVE_XY_COORDINATED_VERIFICATION_20261017.md`; they must not be reported as a
successful full regression for this change. All work is offline.

## Final source/offline evidence

- Focused module: **35 passed in 2.39 s**; log at application-root
  `build_logs/axis_trends_focused_0_1_52_20261017.log` (two directories above
  the Studio project). Covers signed/zero current conversion, quality and
  per-word/source freshness, no-frame expiry, pause/history/session behavior,
  sequence/schema/command matching, realistic HOME_OFFSET panel forwarding,
  and nonoverlap/text-fit geometry.
- Final navigation/workspace/simple Direct dispatch/packaging/runtime run:
  **46 passed in 19.04 s**; Studio-project
  `build_logs/axis_trends_integration_0_1_52_verified_20261017.log`.
- Visual script: `tmp/axis_trends_visual_check.py`; manifest
  `tmp/axis_trends_ui_review/evidence.json`. English/Thai at 700/1100 logical px
  widths with verified actual 10/14 pt fonts; integrated 1280x800, 1366x768 and
  1705x1066 app-shell screenshots. The final 1705 preview includes the 300 px
  Properties dock and collapsed Details. Narrow views scroll vertically.
- Windows fonts were registered only in the offline verifier because Qt's
  offscreen font lookup initially yielded missing glyphs. No system font or
  production theme modification was made. ASCII series markers avoid missing
  box-drawing glyphs. The screenshot renderer reports 96 logical DPI.
- Independent Luna/xhigh read-only audit: **PASS_WITH_NOTES** for source,
  focused evidence and synthetic visual review. Native Windows 125/150% DPI,
  installer execution and robot behavior are not covered by this review.

## Package delivery

Standalone and installer 0.1.52 built successfully using the existing pinned
Python/Nuitka/MSVC/Inno workflow. All 99 tracked source/data/metadata hashes
matched before and after the build; bundled calibration matched source. The
AMD64 GUI executable remained alive during a 12-second isolated/offscreen
startup, with empty stdout/stderr. The installer was built and version/hash
checked, not executed. Exact artifact sizes, SHA-256, logs, prior-deployment
archive and smoke evidence are recorded in `../PACKAGING.md` (0.1.52 entry).
Evidence is **OFFLINE_TESTED / BUILD_VERIFIED / ARTIFACT_VERIFIED**, with no
target operation or clean-host installation claim.
