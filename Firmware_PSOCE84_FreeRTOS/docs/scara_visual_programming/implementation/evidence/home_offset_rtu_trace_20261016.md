# Home + Offset RTU trace — 2026-10-16

## Change

Extended the firmware's deferred motion trace with a snapshot of the RTU
transaction that failed during a motion command. The trace now carries a
boot-local RTU transaction ID, bus owner, outcome reason, Unit/function from
the existing motion record, baud rate, expected and observed response length,
TX-complete and RX observations, response span, and the maximum interval
between RTU worker calls. Existing motion trace fields retain the motion
sequence, phase, and axis.

The new timings are scheduler-tick observations. They are not logic-analyzer
timestamps or precise first-bit/last-bit wire measurements. Diagnostic output
remains deferred until the motion trace drain is safe; it does not print each
successful background poll.

## Verification

- `make build CONFIG=Release` completed for `proj_cm33_s`, `proj_cm33_ns`, and
  `proj_cm55`; all toolchain validations passed.
- Combined image: `build/app_combined.hex` (1,065,451 bytes).
- SHA-256: `A55C69A96EEE12BE7EBA922210FF7311F69D06CBC54FF0C9CB35DD59D9E74C84`.
- Full build output: `home_offset_rtu_trace_build_20261016.log`.
- No target was connected and no firmware was flashed. Runtime trace behavior
  remains unverified on the controller.
