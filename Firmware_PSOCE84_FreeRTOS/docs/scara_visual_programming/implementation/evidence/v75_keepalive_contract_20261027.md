# Proposed CODESYS primary-socket keepalive — source prototype

This is an offline design and prototype, not a deployed fix. The v74
project remains the verified baseline; the current board's exact firmware
build and KA capability must be checked on target.

1. Preserve the 250 ms PSoC watchdog and the existing stale-feedback and
   STOP gates. OPC ARM is a distinct owner/session/request, not a retry of
   an earlier command.
2. On a validated explicit ARM only, issue one Unit100 FC06 HR95=0x4B41
   with the standard CODESYS `IoDrvModbusTCP.ModbusRequest` using the same
   `Modbus_TCP_Server` instance that executes the IR0..124 FC04. Wait for
   a fresh matching transaction result and a timely full FC04 before
   publishing armed. A configured FC04 period is not proof of completion.
3. FC04 can renew only the exact PSoC socket/generation owner and only a
   still-live lease. Separate telemetry reads do not count. Do not emit KA
   cyclically or automatically on reconnect.
4. Explicit DISARM sends one HR95=0x4B44 only if its ordering is known.
   Session loss or STOP prevents new motion. KD success is not by itself
   proof of physical drive state; correlated stop/feedback rules remain.
5. A late/aborted/timeout/error after dispatch has an unknown outcome. A
   local `xAbort` cannot retract already transmitted KA. Latch UNKNOWN,
   invalidate the attempt, stop all full-map reads on the owning connection,
   retire that exact socket, and wait for independently established SAFE
   before allowing a new explicit ARM. No automatic reconnect/replay grant.
6. Coordinate with existing cyclic AO/PWM/Motion mappings. Recovering a
   device must not send stale buffered outputs or a previously queued motion.
   Driver-level buffered-output behaviour is not established by v74 tests.

An independent source review located the CODESYS `ModbusRequest` pattern
and the official `ModbusTCPSlave.Enable` property. Native v74's root Device
DriverInfo includes `EnableDiagnosis=True`, a documented prerequisite for
that property, but this does not prove its availability in the runtime or
that toggling it retires pending writes and prevents cyclic replay. Test the
device property and exact timing in a disposable offline project and a
non-actuating test environment before wiring it into any control path.
The native symbol `Modbus_TCP_Server` has type
`IoDrvModbusTCP.ModbusTCPSlave_Diag`. An independent review identified
`Enable=FALSE`, `ComState=OFF`, `xBusy=FALSE`, and optionally
`iChannelIndex=-1` as candidate observations; documentation does not state
that this tuple proves all queued writes are gone. Network and PSoC
observation is needed to confirm socket retirement and absence of FC04.
Official reference:
https://content.helpme-codesys.com/en/CODESYS%20Modbus/_mod_lib_modbustcpslave.html

Direct Studio keepalive tests were run offline with the project test runner:
3 passed, 168 deselected. These test KA/full-FC04/KD in Direct mode; they do
not execute PLC Structured Text, validate a CODESYS TCP channel, or prove
the deployed PSoC binary implements the source's capability.

Standalone `FB_PrimaryLeaseTransaction_v75.st` and an offline model were
prepared; they are not connected to the v74 project. Independent review
found a same-scan abort/start issue; the source now gates both FC06 dispatches
on NOT xAbort, and its focused model suite passes 12 tests. The auditor's
bounded source review was PASS_WITH_NOTES for FC06 only. A later standalone
revision adds preflight and post-KA full-map FC04 checks. Independent review
found stale request-token replay and an unproven socket identity. Strictly
increasing request generations now reject replay and wrap within one block
lifetime; 18 model/source tests pass and the replay source review passed with
notes. Identity across PLC restarts and the caller-provided transport generation
still require evidence. These tests are not IEC execution or an integrated keepalive
proof. Actual compilation and safe socket quiescence remain unverified.
