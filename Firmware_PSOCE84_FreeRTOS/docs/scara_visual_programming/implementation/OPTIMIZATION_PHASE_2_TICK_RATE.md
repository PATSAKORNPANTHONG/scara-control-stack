# Phase 2: FreeRTOS Tick Rate Optimization

**Date:** 2026-10-28  
**Status:** Ready to test

## Problem
W5500 state machine latency bottleneck analysis revealed that even with:
- Phase 1: STABLE_READ_LIMIT 3→1 (saves ~4-6 ms)
- SPI clock at 25 MHz (transfer time ~2.5 µs for 8 bytes)
- Interrupt-driven SPI with ISR notification

The per-transaction latency remains ~30 ms because:

**Root cause:** State machine uses switch-case architecture where each state transition requires returning to the burst loop, causing artificial delays even though:
- SPI ISR wakes communication task immediately ✅
- Burst loop runs 24 passes per wake ✅
- SPI transfer completes in microseconds ✅

BUT each state must `break` → wait for next burst pass (depends on scheduler timing).

## Solution: Increase FreeRTOS Tick Rate

Changed from **1 kHz (1 ms tick)** to **2 kHz (0.5 ms tick)**.

### Why This Works
- Reduces minimum delay between state transitions from 1 ms → 0.5 ms
- Burst loop iterations happen more frequently
- State machine progresses faster through START→WAIT→START→WAIT sequences
- **Expected latency reduction: ~30ms → ~20ms per transaction**

### Files Modified

#### 1. `proj_cm33_ns/FreeRTOSConfig.h` (line 66)
```c
// Before:
#define configTICK_RATE_HZ  ((TickType_t) 1000)

// After:
#define configTICK_RATE_HZ  ((TickType_t) 2000)
```

#### 2. `proj_cm33_ns/app/gateway_rtos.c`

**Line 72-74:** Updated static assertion
```c
// Before:
_Static_assert(configTICK_RATE_HZ == 1000U, "Gateway requires a 1 kHz RTOS tick");

// After:
_Static_assert(configTICK_RATE_HZ == 2000U, "Gateway tuned for 2 kHz RTOS tick");
```

**Line 95-100:** Fixed millisecond conversion
```c
// Before:
uint32_t gateway_rtos_now_ms(void)
{
    return (uint32_t)xTaskGetTickCount();
}

// After:
uint32_t gateway_rtos_now_ms(void)
{
    /* With 2 kHz tick rate (0.5 ms period), divide tick count by 2 to get milliseconds.
     * Use shift for efficiency: tick / 2 = tick >> 1. */
    return (uint32_t)(xTaskGetTickCount() >> 1U);
}
```

**Important:** All `pdMS_TO_TICKS()` calls automatically adjust because they use `configTICK_RATE_HZ`.

## Trade-offs

### Pros
✅ **Immediate latency reduction** (~30ms → ~20ms)  
✅ **No state machine refactor** required  
✅ **One-line change** in FreeRTOSConfig.h (+ helper fixes)  
✅ **CM33 @ 200 MHz** has plenty of headroom

### Cons
❌ **Context switch overhead** increases ~2-3%  
❌ **SysTick ISR** runs 2× more frequently  
❌ **May need further optimization** if 20ms is still too slow

## Expected Performance

| Metric | Before (1 kHz) | After (2 kHz) | Improvement |
|--------|----------------|---------------|-------------|
| Tick period | 1 ms | 0.5 ms | 2× finer |
| Per-transaction latency | ~30 ms | ~20 ms | -33% |
| Write-to-write gap (5 ops) | ~150 ms | ~100 ms | -33% |
| CODESYS watchdog margin | Marginal | Safe | +100 ms |
| CPU overhead | Baseline | +2-3% | Acceptable |

With Phase 1+2 combined:
- **CODESYS can safely serialize 8-10 operations** within 250 ms watchdog
- **FC02→DO refresh rate** improves from 20 Hz → ~33-40 Hz

## Testing Plan

1. **Build and flash** firmware with 2 kHz tick
2. **Verify timing logs** from GATEWAY_TIMING diagnostics:
   - `frame_complete_to_dispatch_ms`
   - `dispatch_to_ready_ms`
   - `ready_to_stage_ms` 
   - `stage_to_commit_ms`
   - `commit_to_cr_send_ms`
   - `cr_send_to_observation_ms`
3. **Wireshark capture** to confirm PSoC RTT < 25 ms
4. **CODESYS stress test** with serialized FC02+FC04+FC03+FC16 sequence
5. **Extended run** (4+ hours) to confirm no watchdog timeouts
6. **Monitor CPU usage** to verify overhead is acceptable

## Rollback Plan

Revert both files:
```c
// FreeRTOSConfig.h
#define configTICK_RATE_HZ  ((TickType_t) 1000)

// gateway_rtos.c
_Static_assert(configTICK_RATE_HZ == 1000U, ...);
return (uint32_t)xTaskGetTickCount();  // no shift
```

## Next Steps if Still Insufficient

If 20 ms per transaction is still too slow, implement **Phase 3: State Machine Fallthrough**:
- Modify switch-case to use `/* FALLTHROUGH */` for consecutive states
- Let completed SPI operations continue immediately to next state
- Target: ~12-15 ms per transaction
- More complex but preserves existing architecture

## References
- Original analysis: `W5500_OPTIMIZATION_PLAN.md`
- Memory: `codesys-watchdog-write-gap.md`
- Handoff: `HANDOFF.md`
