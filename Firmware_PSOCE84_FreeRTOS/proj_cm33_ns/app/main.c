/*
 * CM33 FreeRTOS entry point.
 *
 * FreeRTOS owns SysTick at 1 kHz. Peripheral initialization remains ordered
 * and single-threaded; only after every service has a known safe state are the
 * statically allocated gateway tasks allowed to run.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include "cybsp.h"
#include "cy_pdl.h"
#include "system_edge.h"
#include "retarget_io_init.h"
#include "gateway_app.h"
#include "gateway_rtos.h"
#include "gateway_config.h"
#include "gateway_di_identity.h"
#include "cm55_usb_diag.h"
#ifdef GATEWAY_RS485_ECHO_TEST
#include "rs485_echo_test.h"

static volatile uint32_t rs485_echo_now_ms;

static void rs485_echo_tick_callback(void)
{
    ++rs485_echo_now_ms;
}
#endif
#ifdef GATEWAY_MKS_SERIAL_INJECT_TEST
#include "mks_serial_inject_test.h"

static uint32_t mks_serial_inject_now_ms;
#endif
#ifdef GATEWAY_MG90S_TEST
#include "mg90s_test.h"
#endif
#ifdef GATEWAY_SG90_SERIAL_TEST
#include "sg90_serial_test.h"
#endif
#ifdef GATEWAY_SG90_CONTINUOUS_TEST
#include "sg90_continuous_test.h"
#endif
#ifdef GATEWAY_PULSE1_2HZ_TEST
#include "pulse1_2hz_test.h"
#endif

#if !defined(GATEWAY_MG90S_TEST) && \
    !defined(GATEWAY_RS485_ECHO_TEST) && \
    !defined(GATEWAY_MKS_SERIAL_INJECT_TEST) && \
    !defined(GATEWAY_PULSE1_2HZ_TEST) && \
    !defined(GATEWAY_SG90_CONTINUOUS_TEST) && \
    !defined(GATEWAY_SG90_SERIAL_TEST)

#define CM55_USB_DIAG_WINDOW_MS        (2500U)
#define CM55_USB_DIAG_POLL_INTERVAL_MS (100U)

static const char *cm55_usb_phase_name(uint32_t phase)
{
    switch (phase) {
    case CM55_USB_PHASE_RESET:            return "RESET";
    case CM55_USB_PHASE_BSP_READY:        return "BSP_READY";
    case CM55_USB_PHASE_PROTOCOL_READY:   return "PROTOCOL_READY";
    case CM55_USB_PHASE_TASK_ENTERED:     return "TASK_ENTERED";
    case CM55_USB_PHASE_STACK_INITIALIZED:return "STACK_INITIALIZED";
    case CM55_USB_PHASE_CDC_READY:        return "CDC_READY";
    case CM55_USB_PHASE_DEVICE_INFO_SET:  return "DEVICE_INFO_SET";
    case CM55_USB_PHASE_START_REQUESTED:  return "START_REQUESTED";
    case CM55_USB_PHASE_STARTED:          return "STARTED";
    case CM55_USB_PHASE_CONFIGURED:       return "CONFIGURED";
    case CM55_USB_PHASE_PANIC:            return "PANIC";
    case CM55_USB_PHASE_HARDFAULT:        return "HARDFAULT";
    default:                              return "UNKNOWN";
    }
}
#endif

static void cm55_usb_diag_invalidate(void)
{
#if defined(__DCACHE_PRESENT) && (__DCACHE_PRESENT == 1U)
    const uintptr_t start =
        (uintptr_t)CM55_USB_DIAG_ADDRESS & ~(uintptr_t)31U;
    SCB_InvalidateDCache_by_Addr((void *)start, CM55_USB_DIAG_BYTES);
#endif
    __DMB();
}

/* CM55 owns the DeepCraft USB device. Read its cache-coherent diagnostic
 * mailbox during a bounded startup window so COM3 can distinguish a core
 * boot failure from USB enumeration/configuration failure. */
static void start_cm55_and_report_usb(void)
{
    volatile const cm55_usb_diag_t *const diag =
        (volatile const cm55_usb_diag_t *)CM55_USB_DIAG_ADDRESS;
    uint32_t previous_phase = UINT32_MAX;
    uint32_t previous_usb_state = UINT32_MAX;
    uint32_t previous_cdc_valid = UINT32_MAX;
    uint32_t last_phase = UINT32_MAX;
    uint32_t last_heartbeat = 0U;
    uint32_t last_usb_state = 0U;
    uint32_t last_cdc_valid = 0U;
    bool diag_seen = false;

    printf("[CM55] enable image=0x%08lX diag=0x%08lX\r\n",
           (unsigned long)CY_CORTEX_M55_APPL_ADDR,
           (unsigned long)CM55_USB_DIAG_ADDRESS);
    Cy_SysEnableCM55(MXCM55, CY_CORTEX_M55_APPL_ADDR,
                     CY_SYS_CORE_WAIT_INFINITE);
    printf("[CM55] enable returned core_status=0x%08lX; waiting USB diag %lu ms\r\n",
           (unsigned long)Cy_SysGetCM55Status(MXCM55),
           (unsigned long)CM55_USB_DIAG_WINDOW_MS);

    for (uint32_t elapsed = 0U; elapsed < CM55_USB_DIAG_WINDOW_MS;
         elapsed += CM55_USB_DIAG_POLL_INTERVAL_MS) {
        cm55_usb_diag_invalidate();
        if (diag->magic == CM55_USB_DIAG_MAGIC) {
            const uint32_t phase = diag->phase;
            const uint32_t heartbeat = diag->heartbeat;
            const uint32_t usb_state = diag->usb_state;
            const uint32_t cdc_valid = diag->cdc_handle_valid;
            const uint32_t ep_bulk_in = diag->ep_bulk_in;
            const uint32_t ep_bulk_out = diag->ep_bulk_out;
            const uint32_t ep_interrupt_in = diag->ep_interrupt_in;

            diag_seen = true;
            last_phase = phase;
            last_heartbeat = heartbeat;
            last_usb_state = usb_state;
            last_cdc_valid = cdc_valid;
            if (phase != previous_phase || usb_state != previous_usb_state ||
                cdc_valid != previous_cdc_valid) {
                printf("[CM55-USB] t=%lu ms phase=%s(%lu) state=0x%08lX cdc_valid=%lu ep=%lu/%lu/%lu heartbeat=%lu\r\n",
                       (unsigned long)elapsed, cm55_usb_phase_name(phase),
                       (unsigned long)phase, (unsigned long)usb_state,
                       (unsigned long)cdc_valid,
                       (unsigned long)ep_bulk_in,
                       (unsigned long)ep_bulk_out,
                       (unsigned long)ep_interrupt_in,
                       (unsigned long)heartbeat);
                previous_phase = phase;
                previous_usb_state = usb_state;
                previous_cdc_valid = cdc_valid;
            }
        }
        Cy_SysLib_Delay(CM55_USB_DIAG_POLL_INTERVAL_MS);
    }

    if (diag_seen) {
        printf("[CM55-USB] startup result phase=%s(%lu) state=0x%08lX cdc_valid=%lu ep=%lu/%lu/%lu heartbeat=%lu core_status=0x%08lX\r\n",
               cm55_usb_phase_name(last_phase), (unsigned long)last_phase,
               (unsigned long)last_usb_state, (unsigned long)last_cdc_valid,
               (unsigned long)diag->ep_bulk_in,
               (unsigned long)diag->ep_bulk_out,
               (unsigned long)diag->ep_interrupt_in,
               (unsigned long)last_heartbeat,
               (unsigned long)Cy_SysGetCM55Status(MXCM55));
        if (last_phase == CM55_USB_PHASE_STARTED && last_cdc_valid != 0U)
            printf("[CM55-USB] device started; if Windows still has no COM port, check USB host/cable/enumeration (CONFIGURED phase not observed)\r\n");
    } else {
        cm55_usb_diag_invalidate();
        printf("[CM55-USB] ERROR: diagnostic mailbox not initialized; magic=0x%08lX core_status=0x%08lX\r\n",
               (unsigned long)diag->magic,
               (unsigned long)Cy_SysGetCM55Status(MXCM55));
    }
}

int main(void)
{
    if (CY_RSLT_SUCCESS != cybsp_init()) handle_app_error();
    init_retarget_io();
    printf("\r\nGateway CM33 FreeRTOS boot; debug UART ready\r\n");
    __enable_irq();

#if defined(GATEWAY_MG90S_TEST)
    if (!mg90s_test_run()) handle_app_error();
#elif defined(GATEWAY_RS485_ECHO_TEST)
    /* Standalone electrical/link diagnostic.  Keep Ethernet, the MKS
     * coordinator and all field outputs disabled so only SCB10 and its
     * isolated RS-485 transceiver can affect the test result. */
    if (!rs485_echo_test_init()) handle_app_error();
    rs485_echo_now_ms = 0U;
    Cy_SysTick_Init(CY_SYSTICK_CLOCK_SOURCE_CLK_CPU,
                    (SystemCoreClock / 1000U) - 1U);
    Cy_SysTick_SetCallback(0U, rs485_echo_tick_callback);
    printf("[RS485-ECHO] ready: %lu baud, 8N1, DIR_CTRL active-high\r\n",
           (unsigned long)GATEWAY_RS485_BAUD_RATE);
    for (;;) {
        rs485_echo_test_poll(rs485_echo_now_ms);
        __WFI();
    }
#elif defined(GATEWAY_MKS_SERIAL_INJECT_TEST)
    /* Dedicated MKS commissioner.  The host injects a RUN command over the
     * debug UART; this mode never starts Ethernet, CODESYS or FreeRTOS.
     * Do not rely on the secure-world SysTick callback here: this image is
     * intentionally standalone, so it owns an explicit 1 ms polling clock. */
    if (!mks_serial_inject_test_init()) handle_app_error();
    mks_serial_inject_now_ms = 0U;
    for (;;) {
        mks_serial_inject_test_poll(mks_serial_inject_now_ms);
        Cy_SysLib_Delay(1U);
        ++mks_serial_inject_now_ms;
    }
#elif defined(GATEWAY_PULSE1_2HZ_TEST)
    /* Dedicated GPIO signal-path test: no gateway or RTOS task is started. */
    if (!pulse1_2hz_test_run()) handle_app_error();
#elif defined(GATEWAY_SG90_CONTINUOUS_TEST)
    /* Dedicated open-loop continuous-rotation servo test. */
    if (!sg90_continuous_test_run()) handle_app_error();
#elif defined(GATEWAY_SG90_SERIAL_TEST)
    /* Dedicated hardware test: no gateway or RTOS task is started. */
    if (!sg90_serial_test_run()) handle_app_error();
#else
    gateway_di_identity_init();
    if (!gateway_di_identity_get().valid) {
        printf("[DI-ID] boot nonce unavailable; physical DI guard remains unavailable\r\n");
    }
    start_cm55_and_report_usb();
    gateway_app_init();
    if (!gateway_rtos_start()) handle_app_error();
#endif

    /* vTaskStartScheduler() should never return. */
    handle_app_error();
    return 0;
}
