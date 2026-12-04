# CODESYS primary command socket fault — 2026-10-27

## Observed evidence

User supplied Studio OP17 Home+Offset reports: requests 11, 13, 15 and 17
were rejected with controller reason 6. The PLC allocated sequences 15–18;
raw PSoC accepted sequence remained 14, active command 4 (STOP), state 3,
fault 0. These observations do not prove successful dispatch or Home motion.

CODESYS v73 screenshots show primary `Modbus_TCP_Server` with
`xError=TRUE`, `xInitDone=FALSE`, `ComState=SOCKET_ERROR`,
`byModbusError=TCP_COMMUNICATION_ERROR`, channel index -1. The Status tab
reports CONNECTING and "TCP Port error. Request was not sent"; request
counter 6129 stays fixed while the error counter rises from 412 to 463.
The separate `PSoC_Telemetry_Server` is green. This establishes a failed
primary transport while telemetry remains available, not a particular RTU
axis or Home-command failure.

PSoC logs show cumulative admitted=3035, denied=2, last denial
`lease_or_safe` for socket2/generation10/FC16; current owner inactive,
owner generation zero, rearm=0 and safe_applied=1. These are cumulative
counters and current state, not a timestamped record of each user request.
The log alone cannot prove that every recent request reached admission.

## Source findings

The saved v73 primary device has eight channels. It includes cyclic FC04
IR0/count125 at 40 ms, AO FC16 at 50 ms, PWM FC16 at 20 ms and motion
FC16 at 50 ms. There is no explicit HR48 or HR95 lease channel. Therefore
it is inaccurate to claim there is no periodic write configured: several
are configured, although they cannot run through a failed TCP connection.

Firmware's 250 ms lease supports legacy accepted-control-write renewal.
Plain reads do not renew that mode. Explicit Unit100 FC06 HR95=0x4B41
binds one socket/generation; successful full FC04 reads on that same
connection then renew a live lease. HR95=0x4B44 releases ownership. This
is separate from the PLC bridge's OPC UA ARM flag. Do not add an automatic
KA loop or weaken the watchdog to conceal the transport failure.

The v73 bridge checks telemetry freshness, controller state and identity,
but has no primary Modbus device readiness input. Thus usable telemetry
can conceal an unavailable command transport. The earlier physical report
of a tiny move followed by Cycle complete is not reproduced or explained
by these later error screenshots alone. No false-DONE root cause is claimed.

## Narrow v74 source candidate

Bind a default-false `CommandTransportReady` input to primary device
`xInitDone AND NOT xError`, while retaining the separate telemetry input.
Reject acquisition/ARM/new non-STOP controller actions when it is false.
On a primary transport falling edge, retire active work, invalidate state
grants, request priority STOP and remain disarmed after reconnection.
No firmware, register layout, Home timeout or device channel change.

Automatic error confirmation/reconnection is deliberately not implemented:
the existing cyclic output buffers need a separate replay-safety design.
The standard driver supports rising-edge `xConfirmError`; resetting it
alone is not proof of safe recovery or delivery of a physical STOP.
Reference: https://content.helpme-codesys.com/en/CODESYS%20Modbus/_mod_lib_modbustcpslave.html

## Evidence level and next gates

SOURCE / OFFLINE_TESTED only until real CODESYS compilation and reopening.
Initial focused source/model regression: 28 tests passed (v72/v73/v74 plus
program binding). The state model is not IEC execution or hardware evidence.
After the final permission/dispatch gates, the same 28 tests passed; the
newline-preserving binding change was checked with the 8 focused v74 tests.
Composing both v74 patches on the saved v73 native source passes existing
v72 cycle and v73 timeout assertions. Builder Python syntax and guarded
PowerShell syntax checks pass; these are not CODESYS compiler results.
Tooling pins match the final bridge/binding source hashes. No new `.project`
or installer has been built or published in this investigation.
Independent review and any amendments are recorded in the session delivery.
Final independent review found no remaining scoped bridge-source blocker;
overall verdict BLOCKED because there is no compiled/reopened v74 artifact.
The reviewer explicitly leaves driver-level reconnect/output replay unverified.
No PLC download, firmware flash, drive enable, motion or output writes.
The attempted read-only OPC UA inspection was cancelled without acquiring
a session or sending any control request; live command-channel diagnostics
still require target verification.

Before any offline build, protect the user's v73 project with unsaved changes
shown in the screenshot: require a saved/closed IDE and run the guarded
builder. Preserve v73. Do not call v74 a socket-recovery or physical Home fix.

## Offline v74 build — 2026-10-27

The user confirmed the IDE was closed. The first restricted attempt
`20261027_124500_348` exited 1 before ScriptEngine with empty logs and no
artifact. The one-time unsandboxed retry initially stopped at preflight:
the IDE guard erroneously matched `CODESYSControlService` and
`CODESYSControlSysTray`, which are the runtime and tray, not the IDE. The
guard now checks the exact `CODESYS` process name, as used by the verified
v73 launcher, while preserving both preflight and immediate pre-launch checks.
Neither runtime process was stopped.

The next guarded offline attempt `20261027_124733_972` completed with
`Compile complete -- 0 errors, 0 warnings`, additional checks 0 errors,
clean save/reopen, POU verification, and unchanged device/mapping readback.
Project SHA256 `f7c9e542df70b003e465b96692b0dfa0985345679a7bb03440e74a6657c91125`;
post-reopen native SHA256 `05b42a801de3d155bf16bc93e86bd11d6d42cf0f36a77b145735bc8d871f0635`.
This is BUILD_VERIFIED / ARTIFACT_VERIFIED. Independent artifact audit:
PASS_WITH_NOTES, based on compiler/reopen records, published project and
native hashes, exported binding and abort source, and the revised IDE guard.
Driver-level cyclic-output replay and physical STOP remain unverified.
The verified project, native export and report were copied without overwrite
into `Codesys_File/studio_command_service/` and their hashes matched the
isolated attempt.
No PLC login/download, board flash, motion or output command was performed.
The candidate does not fix the underlying TCP reconnect issue or establish
that Home+Offset completes physically.
