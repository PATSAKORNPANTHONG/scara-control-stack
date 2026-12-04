# PLC-owned SFC interface — T9 working design

Status: SOURCE investigation and design, not a frozen or implemented protocol. No capability bit is enabled by this document. The current Studio candidate executes no physical SFC and the current v69 project does not execute a PLC-local SFC.

## Existing interfaces to preserve

`GVL_SCARA_OPCUA_CONTROL` V1 remains the manual/count-control interface: `InterfaceSignature STRING(48)`, `Request[0..31] WORD`, `CommitId UDINT`, `Heartbeat[0..3] WORD`, `StopId UDINT`, `Frame[0..159] WORD`. Its 125 raw input words occupy Frame16..140. Request CRC32 covers words0..27 and is stored high-WORD-first at28..29. This is not a chart upload interface.

The legacy visual-program interface is separate. Its 64-WORD status frame and flat image validator cannot silently become an SFC protocol. Its program store accepts40..6160 WORDs, chunks up to120 WORDs, and validates magic0x5052/schema1 with size16+24*instruction_count. These bounds do not establish an SFC graph capacity. Do not enable its disabled sequencer/action-adapter flags as a shortcut.

## Ownership and STOP requirements

- Use one existing `FB_RobotCommandArbiter` for MANUAL/AUTO ownership and STOP latch. New PLC SFC must be the only AUTO acquisition/action producer. Current AUTO acquisition is disabled; it is not a tested execution path.
- Manual UA session-open currently sets ownership before `ManualPermitted`; actual operation dispatch checks permission later. The arbiter acquires on an edge. The new integration must reject/defer manual session admission while AUTO owns the controller and handle release/new admission explicitly. It must not leave a manual session apparently owned after an unsuccessful ownership edge.
- Do not use the manual OPC UA session mailbox as an internal automatic action producer. The new automatic count-action seam must own and correlate its downstream request through the controller/arbiter, while manual actions remain blocked.
- Existing manual heartbeat ownership expires after elapsed>1000ms. Its U32 token uses ordinary greater-than comparison, not wrap-safe serial ordering. Define SFC heartbeat/session-loss semantics separately; do not assume wrap behavior or substitute PLC scan count for client heartbeat.
- The uncorrelated `StopId` fallback is not terminal STOP evidence. A PLC SFC STOP result must retain run/action/request/firmware identities and use the existing correlated STOP monitor's conditions, including exact sequence, DONE/no faults, acknowledgement mask7, STOPPED axes and fresh feedback. An unknown result retains its unresolved outcome and must never trigger an automatic retry/resume.
- A PLC lease timeout can request STOP only while its task runs. MainTask watchdog is disabled in the baseline; before AUTO is enabled, define and verify task/runtime-stall detection and the external safe reaction. In particular, demonstrate that independent cyclic communication cannot keep an output lease alive after application-task progress stops. Do not claim the existing firmware watchdog or UA lease alone proves this case. Any fault-injection test needs separate target authority.

## DI coherence gate

Map8 producer identity is already defined in `SFC_DI_Source_Identity_Contract.md`: IR4 image, IR6..9 PSoC boot nonce, IR10..11 acquisition sequence, IR12..13 acquisition timestamp, IR14 flags, IR15 source schema, IR71 quality, IR80 map version and IR90 source age. Preserve all of these from one complete source image. PLC boot, client session, frame publication generation and DI acquisition identity are distinct.

The canonical v69 native artifact maps `Telemetry_Registers[0..124]` through one FC04 offset0/length125 channel. It contains one serialized cyclic MainTask at10ms/priority1; task watchdog is disabled in that artifact. The telemetry client's IoDrvModbusTCP DriverInfo declares `NeedsBusCycle=True` and `NeedsBusCycleBeforeRead=True`; its explicit bus-cycle task string is empty, task GUID is zero and I/O update task is unset. A parent node's `NeedsBusCycle=False` must not be attributed to this client. Mapping update mode is `OnlyIfUnused`. These facts do **not** prove that this driver publishes all125 WORDs atomically before `PLC_PRG`.

Before physical DI guards can open, establish the installed IoDrvModbusTCP/runtime's actual input-image update semantics and task binding. A local full-array copy at the start of MainTask should be the sole per-scan consumer image, but that copy alone cannot prove atomic driver publication. Do not splice legacy FC02 `DI_Bytes` with separately polled age/quality. Keep DI capability closed until the binding/coherence evidence and source age bounds exist. Generic CODESYS task guidance is insufficient as proof for this exact driver and target.

## New interface direction

The existing `FB_RobotActionAdapter` is Cartesian: MOVE_POSE divides its signed arguments into cm/mm and its Z intent divides by1000. It has no encoder-count target opcode. A new automatic count seam must explicitly carry signed DINT targets forJ1/J2/J3, per-axis UINT RPM, acceleration and U32 timeout, plus run/Step-visit/action correlation. The existing **manual** UA op13 demonstrates count-domain validation (selected-axis speed1..3000RPM, acceleration1..255, timeout1..600000ms, enable/reference/config checks, and terminal freshness checks) and high-WORD-first targets in request8..13. The count-admission branch itself still needs the explicit freshness prerequisite described below. Reuse controller checks through a separate AUTO admission lane; never send count values into the Cartesian adapter or borrow manual UA ownership/session tickets.

The final count-action layout must explicitly encode AxisMask (count XY selectsJ1/J2, Z selectsJ3), selected/unselected target and speed semantics, signed DINT high-WORD-first representation, existing calibrated joint/Z count limits, and every correlation identity. Proposed wire policy is zero for unselected target/speed fields and no command to unselected axes; this still requires validator/controller review before freezing. Reject out-of-range values rather than silently clamping them. Acceleration is the existing drive parameter code1..255, not mm/s². Sequential downstream RTU writes do not guarantee simultaneous drive starts or synchronized arrival.

Introduce a separate versioned `GVL_SCARA_OPCUA_SFC` on the existing OPC UA endpoint, retaining the manual V1 GVL unchanged. Its contract must distinguish PLC boot, client session, upload transaction, chart revision/hash, request, run, Step visit, action and firmware command identities. Upload acceptance, committed image, admitted run, controller acceptance and terminal completion are separate states.

The image must have its own magic/schema/validator, bounded Step/action/transition/guard counts, explicit-priority branches and deterministic CRC32 over big-endian WORD bytes. Count points are resolved without mm conversion. Unsupported constructs or PLC limits must reject the chart before upload/start; never truncate to legacy flat-image capacity or advertise the host JSON maximum as PLC capacity.

Freeze exact image rows, capacities, request/status layouts and timeout bounds only after the automatic encoder-count action seam and DI snapshot binding are reviewed. Add no raw TCP protocol and no automatic backend fallback. Initial PLC capability remains false through source/build/readback; commissioning is a separate explicit gate.

## Authoritative evidence and remaining work

### Reviewed prerequisite for the AUTO count lane (proposal, not frozen)

The source review identifies a bounded internal seam before graph-image encoding: a nonzero UDINT tuple `(RunId, StepVisitId, ActionId, DispatchId)` scoped to explicit PLC boot and SFC session identities; `AxisMask` WORD; three signed DINT encoder targets; three UINT RPM values; acceleration as the existing UINT drive code; and UDINT timeout milliseconds. Initially accept only mask3 (J1/J2) and mask4 (J3). Zero unselected wire target/speed fields, then explicitly substitute current counts inside the common controller admission path. Preserve reference, enable, calibration/configuration, compensated J2 and joint/Z-limit checks, and add an explicit freshness predicate to the common admission seam. This proposed wire policy still requires implementation review; no simultaneous-start/arrival guarantee follows from it.

Follow-up source review found that the controller's manual OP13 count-admission branch (`FB_SCARA_Controller_OPCUA.st`, roughly1959–2012) does not itself consult `ActualPositionValid`/feedback age, although freshness is checked in terminal evidence and may be checked by upstream callers. Do not claim that this controller branch already rejects stale admission. AUTO must explicitly validate fresh selected feedback before normalization and commit. The existing `UAEnabledMask`/`UAEnableKnownMask` are bridge/this-session inputs, not an owner-neutral AUTO enable authority; define a verified AUTO source rather than setting UA flags to satisfy admission.

Implement a side-effect-free `PrepareCountMove(request, controller_state)` before the single command commit. It returns either rejection/reason or normalized targets/speeds; it allocates no sequence and writes no motion image. Its state includes online/reference/released/enable-known/enabled masks, controller idle/fault/pending/sequence/STOP state, calibration/limits/J2 compensation, and explicit feedback freshness. After grant and validation, commit once through the existing command selector and latch the full boot/session/run/visit/action/dispatch ticket with allocated firmware sequence, expected command1, mask and RTU-request baseline. Define StepVisitId/DispatchId explicitly: the old flat sequencer exposes RunId/ActionId but does not provide these graph visit identities. A wrapped WORD firmware sequence alone cannot identify an SFC action.

Responses must echo the complete ticket and controller-allocated firmware sequence/command/mask, with admission and terminal completion separate. An identical ticket/payload returns existing status without reissue; changed payload under the same ticket rejects. Unknown completion never becomes a fresh retry. Reuse controller count checks and terminal evidence through a common admission lane; do not duplicate them in a chart adapter, reuse Cartesian arguments, or impersonate a manual UA session.

Acquire AUTO in two phases: validate availability, pulse the existing arbiter, and acknowledge admission only after observing Owner2 and AutoPermitted. Rejected acquisition rolls back its pending session. Manual session-open needs equivalent pending/grant/rollback behavior before AUTO can be enabled, because the current bridge can mark a session active before its acquisition edge is granted. Retain ownership through pending action and STOP/disarm; unconfirmed STOP stays unresolved. Preserve the owner-independent STOP latch and existing correlated STOP monitor rather than adding a second completion rule.

Canonical v69 readback confirms the concrete scan ordering: PLC_PRG calls
`VisualRuntimeBridge` before `fbScaraUAControl`. The UA bridge computes
`ManualRequestPending := OwnerActive` before handling a newly received op1,
then sets `OwnerActive := TRUE` and `ResultLocal := WORD#2` in that handler.
Its same-scan session success therefore precedes the corresponding acquisition
being observed by the arbiter. Later command dispatch remains gated by the
actual `VisualRuntimeBridge.ManualPermitted`; session success must not be
reinterpreted as that grant. The canonical artifact still has
`CommandArbiter.AutoAcquire := FALSE`. Before adding AUTO, introduce a pending
session state, grant-correlated admission and rollback/rearm semantics rather
than reusing this immediate success path. Exact extra arbiter inputs and the
request-LOW interval are still under source review; no caller is changed by
this design note.

The next bounded admission implementation must represent
`IDLE -> WAIT_MANUAL_GRANT -> ROLLBACK_QUIET`. WAIT retains the exact pending
Start ticket, publishes existing in-progress result1, remains disarmed and
not OwnerActive, and asserts the request only for that candidate. Success2
requires actual Owner1, ManualPermitted, no STOP, and evidence of a new grant
after the captured admission state. Exported owner/STOP state plus an arbiter
grant epoch is the preferred review direction; a permission BOOL alone is
insufficient. Rejection cancels the candidate and holds request LOW for a full
scan before retry, because the actual arbiter uses R_TRIG. An already acquired
owner must still complete existing safe release/idle processing before AUTO
can acquire it. Both simultaneous acquire edges should reject explicitly.
These are required semantics, not a claim that the new wiring exists.

Before freezing the extra inputs, trace UA StopId/op7 and lease-loss STOP
through the actual controller and StopMonitor. Simply OR-ing a new event into
the arbiter STOP input is insufficient if the monitor supplying StopConfirmed
never observes that event. Pending admission must cancel on that same STOP
without introducing an independent confirmation rule. Pending deadline,
grant-epoch wrap behavior, legacy manual ingress exclusion and abandoned
client/reconnect handling remain part of this implementation prerequisite.

### Bounded ownership-evidence slice A (internal contract frozen)

The shared arbiter will expose `OwnerEpoch : UDINT`, initially0, incremented
only when Owner actually changes, including release/confirmed-stop clear.
Increment skips0 on UINT32 wrap (maximum goes to1). A rejected request or
repeated same-owner request does not increment it. STOP handling retains
priority; simultaneous rising ManualAcquire and AutoAcquire reject both with
the existing reason5 and retain the current owner. Existing single-acquire,
release and fresh-low-to-high StopConfirmed semantics remain unchanged.

The visual bridge exports actual `ArbiterOwner`, `ArbiterOwnerEpoch`,
`ArbiterStopLatched`, `ArbiterStopActive`, `ArbiterStopConfirmed` and
`ArbiterRejectReason`, plus `StopMonitorActive`, after its single monitor/arbiter
call. `ArbiterStopActive` mirrors the arbiter's StopRouted latch;
`StopMonitorActive` separately mirrors StopMonitor.Active, while
`ArbiterStopConfirmed` mirrors StopMonitor.StopConfirmed. Do not conflate the
latched STOP route with a monitor that is still awaiting terminal evidence.
These are internal
readbacks, not new OPC UA fields, permission overrides or a session grant.
No UA admission consumes them in slice A; AUTO acquisition stays FALSE.
The later WAIT state must capture owner0/epoch and accept only the next exact
epoch with owner1 (or owner2 for AUTO), coherent STOP state and the same pending
ticket. Epoch alone never authorizes a command.

Slice A must have a pure scan reference and deterministic edge/STOP/wrap cases,
source review and an isolated compiler/readback probe. It cannot close the
pending-admission or fallback-STOP gaps described below. Source, compiler,
execution and target evidence remain separate.

### STOP routing evidence before ownership integration

Canonical v69 source inspection distinguishes these existing paths:

| Cause | Existing confirmation path | Session/arbiter consequence |
|---|---|---|
| Exact-session UA op7 | Controller UA ticket, final CMD4 sequence/mask and fresh stopped feedback; bridge correlates the same session/request | Manual session remains active; do not silently revoke it through a fallback-release path |
| Changed UA StopId | PriorityStopPulse into controller StopAll; no shared StopMonitor start | UA OwnerActive is retained; no correlated shared-arbiter release proof |
| UA owner lease expiry | PriorityStopPulse into controller StopAll; no shared StopMonitor start | UA OwnerActive clears; logical controller idle alone must not permit AUTO after an unconfirmed STOP |
| Visual SessionGuard STOP | Existing StopMonitor captures a new CMD4, observes STOPPING then stopped/fresh/all-axis safety evidence; seven-second deadline | Arbiter STOP latch can clear Owner, but UA session currently receives no revocation notification |

`LegacyBusy` currently combines controller Busy, CommandPending and HomePhase;
it is not the StopMonitor's correlated terminal/freshness proof. The current
PLC call order sees a newly generated UA priority pulse only after the visual
monitor/arbiter call. A queued fallback event therefore needs a captured
pre-STOP sequence, an identity and explicit consumption before that existing
monitor can evaluate it safely. A naïve OR into the arbiter would leave its
confirmation source unrelated to the new event. Preserve the existing monitor
and exact op7 contract; fallback/global STOP must cancel pending admission,
hold ownership on failure, and reconcile revoked UA session state on confirmed
owner clear. These gaps are a blocking prerequisite for enabling AUTO, which
remains disabled. No production STOP wiring has been changed by this review.

Required offline cases before freezing: simultaneous MANUAL/AUTO admission and rollback; duplicate/changed-payload tickets; old boot/session/run completions; selected/unselected count encoding and boundary validation; stale/unhomed/unknown-enable/config-invalid rejection without command commit; ACK versus exact terminal completion; STOP from every pending state. PLC-task stall reaction and actual driver publication coherence remain separate target prerequisites, not facts established by these offline cases.

### Count preparation reference model under development

A subsequent ST review requires explicit fault-evidence validity in addition to the WORD code: an unwired zero-default code must not mean healthy. The candidate will require `fault_evidence_valid` / `FaultEvidenceValid`, with the ST input defaulting FALSE. Before XY arithmetic, the shared candidate envelope requires counts-per-degree at least1e-18 and absolute compensation ratio at most1e18. With signed DINT inputs, differences are at most4,294,967,295 counts, compensation is below4.3e27 and the largest divided candidate is below4.3e45, avoiding LREAL overflow before result validation. These conservative candidate-only bounds do not alter existing manual controller admission. Source implementation, focused cases and re-audit must establish parity before compiling or wiring this seam.

A pure Python reference model is the next bounded prerequisite, not a PLC implementation or wire interface. Its immutable request carries the six positive UINT32 identities (PLC boot/session/run/Step visit/action/dispatch), exact mask3 or4, signed DINT targets, UINT RPM, acceleration code and timeout. Its explicit controller-state input supplies current counts, selected feedback ages, reference/online/released/verified-enable masks, AUTO grant/STOP/pending/idle/config state, a WORD fault code, explicit sequence readiness, and calibrated J1/J2/Z limits. It must reject any nonzero fault code, a sequence that is not ready, a selected age of500ms or more, missing evidence, unknown enable authority, wrong identity, nonzero unselected wire fields and nonfinite calibration. Missing or malformed fault/sequence evidence must not be replaced with zero/ready. It performs only validation/normalization; no sequence allocation, mutable cache, socket, command write, heartbeat or ownership grant occurs.

The model's state is supplied by test fixtures until an authoritative PLC AUTO enable-evidence source and coherent driver snapshot are implemented. `enable_authority_valid` must eventually be derived from actual evidence bound to the current control ownership/session and PSoC boot identity, with invalidation on reboot, disconnect, stale/unknown driver state and loss of evidence. It is not permission to copy manual-UA masks or trust a UI boolean. The source and invalidation policy are still unimplemented. Setting a fixture boolean does not prove those sources exist. Reference tests can establish the arithmetic and rejection contract; they do not prove ST execution, target timing, duplicate-ticket replay handling, actual ownership arbitration or downstream terminal completion. Those remain required T9–T11 work before capability can open.

- `Codesys_File/opcua_control/GVL_SCARA_OPCUA_CONTROL.st`, `FB_SCARA_OPCUAControlBridge.st`: current mailbox, CRC, raw frame, lease and session admission.
- `Codesys_File/visual_programming/FB_RobotCommandArbiter.st`, `FB_RobotStopMonitor.st`, `FB_RobotProgramStore.st`, `FB_RobotCompiledImageValidator.st`: existing ownership/STOP and flat-image limits.
- Canonical `Codesys_File/sfc_di_identity_map8/v69_postverify_device.native` and build report: actual imported sources, task/device configuration and mapping readback. Build/artifact verification does not establish live driver atomicity.
- `tasks/todo.md` T9–T11 remain incomplete. Next: freeze the reviewed count-action/DI/ownership seam, encode the bounded SFC interface, then implement/build/reopen/read back the cyclic runtime and Studio upload supervision. Tests and target actions retain their separate authorization requirements.
