/*
 * Hardware watchdog owned by the top-level scheduler.
 *
 * Generated configuration currently selects CLKLF = PILO and declares a
 * 32768 Hz LPTIMER clock. The match value is read from the generated
 * peripheral configuration rather than duplicated in application code.
 */
#include "board_watchdog.h"
#include "cycfg_peripherals.h"
#include "cy_sysclk.h"
#include "cy_syslib.h"

/* This source is generated in cycfg_clocks.c. A changed source must trigger
 * a timing review instead of silently reusing an assumption from this file. */
#define BOARD_WATCHDOG_EXPECTED_CLKLF_SOURCE (CY_SYSCLK_CLKLF_IN_PILO)

/* MCWDT control writes are synchronized into the 32.768 kHz CLKLF domain.
 * Infineon's PDL recommends 100 us (more than two CLKLF cycles) when software
 * reads the counter state immediately after enabling it.  This one-time boot
 * delay prevents a false "watchdog did not start" result. */
#define BOARD_WATCHDOG_ENABLE_SYNC_US (100U)

static bool watchdog_running;
static uint32_t watchdog_clock_frequency_hz;
static uint32_t watchdog_timeout_value_ms;
static uint32_t watchdog_reset_reason;

bool board_watchdog_init(void)
{
    watchdog_running = false;

    /* Capture first: reset-cause registers are cleared for the next boot. */
    watchdog_reset_reason = Cy_SysLib_GetResetReason();
    Cy_SysLib_ClearResetReason();

    if (Cy_SysClk_ClkLfGetSource() != BOARD_WATCHDOG_EXPECTED_CLKLF_SOURCE) return false;
    watchdog_clock_frequency_hz = CYBSP_CM33_LPTIMER_0_hal_config.lfclk_freqhz;
    if (watchdog_clock_frequency_hz == 0U) return false;

    watchdog_timeout_value_ms = ((uint32_t)CYBSP_CM33_LPTIMER_0_config.c0Match * 1000U) /
                                watchdog_clock_frequency_hz;
    if (watchdog_timeout_value_ms == 0U) return false;
    if (CY_MCWDT_SUCCESS != Cy_MCWDT_Init(CYBSP_CM33_LPTIMER_0_HW,
                                          &CYBSP_CM33_LPTIMER_0_config)) return false;

    /* SetMode/SetMatch/GetEnabledStatus take a counter index.  In contrast,
     * Enable/ResetCounters take a counter bit mask.  Do not interchange
     * CY_MCWDT_COUNTER0 (index 0) with CY_MCWDT_CTR0 (mask bit 0). */
    Cy_MCWDT_SetMode(CYBSP_CM33_LPTIMER_0_HW, CY_MCWDT_COUNTER0,
                     CY_MCWDT_MODE_RESET);
    Cy_MCWDT_SetMatch(CYBSP_CM33_LPTIMER_0_HW, CY_MCWDT_COUNTER0,
                      CYBSP_CM33_LPTIMER_0_config.c0Match, 0U);
    Cy_MCWDT_Enable(CYBSP_CM33_LPTIMER_0_HW, CY_MCWDT_CTR0,
                    BOARD_WATCHDOG_ENABLE_SYNC_US);

    watchdog_running = Cy_MCWDT_GetEnabledStatus(CYBSP_CM33_LPTIMER_0_HW,
                                                  CY_MCWDT_COUNTER0) != 0U;
    return watchdog_running;
}

void board_watchdog_kick_from_scheduler(void)
{
    if (watchdog_running) Cy_MCWDT_ResetCounters(CYBSP_CM33_LPTIMER_0_HW,
                                                  CY_MCWDT_CTR0, 0U);
}

bool board_watchdog_is_running(void) { return watchdog_running; }
uint32_t board_watchdog_clock_hz(void) { return watchdog_clock_frequency_hz; }
uint32_t board_watchdog_timeout_ms(void) { return watchdog_timeout_value_ms; }
uint32_t board_watchdog_last_reset_reason(void) { return watchdog_reset_reason; }
