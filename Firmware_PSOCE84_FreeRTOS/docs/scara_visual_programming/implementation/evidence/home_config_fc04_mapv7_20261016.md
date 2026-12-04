# Home Config FC04 map v7 — 2026-10-16

## Change

Home + Offset previously read CMD8 completion through FC04 and then issued a second FC03 request for Home Config while the connection-bound 250 ms watchdog lease was active. The extra transaction competed with the next FC04 renewal and could cause `insufficient guarded FC04 response window`, lease expiry, or disconnect.

Unit-100 map v7 appends the four firmware-verified Home Config masks to IR121..IR124. The total FC04 image is 125 words, the Modbus maximum quantity. Firmware publishes these masks before publishing motion state/sequence, so an FC04 response that observes the matching CMD8 DONE also contains that command's config values. Studio accepts the cache only with the existing matching sequence, command, axis, session, fresh feedback, and deadline checks. The separate armed FC03 read is removed from synchronous and async service paths. The Direct panel's map compatibility gates now require v7.

Watchdog lease duration, FC04 keepalive, HOME deadline/STOP behavior, freshness checks, and interlocks were not relaxed. TLM1 schema 1 continues to publish through IR120 only, keeping its frame within the existing 512-byte W5500 transfer buffer.

## Build artifacts

- Firmware command: `make build CONFIG=Release` from `Firmware_PSOCE84_FreeRTOS/`. All three core projects built, then signing, CM33-NS relocation, and merge completed.
- Combined candidate: `Firmware_PSOCE84_FreeRTOS/build/app_combined.hex`, 1,065,525 bytes, SHA-256 `A3775B13EC8DBBCE6F529072EA50E6754BF2B3E3121B8430D260744081FDD5B7`.
- SCARA Studio: version 0.1.48, Python 3.11.9 x64, Nuitka 4.1.1, MSVC 14.40.33807 HostX64/x64. Standalone build log: `tools/scara_studio/build_logs/build_windows_20261016_172324.log`.
- Standalone: `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe`, 18,350,080 bytes, AMD64 PE (`0x8664`), SHA-256 `52CA781AE8B3859EDF2EEB591209F1EE33D943B74F8869A937C1C9F1211AC124`.
- Installer: `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.48.exe`, 31,039,813 bytes, Inno Setup 6.7.3, SHA-256 `5397B89B7B3A852A1354EE65C400311DFD433F391202141EDBAC06776D6C1CD0`.
- Previous deployment output was preserved under `tools/scara_studio/build_archives/` before rebuilding.

## Verification and limits

- **BUILD_VERIFIED:** firmware Release build and Studio standalone/installer builds completed.
- **ARTIFACT_VERIFIED:** combined HEX and executable/installer existence, sizes, hashes, and standalone PE architecture checked.
- Automated tests and packaged startup smoke were not run. A later comment-only rebuild attempt was blocked because Nuitka's Dependency Walker cache was unavailable; the successful 0.1.48 package from the recorded build was restored from its preserved archive. No firmware flash, installer execution, or live Modbus/drive command was performed. Target Home + Offset behavior remains **TARGET_UNVERIFIED** and requires installing the matching firmware and Studio artifacts before commissioning.
