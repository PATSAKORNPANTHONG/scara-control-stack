# Direct payload inference contract v1

Move Z block property `payload_estimate: true` independently requests inference.
Existing payload_capture remains supported; inference does not require known mass.
Tag mailbox HR128..139 remains schema1. HR135 bit2 requests inference and requires
existing bit1 (capture next accepted J3-only MoveJ). No other offsets move.
For inference-only tags use mass_known=false and mass_g=0. Emit a fresh revision
and trial for every execution, including repeats. CODESYS inference is unsupported
in this slice and must be rejected clearly rather than silently ignored.

CM55 model uses the first 150 consecutive lifting rows, J3 INA current uA*1e-6=A.
Adjacent actual timestamps must differ by 5–15 ms inclusive, matching the
HighAcc preparation script; the nominal rate is 100 Hz. Samples are passed
unchanged without interpolation, padding or per-window normalization.
Gate on INA valid bit6, INA age<=100ms, tag schema1/inference flag, motion valid,
MoveJ code and J3 mask0x0004, matching requested/accepted sequence, no fault/STOP.
Use the exact generated PAYLOAD API. Run independently of USB and datalog drain.
Only VALID after correlated successful motion completion. Never publish a
partially filled/padded window. Gaps, interruption, short lift, reboot, model error
or nonfinite/out-of-int32-mg output yield explicit unavailable/aborted/error.
Session/trial/revision plus producer boot and accepted motion sequence identify a
result. New request invalidates the previous visible result immediately.

Shared result ABI: shared/payload_inference_shared.h, CM55 sole writer at datalog
base+0x10000,64 bytes, two aligned cache lines. Publish odd generation, clean+
barrier, fields, clean+barrier, even generation, clean+barrier. CM33 reader copies
only stable even generation with cache invalidation before/after and validates
schema and identities. This does not change datalog schema4/212byte rows.

Map8 IR0..124 stay stable; append IR125..156 and advertise IR81 bit8. Do not read
more than125 registers in an FC04 request. Studio retains its original snapshot
read, reads this optional32word extension separately with bounded polling, and
does not let extra reads starve keepalive or motion. Multiwords high WORD first.

| Relative offset | Meaning |
| --- | --- |
| 0 | magic0x504C |
| 1 | schema1 |
| 2 | state:0idle/unavailable,1collecting,2waiting completion,3valid,4aborted,5error |
| 3 | reason per shared header |
| 4 | model version1 |
| 5 | sample count |
| 6 | tag revision |
| 7 | accepted motion sequence |
| 8..9 | CM33 datalog producer boot |
| 10..11 | session ID |
| 12..13 | trial ID |
| 14..15 | signed int32 mass mg; only meaningful state3 |
| 16..17 | first source row sequence |
| 18..19 | last source row sequence |
| 20..21 | source timestamp ms |
| 22..23 | elapsed PAYLOAD_compute call time in us; CM55 RTOS tick quantized to 1 ms; 0 means unmeasured |
| 24..25 | even committed generation |
| 26..31 | reserved0 |

Python transport contract: new payload_inference.py owns immutable result decode;
Direct snapshot has optional `payload_inference` result. Its schema/count/finite/
identity validators distinguish unavailable from numeric0. UI displays grams only
for a valid, current result. Transport and runner own this module; UI consumes it.

Model artifacts are Deepcraft/HighAcc_Regression_Prepared/Deploy/cm55_float.
Dependencies ml-middleware3.2.0 and ml-tflite-micro3.2.0, CPU M55 float baseline.
No NPU/quantization changes. No physical operations authorized.
