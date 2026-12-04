# J3 focused acquisition profile

This document defines the J3-only acquisition contract for the PSoC. It is a
profile specification; it does not by itself prove that firmware implements or
has been commissioned against the profile.

## Enabled paths

| Path | Profile behavior |
| --- | --- |
| Digital input (DI) over I2C | Keep enabled. Preserve its validity and age information. |
| J3 INA226 | Keep enabled for J3 current acquisition. |
| I2C digital output (DO) | Disable polling and writes. |
| I2C analog input (AI) | Disable conversion and polling. |
| I2C analog output (AO) | Disable polling and writes; report unavailable, not as a verified zero output. |
| INA226 J1 and J2 | Disable configuration and polling. |
| LAN relay | Keep its existing network command path intact. |

The profile must not issue startup, periodic, or safe-value writes to disabled
I2C outputs. Network relay handling remains separate from the I2C device scan.
The enabled I2C addresses are `0x20` (DI MCP23017) and `0x41` (J3 INA226).

## J3 conversion and cadence

Configure the J3 INA226 with averaging count `1` (`AVG=1`) and the maximum
conversion-time setting, `8.244 ms` for both shunt and bus conversions. The
nominal conversion pair takes `16.488 ms`. AVG=1 means each current conversion uses a
single conversion result; it does not add a multi-conversion average. The
conversion-time setting is not an end-to-end bus latency guarantee: I2C transfer
and scheduler time also contribute to when a sample is available.

Register definitions and conversion-time options follow the
[TI INA226 datasheet](https://www.ti.com/lit/ds/symlink/ina226.pdf).

Keep DI acquisition at 10 ms and J3 INA current acquisition at 20 ms. USB
telemetry is nominally 50 Hz (one row every 20 ms); internal datalog production
remains 100 Hz (one row every 10 ms). Reducing the J3 conversion/read cadence
must not change the internal datalog cadence, capacity, or sequence semantics.
The 10 ms datalog rows may refer to the same 20 ms INA conversion. Preserve a
J3 source sample identity and age so consumers can distinguish a new conversion
from a repeated or stale value; do not describe a repeated reference as a new
measurement.

## USB row content and quality

The compact 50 Hz row carries the J3 current plus its measurement quality and
age, correlated command context, and capture-tag metadata. The exact field
indices and wire types are owned by the matching firmware stream schema and
are listed in [the stream contract](../../deepcraft_live_telemetry.md).
Command context identifies request/acceptance and motion state; tag context
identifies the session, trial, revision, phase, and known-mass flags. These are
metadata for correlation and filtering, not additional J3 sensor readings.

Consumers may use current only when its validity/quality flags permit it and
its age is within the consumer's freshness limit. A missing, failed, stale,
over-range, or uncalibrated reading must remain explicitly unavailable. Do not
replace it with a fabricated `0 A`, carry an old value as fresh, or infer
availability from a numeric value alone. A measured zero is valid only when the
measurement itself is valid and reports zero.

Each J3 current register read is staged until the immediately following
Mask/Enable read succeeds. Its overflow flag gates that sample; a failed
quality read discards the staged sample and requires sensor recovery.
BUS/POWER auxiliary reads do not publish a new current sample.

## DeepCraft session and training data

Capture this acquisition profile in a new DeepCraft session using compact USB
stream schema v3 (33 F32 columns). The nested payload tag format remains schema
1; it is not the stream profile identifier. The session and schema identify the J3,
AVG=1, 50 Hz profile so data from the older acquisition cannot be mistaken for
the new input distribution. Preserve unique session/trial/revision identities
and source timestamps when recording and exporting.

A 1.5-second capture at 50 Hz contains 75 nominal points. A training trial is
usable only when it contains 75 fresh, ordered J3 current points from the new
profile. Gaps, duplicated source identities, stale/invalid points, or
interrupted capture make the trial incomplete; do not pad or zero-fill it.
Validate any permitted timing tolerance against the implementation and the
capture/exporter before training.

The existing model trained with 150 points at 100 Hz does not validate this
profile. The INA226 conversion/averaging configuration and input rate have
changed, so collect and train a new dataset/model with the exact J3 profile.
Mass, session ID, trial ID, revision, timestamps, command identity/state, and
quality/age fields remain labels or correlation/quality metadata; they must not
be model feature inputs. The model feature input is the J3 current sequence
defined by its own versioned feature contract.

## Acceptance checks

- Read back or otherwise prove the INA226 configuration is AVG=1 and its
  conversion-time setting is at most 8.244 ms.
- Verify the I2C scan contains DI and J3 INA only; it performs no I2C DO/AI/AO
  operations and does not configure or poll INA J1/J2.
- Verify the LAN relay command path remains available and independent of the
  removed I2C paths.
- Verify USB output cadence is 50 Hz and internal datalog cadence remains
  100 Hz, with source sequence, age, and quality preserved through each path.
- Verify invalid/stale INA values remain unavailable rather than becoming a
  plausible zero, and verify a real zero-current reading remains distinguishable.
- Verify the new DeepCraft session/schema rejects incompatible old-profile data
  and exports exactly 75 complete fresh points for a 1.5-second trial.

## Verification record — 2026-11-06

- OFFLINE_TESTED: native `field_i2c_service`, `datalog_tags`, and
  `relay_admission` suites passed. The compact stream projection, decimator,
  source-loss and tag test also passed.
- BUILD_VERIFIED: `make build CONFIG=Release` completed with exit 0; image
  signing and merging succeeded. Build log:
  `tmp/j3_acquisition_release_build.log`. Final incremental build completed
  at 13:16 after the final service edit at 13:11; no compiler errors occurred.
  Two existing unused-function warnings remain in `mks_serial_inject_test.c`.
- Output: `build/app_combined.hex`, SHA256
  `27C798806C988C557861F9BD3070605AAA3465F4AA792EB0DDF98B70833EAEC0`.
- Independent source audit: PASS_WITH_NOTES; final-source rebuild completed
  after the audit's source inspection. Remaining notes concern target evidence.
- No flash, physical DO operation, robot motion, live USB reception, or target
  readback was performed. Configuration/calibration writes are acknowledged
  but are not periodically read back; a silent sensor reset without an I2C
  error is not covered by the new read-error recovery test.

USB cadence, DeepCraft column interpretation and fresh-sample timing still
require target verification before collecting the new training dataset.
