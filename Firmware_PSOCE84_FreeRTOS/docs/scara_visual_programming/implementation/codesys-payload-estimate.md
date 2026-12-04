# CODESYS payload estimate and presence

PLC baseline confirmed by operator: `PSOC_E84_SCARA_v75_GlobalFreshness700_J1Range210_ready.project`.

The existing CODESYS OPC UA control frame carries PSoC input registers 0–124.
The inference result starts at input register 125 and is 32 words. The
baseline control request has no payload arm operation. Studio requires the
candidate extension and firmware capability before estimating over CODESYS.

The candidate adds operation 18 to the existing CRC mailbox. Request words
8–19 carry the 12-word tag. The PLC uses the retained PSoC revision and
confirms the exact tag via FC03 readback of HR128–139 before reporting success.
Frame word 154 carries the effective revision for successful operation 18.
The subsequent J3-only move uses the existing motion request.

The optional read-only OPC UA `PayloadFrame` exports the 32-word result
from a separate FC04 read of IR125–156. Studio checks producer boot,
tag revision, session, trial and the assigned firmware motion sequence.
The result generation must advance beyond the pre-tag observation. An
idle image after a clear preserves the last observed result generation.
Current motion, STOP and watchdog gates apply.

On a fresh Studio session, PSoC can return an idle `PayloadFrame` with a
known producer boot and generation `0`. Zero indicates that the frame has no
published result. If Studio has no earlier generation for that producer, it
uses no generation baseline for the first result. This allows a matching first
result above `0x80000000`. Once Studio observes a nonzero generation, it still
uses wrap-aware ordering to reject retained results. The boot, tag revision,
session, trial and motion sequence checks still apply.

Studio's program-level presence is a logical status. It becomes present on
a correlated estimate classified Good and becomes no payload after a marked
output action completes successfully. A disconnect clears the status to
unknown. It does not represent independent gripper or part feedback.

Studio presence implementation: single and grouped DO actions support the
release marker in Sequence and Studio-hosted SFC. PLC-owned SFC rejects the
marker explicitly. The focused Studio suite covering OPC UA, Sequence, SFC,
and payload status passed 260 tests offline, including retained-result
rejection with reused identities. PLC native channel mappings, symbol
access, compile and artifact reopen are separate verification gates.

The channel-only probe compiled with zero errors and warnings and reopened
with the exact FC16, FC03, and FC04 mappings. Its report is
`Codesys_File/payload_estimate_v75/payload_estimate_v75_channel_build_attempt2_report.txt`.
The probe does not implement OP18 or publish a payload result.

The integrated candidate
`Codesys_File/payload_estimate_v75/PSOC_E84_SCARA_v75_PayloadEstimate_integrated_candidate.project`
passed both compiler passes with zero errors and warnings. Reopen verified
the PLC/bridge source, Modbus mappings, and configured/effective read-only
`PayloadFrame`. The original v75 project hash was unchanged. Evidence is in
`Codesys_File/payload_estimate_v75/payload_estimate_v75_integrated_attempt4_report.txt`.
Studio's offline log is
`tools/scara_studio/build_logs/codesys_payload_estimate_focused_offline.log`.
The candidate has not been downloaded to a PLC or tested against hardware.

## CODESYS payload weight offset

The CODESYS v95 candidate and SCARA Studio use one PLC setting,
`GVL_SCARA_PAYLOAD_WEIGHT.PayloadOffsetMg`. The signed DINT is in milligrams
and initializes to `-60000` (−60 g). In Studio, open **Controller → I/O →
Diagnostics → Estimated payload weight**. With Studio controls disabled, enter
the offset in grams and select **Apply offset**. Studio confirms write readback
and reads the setting with the existing payload frame in one OPC UA request.
Use `0` to display the raw estimate without correction. The setting initializes
to −60 g when CODESYS initializes the application variables.

The estimated weight is the raw model output plus the signed offset. For
example, 200 g and −60 g give 140 g. Starting with Studio 0.1.107, weight
classification, Studio-hosted SFC payload branches, and the Studio decision
relay use the adjusted estimate. The relay JSON carries the adjusted `mass_g`,
`raw_mass_g`, and signed `offset_g`, all in grams. With Direct PSoC, the Debug
offset is used when enabled. Older CODESYS projects without an offset tag use
zero. If the configured PLC offset cannot be read, the adjusted result and
classification are unavailable. PLC consumers can read
`PayloadRawWeightG`, `PayloadAdjustedWeightG`, and `PayloadWeightValid` in the
same GVL. The PLC validity flag describes the received result image. Studio
continues to correlate a current result to the active lift.

Studio verification passed 2,957 offline regression tests and 51 focused
tests, including the Qt display/entry and a typed OPC UA round trip against
an isolated loopback server.

The v95 candidate passed both CODESYS builds with 0 errors and 0 warnings.
Reopening it verified the four OPC UA symbols and their access, the payload
decode source, and the original Modbus mappings. Evidence is in
`Codesys_File/dashboard_v95_payload_offset/v95_payload_weight_build_report.txt`.
Verification used offline builds and tests. Testing on the robot remains pending.
