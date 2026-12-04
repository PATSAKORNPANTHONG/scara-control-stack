#include "deepcraft_usb_diag.h"

#include "cy_pdl.h"

static volatile cm55_usb_diag_t *const usb_diag =
    (volatile cm55_usb_diag_t *)CM55_USB_DIAG_ADDRESS;

static void clean_diag(void)
{
#if defined(__DCACHE_PRESENT) && (__DCACHE_PRESENT == 1U)
    SCB_CleanDCache_by_Addr((void *)usb_diag,
                            (int32_t)sizeof(*usb_diag));
#endif
    __DMB();
}

void cm55_usb_diag_init(void)
{
    usb_diag->magic = 0U;
    usb_diag->phase = CM55_USB_PHASE_BSP_READY;
    usb_diag->heartbeat = 1U;
    usb_diag->usb_state = 0U;
    usb_diag->cdc_handle_valid = 0U;
    usb_diag->ep_bulk_in = 0U;
    usb_diag->ep_bulk_out = 0U;
    usb_diag->ep_interrupt_in = 0U;
    usb_diag->live_source = 0U;
    usb_diag->live_start_count = 0U;
    usb_diag->live_poll_count = 0U;
    usb_diag->live_fresh_frame_count = 0U;
    usb_diag->live_no_frame_count = 0U;
    usb_diag->live_chunks_sent = 0U;
    usb_diag->live_chunk_errors = 0U;
    usb_diag->live_last_source_sequence = 0U;
    usb_diag->live_source_gap_frames = 0U;
    usb_diag->live_local_records_overwritten = 0U;
    usb_diag->live_source_boot_count = 0U;
    usb_diag->live_last_source_timestamp_ms = 0U;
    usb_diag->live_ina_valid_mask = 0U;
    usb_diag->live_position_valid_mask = 0U;
    usb_diag->live_speed_valid_mask = 0U;
    usb_diag->live_reserved = 0U;
    __DMB();
    usb_diag->magic = CM55_USB_DIAG_MAGIC;
    clean_diag();
}

void cm55_usb_diag_publish(cm55_usb_phase_t phase, uint32_t usb_state,
                           uint32_t cdc_handle_valid)
{
    usb_diag->phase = (uint32_t)phase;
    usb_diag->heartbeat++;
    usb_diag->usb_state = usb_state;
    usb_diag->cdc_handle_valid = cdc_handle_valid;
    clean_diag();
}

void cm55_usb_diag_set_endpoints(uint32_t ep_bulk_in, uint32_t ep_bulk_out,
                                 uint32_t ep_interrupt_in)
{
    usb_diag->ep_bulk_in = ep_bulk_in;
    usb_diag->ep_bulk_out = ep_bulk_out;
    usb_diag->ep_interrupt_in = ep_interrupt_in;
    clean_diag();
}

void cm55_usb_diag_publish_live(uint32_t source, uint32_t start_count,
                                uint32_t poll_count,
                                uint32_t fresh_frame_count,
                                uint32_t no_frame_count,
                                uint32_t chunks_sent,
                                uint32_t chunk_errors,
                                uint32_t last_source_sequence,
                                uint32_t source_gap_frames,
                                uint32_t local_records_overwritten,
                                uint32_t source_boot_count,
                                uint32_t last_source_timestamp_ms,
                                uint32_t ina_valid_mask,
                                uint32_t position_valid_mask,
                                uint32_t speed_valid_mask)
{
    usb_diag->live_source = source;
    usb_diag->live_start_count = start_count;
    usb_diag->live_poll_count = poll_count;
    usb_diag->live_fresh_frame_count = fresh_frame_count;
    usb_diag->live_no_frame_count = no_frame_count;
    usb_diag->live_chunks_sent = chunks_sent;
    usb_diag->live_chunk_errors = chunk_errors;
    usb_diag->live_last_source_sequence = last_source_sequence;
    usb_diag->live_source_gap_frames = source_gap_frames;
    usb_diag->live_local_records_overwritten = local_records_overwritten;
    usb_diag->live_source_boot_count = source_boot_count;
    usb_diag->live_last_source_timestamp_ms = last_source_timestamp_ms;
    usb_diag->live_ina_valid_mask = ina_valid_mask;
    usb_diag->live_position_valid_mask = position_valid_mask;
    usb_diag->live_speed_valid_mask = speed_valid_mask;
    clean_diag();
}
