# Payload inference integration progress

User scope: Direct PSoC first; optional Weight estimate on the **Move Z lift**
block. Reuse existing CM33-to-CM55 current/tag stream, infer on CM55, return a
correlated mass result through CM33 and Modbus to Studio. Existing capture and
robot safety behavior must be preserved. No target operation is authorized.

## 2026-11-03 checkpoint

| Task | Owner | State / evidence | Next dependency |
| --- | --- | --- | --- |
| Inspect capture/IPC | Senior + Luna investigator | SOURCE: datalog schema4, 212-byte samples, 100Hz; no inference return path yet | Freeze result contract |
| Repair Converter | Senior | Missing mtb restored using signed cached5.10 installer; setup log completed; CLI conversion exit0 | Done |
| Export selected model | Senior | ARTIFACT_VERIFIED: Deepcraft/HighAcc_Regression_Prepared/Deploy/cm55_float/payload_model.c and .h | Runtime3.2 dependencies |
| Verify exact model offline | Senior, independent Luna audit | OFFLINE_TESTED: real150sample window, TFLM/QEMU cross-domain PASS; embedded C bytes match tested TFLite | Firmware build/target timing unverified |
| CM55 inference task/result IPC | executor_cm55 | Implementing with native focused tests | Frozen shared ABI, runtime3.2 libraries fetched |
| CM33 result register extension | executor_cm33 | Implementing with map tests | IR125..156 self-versioned extension; first125registers preserved |
| Studio selection/execution | executor_studio_transport | Implementing with runner/transport tests | Frozen payload_estimate bool and result dataclass |
| Studio form/display | executor_studio_ui | Implementing with domain/Qt tests | Shared optional result; no mass needed for inference |
| Firmware/Studio builds | Senior exclusive owner | Not run for inference | Integrated source and tests |

Model preparation, exact paths and limitations:
`D:/Senoir_Project/Firmware/Deepcraft/HighAcc_Regression_Prepared/Deploy/README.md`.

Use validate_cm55_float.json, its validation log, and verify_export.py.
The converter's random-data report is not the real-window check.
No firmware control source or live controller was changed at this checkpoint.

## Integration work resumed

Contract frozen in `payload-inference-contract.md` and
`shared/payload_inference_shared.h`. The new result occupies64 bytes at datalog
base+0x10000 without changing the212byte streaming row. CM33 capability IR81.8
and the optional32word read preserve legacy snapshots. New captures invalidate
old visible predictions; boot/session/trial/revision/motion sequence bind results.

Senior exclusively owns library fetch, generated outputs, firmware/Studio builds
and integration. Official release-v3.2.0 dependencies were fetched separately;
existing dependencies were not upgraded. Independent audit follows integration.

## Integration checkpoint: Studio tests

The three focused Studio inference suites passed offline: 48 tests. The CM33
and CM55 implementation remains an integration candidate, not a verified
build. Dedicated inference state-machine and cross-core restart tests are still
needed, including producer reboot, stale results and interrupted motion. The
SFC action editor currently constructs its editing document with the CODESYS
backend and needs Direct PSoC integration checked. Firmware and Studio release
builds and on-device verification have not been completed for this feature.
The Luna implementation workers stopped at their usage limit; their partial
changes require integration and independent review before delivery.

## Subsequent offline checks

Studio inference and existing payload-tag suites: 152 passed. The native CM33
extension contract test passed. A focused native CM55 machine test was added
and passed for 150 samples, short and interrupted lifts, gaps, stale current,
and producer reboot. These tests do not verify the generated model wrapper,
the full firmware build, or physical end-to-end operation. The current model
is compiled into firmware: a replacement must be converted with the same input
and output contract, validated and rebuilt; uploading a model at runtime is not
implemented.

## Release candidate build

Direct PSoC Move Z inference authoring is available in Sequence and SFC. The
SFC editor preserves the selected backend and rejects a backend change while
the action dialog is open. Offline Studio integration/SFC regression: 91 passed;
native CM33 register and CM55 state machine tests passed. Independent read-only
integrated audit: PASS_WITH_NOTES; physical correctness remains unverified.

ModusToolbox Release build completed including signing and merged output at
`build/app_combined.hex`; see `tmp/payload_inference_firmware_build_u55.log`.
Studio standalone 0.1.86 built at `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`;
the former deployment was archived by the build script. Studio log:
`tools/scara_studio/build_logs/build_windows_20261103_171634.log`.
These are BUILD_VERIFIED, not hardware-tested or commissioned. U55 component
selection supplies the TFLM runtime archive; model timing, quality and the
actual result path require physical readback verification. No flashing or robot
commands were issued.

## Sample timing correction

The original inference state machine required every source interval to equal
10 ms exactly. Actual RTOS timestamps can vary. The trained HighAcc preparation
script accepted consecutive source rows with 5–15 ms intervals and did not
interpolate; inference now applies the same bounds to 150 raw samples. Native
tests cover boundaries, lost/duplicate sequence and counter wrap. Release
firmware build passed; target behavior remains unverified. Build log:
`tmp/payload_inference_timing_5_15_build.log`.

## Inference runtime measurement

CM55 measures elapsed ticks surrounding PAYLOAD_compute, including preemption;
at 1 kHz the reported duration is quantized to 1 ms. Zero means unavailable.
This excludes 150-sample collection, command completion and communication.
Studio 0.1.90 shows the duration next to a valid estimate in Diagnostics and
mirrors it on SFC. CM55 host state-machine tests and 60 Studio tests passed;
Release firmware and Studio standalone builds passed. No target measurement,
flash, or real-time latency verification was performed.

## HighPrecious model v2 candidate

The local PyTorch checkpoint was exported as an equivalent Keras model and
converted with DEEPCRAFT Model Converter for PSoC Edge M55. Its input is 75
J3 current samples in amperes, at 50 Hz across 1.48 s; normalization is in
the model. CM55 constructs that window from the existing 100 Hz snapshot
stream, checking source continuity and measurement quality. The result uses
model version 2 and retains the existing session and motion correlation.
Studio 0.1.91 recognizes both the previous v1/150 and v2/75 contracts.

The PyTorch and generated TFLite results were compared across 99 windows;
maximum absolute difference was 0.000180 g. The converter's desktop validation
also passed against its TFLite reference. Native state-machine tests, 69 focused
Studio tests and the Release firmware build passed. The archived combined image
is `build_archives/highprecious_model_v2_release_20261106/app_combined.hex`
(SHA-256 `663BBD987C3E8C591557A0F3D97B47AE86B48A087DCE63DAA0718C76F3FC7058`).
No firmware was flashed and the full path has not been verified on hardware.
The entire Studio suite was interrupted after OPC UA tests stalled; two older
Home Config timing tests also disagree with the separately configured 700 ms
threshold. The candidate requires target validation of timing, preprocessing,
result identity and prediction quality before operational use.

The Studio 0.1.91 standalone and Inno Setup installer also built successfully;
the previous Studio deployment was archived by the build script. The installer
was artifact-checked but was not installed or tested against a controller.
