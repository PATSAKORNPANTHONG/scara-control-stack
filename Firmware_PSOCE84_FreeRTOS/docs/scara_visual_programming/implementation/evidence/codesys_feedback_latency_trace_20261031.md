# CODESYS SFC feedback latency capture

Studio log from attachment `cef19574-463e-4612-8b2d-ab946b22debd`: during
MOVE_J, source status ages 125/77/28 ms and position age 108 ms were combined
with host receipt age 396 ms, reaching 521 ms and 504 ms. Another run reached
535 ms. STOP followed the existing 500 ms safety gate. PSoC serial separately
contains invalid RTU frames; those events have not been correlated to either
stop. Avoid changing thresholds or treating connection status as freshness.

The new Studio warning `OPC UA slow control read` records generation, elapsed
time for the signature plus frame read, frame-read duration, gateway age and
seqlock retry count when the whole read takes at least 100 ms. It is best-effort
diagnostic only. Existing stale-motion diagnostics provide host receipt age and
raw and effective position/status ages. The warning does not independently
measure UI queue residence or PSoC-to-PLC transport delay. Preserve the complete
timestamped `scara_studio.log`, Studio Messages, and COM3 log for correlation.

For a CODESYS Trace, add the following existing expressions where available:
`Device.Application.PLC_PRG.PositionFeedbackAgeMs`,
`Device.Application.PLC_PRG.Telemetry_Registers[58]`,
`Device.Application.PLC_PRG.Telemetry_Registers[91]`, `[92]`, `[93]`, and
`Device.Application.PLC_PRG.Telemetry_Registers[120]`. Sample at the MainTask
rate or 10 ms if supported. The raw register values and PLC effective age have
different meanings; do not add an assumed sampling period or declare that an
unchanged value is a new sample. Export Trace with the same recording window.

Offline verification: 40 relevant tests passed, including a simulated 140 ms
read without changing the source receipt timestamp. Standalone build verified
with `build_windows_20261031_140223.log`; SHA256
`F51571D391B0B5C28EB3715D09025BE3773A7AD9E26D507472143978B40205CE`.
Previous deployment archived as `deployment.previous_20261031_140220_25216_3e568ddb`.
Target verification pending. No target commands, PLC edits or firmware changes performed.
