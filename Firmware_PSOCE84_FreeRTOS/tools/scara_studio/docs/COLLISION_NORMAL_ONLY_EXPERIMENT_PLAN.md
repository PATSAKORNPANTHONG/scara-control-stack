# Unloaded SCARA normal-only anomaly experiment

Date: 2026-10-15. Status: proposed methodology; source inspected, no acquisition, training or target operation performed.

## Objective and limits

Learn the normal envelope of unloaded, commissioned J1/J2/J3 trajectories and flag departures. User confirms INA1/2/3 measure the DC supply entering each MKS Servo42D separately. These are DC input currents, not phase currents or direct joint torque measurements. Current at low speed/holding may have limited contact sensitivity. Normal-only training does not establish collision recall. Initial deployment is shadow monitoring, not a safety-rated protective function.

## Existing source contract

- `shared/cm55_datalog_shared.h`: schema 2, 144-byte rows, nominal 10 ms, sequence/timestamp, signed current uA, voltage mV, power uW, signed encoder counts, drive RPM, per-source ages/validity, DI/DO and system flags. Shared ring has 128 slots but 127 usable (~1.27 s nominal). CM55 local ring has 512 rows and overwrites old records; weak storage hooks do not constitute persistent recording.
- `proj_cm55/deepcraft/deepcraft_demo.c`: nominal 100 Hz, three separate axis streams, nine float32 values per axis: current A, RPM, counts, three valid flags, three ages. Chunks of eight. It reads latest cache and suppresses duplicate datalog sequence; this does not establish unique physical conversions or lossless export. Current USB feature payload does not explicitly include raw sequence/timestamp/system flags.
- INA config `0x4327`: four averages, 1.1 ms shunt and bus conversion, continuous mode. Nominal sensor update ~8.8 ms before acquisition/scheduling overhead. Field scan nominal 10 ms; actual per-channel period must be measured.
- A row timestamp is assembly time. Sources are asynchronous caches. Preserve measurement ages; do not interpret common row time as simultaneous measurements. Existing broad validity thresholds are control contracts, not automatically adequate ML alignment limits.
- INA aux voltage/power/mask cadence is nominal 50 ms, with NO independent aux age/timestamp in schema2; INA age describes current cache age only. Add provenance before assuming current/voltage/power coherence. INA valid bit alone does not exclude overrange; inspect status. Digital valid bit is unconditional and does not prove fresh DI; exclude DI from model inputs unless independently qualified. MKS 2 ms background cadence is a shared serialized RTU scheduling minimum, not each axis' sample period. Boot I2C-ready mask is distinct from sample/conversion freshness.

## Phase A: acquisition qualification before bulk collection

1. Confirm current-channel-to-axis wiring, shunt value, current scaling/sign, bus voltage, saturation/overflow, motor settings, homing/calibration versions and compensation.
   Current source calibration requests 10,000 micro-ohms (10 mOhm) and 5,000 mA in `field_i2c_service.c`; these constants must be checked against the fitted shunts, not assumed correct from plausible displayed current alone. Aux voltage/power/status polls have a separate cadence from current, so their ages/coherence need separate treatment.
2. DO hardware is damaged: isolate damaged output circuitry; do not operate gripper/load. No-load means fixed installed tool mass, no handled workpiece, recorded in metadata. Existing motion/STOP/limits remain authoritative.
3. Collect proposed 10-minute pilot containing idle, single-axis bidirectional moves and compound moves at commissioned conservative settings. Record timing while motion and export run together.
4. Report actual per-channel new-sample period p50/p95/p99/max, assembly jitter, source age/skew, duplicates, ring drops, USB omissions, queue occupancy, sensor overflow and watchdog/motion faults. Unchanged values alone do not prove duplicate conversions; use source update identity or conversion-ready timestamp.
5. Require no silent loss: gaps explicitly identifiable. Capture publish-attempt, snapshot-busy and ring-drop counters as well as row sequence: failed coherent snapshots return before sequence increments, so sequence gaps alone miss them. Reject affected windows; archive excluded data with reason. Never manufacture fresh samples by repeating cache values without marking their age.
6. Select model grid only after pilot: candidate 50 or 100 Hz, reduced if independent source rates are slower. Resampling does not create bandwidth. Add anti-alias filtering before downsampling. No interpolation across large gaps, fault/boot/session/home transitions. Velocity derivatives use source timestamps, not assumed 10 ms row spacing.

## Minimum acquisition additions (separate implementation task)

Keep raw schema-2 archive lossless or add a versioned archive/stream preserving sequence, monotonic timestamp, boot/session identity, source update IDs/times, all quality/age flags, current/position/speed, voltage and system flags. USB currently exposes a subset; do not treat its nominal-rate feature streams as the full raw record. Explicitly define conversion timestamp vs poll/publication timestamp.

Record sidecar metadata/events: run/session/cycle/trajectory/block-occurrence ID; firmware/Studio/model/config hashes; axis mask, command sequence/type/targets/RPM/acceleration; command accepted and matching DONE times; enable/home/reference/fault/watchdog state; actual no-load/tool configuration; warm-up/session order; sensor config, units, wiring and calibration. Host receipt time is additional diagnostic time, not sensor time. Join by monotonic board time/identity; account for reset and timestamp wrap. Do not copy binary structs without endianness/schema checks.

Store immutable raw sessions plus manifest, exclusion log and derived datasets. Separate sessions on boot/reconnect. Preserve encoder counts as int32/float64 in archives; float32 streaming loses unit resolution beyond 2^24. Store lossless archives in a typed format and export the selected channels to the DEEPCRAFT-supported format verified for the installed version.

## Phase B: normal experiment design

Scope model v1 to selected taught trajectories and a declared speed/acceleration/workspace range; do not claim arbitrary motion coverage.

Proposed main matrix: four trajectory families (J1 bidirectional, J2 bidirectional, J3 up/down, coupled J1/J2 with separate/combined J3); three commissioned speed levels; two commissioned acceleration levels; ten cycles per cell per session; three independent sessions after fresh startup/home. This is 24 cells x10x3 =720 cycles. Include both outbound/return in each cycle. Estimate elapsed hours from pilot cycle durations, not a fixed assumed duration.

Randomize cell order in balanced blocks so warm-up is not confounded with speed; counterbalance return direction/start locations. Cover two or three safe configurations for isolated-axis tests and explicitly record coverage without multiplying the experiment silently. Collect idle/hold, acceleration, cruise, braking, reversal and settling. Do not label every current spike abnormal. Record cold/warm condition as metadata; use temperature only if actually measured. Keep supply and cable routing stable; record changes.

Initial model excludes Home/enable/release/E-stop/reconnect transitions; record them as separate out-of-scope events. Other faults and questionable runs are quarantined, not included as normal. Do not discard genuine normal high-current runs merely to make training easy.

## Phase C: preprocessing and split

Split complete sessions/runs BEFORE windowing (suggested 60/20/20, grouped), never random overlapping windows. Ideally reserve the third independent session as locked test and split earlier sessions for training/validation. No cycle crosses splits. Train-only normalization/calibration statistics; validation selects model/threshold/persistence; locked test used once after decisions.

Inputs: all three currents and normalized positions; add fresh measured RPM or causally derived velocity when reliable. Context includes direction/motion phase/speed/acceleration and trajectory identity. First compare per-axis and joint models; compensation/coupling means J1/J2 cannot be assumed independent. Keep quality/ages as rejection masks/diagnostic channels, not ordinary anomaly features that teach polling patterns. Preserve signed current, particularly regeneration. Voltage is useful context; power largely repeats voltage-current information, so use an ablation rather than assuming it adds independent evidence.

Trajectory context means a fixed route-family/command descriptor available causally at inference, not an arbitrary file/block identity. Session/run/cycle/occurrence IDs, hashes, acquisition order and split-identifying metadata are audit/grouping fields only and MUST NOT be model features. INA CURRENT reads do not currently check conversion-ready; cache age is not conversion age. A poll-update counter alone cannot prove a new physical conversion. Qualify hardware conversion-ready handling or explicitly mark measurement-time uncertainty and bound it from configured integration plus observed acquisition timing.

Candidate windows 0.16/0.32/0.64 s on the chosen actual grid, causal trailing windows only. Proposed stride 1-2 samples if runtime permits. Use explicit alignment-age limits chosen from pilot and detection latency objective, not existing 500 ms validity alone. Reject invalid channels/gaps and reset window after session changes. No future interpolation in the deployed pipeline. Do not apply per-window normalization that removes abnormal current amplitude.

## Phase D: models and DEEPCRAFT feasibility gate

Baseline: phase/trajectory-conditioned robust current envelope (median/MAD) plus position/velocity residuals. Then small Conv1D autoencoder (e.g. encoder channels 16/32, kernel3/5, constrained bottleneck, supported decoder). Train input=reconstruction target using normal-only data. Avoid a one-class softmax classifier. Prefer current reconstruction residual with position/velocity context over unscaled all-channel MSE. Separate axis residuals support diagnostics, not proof of contact location.

Alternative: Conv1D normal-current prediction from causal motion history/context, using normal data as self-supervised targets; compare residuals. Autoencoders can reconstruct anomalies well: a larger model is not automatically better. Verify the installed DEEPCRAFT version supports required tensor shapes, loss, decoder, import/export and E84 deployment with a tiny proof before committing to this architecture. Official Imagimob history documents convolutional-autoencoder anomaly detection, and current docs describe Conv1D/custom/imported architectures; neither alone proves this project's exact export path works.

Use early stopping, several seeds, held-session validation and a small parameter budget. Compare held-out false-alarm performance and on-target memory/inference timing. Evaluate quantized output against floating point; select/recalibrate thresholds for the final deployed model using validation only. Do not claim NPU execution without runtime evidence.

## Phase E: scoring and evaluation

Define current reconstruction/prediction residual per axis using training scales. Choose robust aggregation, threshold and persistence on normal validation runs; freeze before test. Persistence/hysteresis reduces nuisance alarms but increases delay. Sensor dropout is DATA_INVALID, distinct from mechanical anomaly. Initially log scores only; no autonomous stop/enable/retry.

Report false alarm EVENTS/hour and per cycle, normal-cycle completion, alarm clustering by phase/axis, valid-data coverage and score distributions. Window accuracy on overlapping windows is not a useful primary metric. Proposed preliminary target: <=1 nuisance alarm/hour within declared unloaded operating domain; this is an experiment target, not an established capability. With zero alarms in T hours, Poisson one-sided95% upper bound is approximately3/T alarms/hour under its assumptions; short clean demos cannot prove low rates.

Freeze event counting as well: threshold/persistence entry starts one event; keep it open until score remains below a declared reset threshold for a declared reset duration. Do not count overlapping positive windows as separate events or hide alarms through arbitrary long cooldown. Report both total operating exposure and valid inference exposure; dropouts are separate failures. A <=1/hour claim with zero events needs at least approximately3 hours of locked valid-test exposure under the stated Poisson assumptions; correlated session effects require additional independent-session evidence. Do not keep tuning after inspecting this test.

Training stays normal-only, but collision performance requires a separate independently approved, instrumented evaluation with controlled force/energy and a physical safety plan. Do not provoke collisions by hand or use a person as a test object. Without those events, report normal anomaly detector/false-alarm evidence only, not collision sensitivity. Synthetic perturbations and recorded-data replay test software sensitivity but do not validate real contact.

Measure contact-event recall, missed events, false events/hour and detection-delay median/p95/max when ground truth exists. End-to-end delay includes sensor integration + acquisition/age/skew + window response + inference + persistence + command handling; stopping distance requires separately measured braking behavior. No-load model is out-of-domain for picked loads until expanded/revalidated.

## Work packages and gates

1. Acquisition contract: coordinator freezes versioned record/events and units; auditor checks source-to-file identity/quality. Gate: replayable timing evidence.
2. Logger/export: firmware executor owns source identities/archival stream; host executor owns lossless collector/manifest; disjoint files. Gate: pilot data passes explicit loss/age/scaling checks without control starvation.
3. Protocol execution: experiment owner runs only separately authorized robot sessions. Gate: normal coverage and quarantine records.
4. Dataset/model: dataset executor owns split/preprocess; model executor consumes frozen schema. Gate: no leakage, baseline comparison, versioned thresholds.
5. Shadow deployment: CM55 inference with bounded queues; CM33 control unchanged. Gate: real timing/memory and score parity, no increased control/dropout faults.
6. Independent audit and report: exact domain, omissions, normal false alarms, unverified collision performance; later contact validation requires separate authority.

No firmware/Studio implementation or build is authorized by this plan alone. No live movement or collision tests performed.

## Primary references

- https://www.imagimob.com/news/imagimob-ai-the-first-tinyml-platform-to-support-deep-learning-anomaly-detection
- https://developer.imagimob.com/deepcraft-studio/model-training/generating-model
- https://developer.imagimob.com/deepcraft-studio/model-training
- https://www.ti.com/lit/ds/symlink/ina226.pdf
