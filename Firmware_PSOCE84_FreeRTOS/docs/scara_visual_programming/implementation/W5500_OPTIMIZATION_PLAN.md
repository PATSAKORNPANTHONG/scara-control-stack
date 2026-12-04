# W5500 Latency Optimization Plan

## Problem
Current per-request Modbus TCP latency is ~50 ms, causing the 250 ms PLC watchdog to expire when CODESYS serializes multiple read/write operations. The user needs high-speed FC02→DO refresh rates for production operation.

## Root Cause Analysis
1. **Conservative stable-read policy**: `STABLE_READ_LIMIT=3` means `Sn_RX_RSR` and `Sn_TX_FSR` are read 3 times (first + 2 retries if mismatched), adding 4 SPI round-trips per transaction
2. **Sequential register reads**: `Sn_TX_FSR` and `Sn_TX_WR` are read separately (2 SPI ops), same for `Sn_RX_RSR` and `Sn_RX_RD` (2 SPI ops)
3. **Moderate SPI clock**: oversample=4 → ~12.5 MHz SPI clock (200 MHz peripheral / 4 / 4 divider)
4. **RTOS tick granularity**: 1 ms ticks add latency between state transitions

Current transaction breakdown (~15 SPI ops):
- RX path: RSR1 → RSR2 → RSR2_retry → RD → BUF → RD_SET = ~6-7 ops
- TX path: FSR1 → FSR2 → FSR2_retry → WR → BUF → WR_SET → CR_SEND → IR_poll → IR_clear = ~8-9 ops

## Proposed Optimizations

### Phase 1: Reduce Stable Read Overhead (Conservative, Low Risk)
**Target**: Cut stable-read attempts from 3→1 (single retry only)
**Impact**: Saves ~2-4 SPI round-trips per transaction = ~4-8 ms reduction
**Risk**: W5500 datasheet warns about unstable RSR/FSR during concurrent RX/TX; single retry balances speed vs reliability

**Change**:
```c
// w5500_manager.c line 96
#define STABLE_READ_LIMIT      (1U)  // was 3U
```

### Phase 2: Increase SPI Clock (Medium Risk, Hardware Change)
**Target**: Raise SPI clock from ~12.5 MHz → ~25 MHz
**Impact**: 2× faster SPI transfers = ~15-20 ms total reduction
**Risk**: W5500 max SPI clock is 80 MHz; 25 MHz is well within spec. PCB trace quality and signal integrity need validation.

**Change**:
```c
// cycfg_peripherals.c line 745
.oversample = 2,  // was 4; SPI clock = 200MHz / 2 / 4 = 25 MHz
```

### Phase 3: Merge Adjacent Register Reads (Higher Complexity)
**Target**: Read `Sn_TX_FSR` + `Sn_TX_WR` in one 4-byte SPI transaction (registers are adjacent: 0x0020, 0x0024)
**Impact**: Saves 1 SPI round-trip per TX path = ~2-3 ms
**Risk**: Requires new W5500 4-byte burst read logic; state machine complexity increases

**Deferred**: This requires significant state machine refactoring and testing.

## Implementation Order

1. **Phase 1 first** (stable read limit): single-line change, immediate 4-8 ms gain, easy to revert
2. **Phase 2 second** (SPI clock): verify signal integrity with scope/analyzer before production
3. **Phase 3 optional**: only if Phases 1+2 don't meet the refresh rate target

## Expected Results

| Phase | Latency Reduction | New Per-Request | 5-Op Serialized Gap |
|-------|------------------|-----------------|---------------------|
| Baseline | — | ~50 ms | ~250 ms (timeout) |
| Phase 1 | -6 ms | ~44 ms | ~220 ms (margin) |
| Phase 1+2 | -20 ms | ~30 ms | ~150 ms (safe) |

With both Phase 1 and 2, CODESYS can safely run 7 serialized operations within the 250 ms watchdog window, and FC02→DO refresh rate improves from 20 Hz to ~33 Hz.

## Verification Steps

1. Enable `GATEWAY_W5500_DIAGNOSTICS=1` (already on)
2. Capture timing logs from `GATEWAY_TIMING` logger (gateway_rtos.c ~line 569)
3. Monitor per-stage breakdown: `frame_complete_to_dispatch_ms`, `dispatch_to_ready_ms`, `ready_to_stage_ms`, `stage_to_commit_ms`, `commit_to_cr_send_ms`, `cr_send_to_observation_ms`
4. Wireshark capture to confirm end-to-end PSoC response time
5. Extended run test (4+ hours) to confirm no watchdog timeouts

## Rollback Plan

Phase 1: revert `STABLE_READ_LIMIT` back to 3  
Phase 2: revert `oversample` back to 4

No safety interlock or watchdog timeout changes — preserves existing safety architecture.
