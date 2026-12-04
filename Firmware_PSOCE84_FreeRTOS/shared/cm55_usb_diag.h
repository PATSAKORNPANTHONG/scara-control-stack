/* CM55 -> CM33 USB bring-up diagnostic mailbox, separate from the datalog ABI. */
#ifndef CM55_USB_DIAG_H
#define CM55_USB_DIAG_H

#include <stdint.h>
#include "cm55_datalog_shared.h"

#define CM55_USB_DIAG_MAGIC \
    (0x55534231UL) /* "USB1" */
#define CM55_USB_DIAG_ADDRESS \
    (CM55_DATALOG_SHARED_ADDRESS + CM55_DATALOG_SHARED_REGION_BYTES - \
     (3U * CM55_DATALOG_CACHE_LINE_BYTES))
#define CM55_USB_DIAG_BYTES (3U * CM55_DATALOG_CACHE_LINE_BYTES)

typedef enum
{
    CM55_USB_PHASE_RESET = 0U,
    CM55_USB_PHASE_BSP_READY = 1U,
    CM55_USB_PHASE_PROTOCOL_READY = 2U,
    CM55_USB_PHASE_TASK_ENTERED = 3U,
    CM55_USB_PHASE_STACK_INITIALIZED = 4U,
    CM55_USB_PHASE_CDC_READY = 5U,
    CM55_USB_PHASE_DEVICE_INFO_SET = 6U,
    CM55_USB_PHASE_START_REQUESTED = 7U,
    CM55_USB_PHASE_STARTED = 8U,
    CM55_USB_PHASE_CONFIGURED = 9U,
    CM55_USB_PHASE_PANIC = 0xEEU,
    CM55_USB_PHASE_HARDFAULT = 0xEFU
} cm55_usb_phase_t;

typedef struct
{
    volatile uint32_t magic;
    volatile uint32_t phase;
    volatile uint32_t heartbeat;
    volatile uint32_t usb_state;
    volatile uint32_t cdc_handle_valid;
    volatile uint32_t ep_bulk_in;
    volatile uint32_t ep_bulk_out;
    volatile uint32_t ep_interrupt_in;
    volatile uint32_t live_source;
    volatile uint32_t live_start_count;
    volatile uint32_t live_poll_count;
    volatile uint32_t live_fresh_frame_count;
    volatile uint32_t live_no_frame_count;
    volatile uint32_t live_chunks_sent;
    volatile uint32_t live_chunk_errors;
    volatile uint32_t live_last_source_sequence;
    volatile uint32_t live_source_gap_frames;
    volatile uint32_t live_local_records_overwritten;
    volatile uint32_t live_source_boot_count;
    volatile uint32_t live_last_source_timestamp_ms;
    volatile uint32_t live_ina_valid_mask;
    volatile uint32_t live_position_valid_mask;
    volatile uint32_t live_speed_valid_mask;
    volatile uint32_t live_reserved;
} cm55_usb_diag_t;

_Static_assert(sizeof(cm55_usb_diag_t) == CM55_USB_DIAG_BYTES,
               "USB diagnostic must occupy exactly three cache lines");

#endif /* CM55_USB_DIAG_H */
