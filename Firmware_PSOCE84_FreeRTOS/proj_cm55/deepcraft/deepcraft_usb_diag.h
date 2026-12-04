#ifndef DEEPCRAFT_USB_DIAG_WRITER_H
#define DEEPCRAFT_USB_DIAG_WRITER_H

#include <stdint.h>
#include "../../shared/cm55_usb_diag.h"

void cm55_usb_diag_init(void);
void cm55_usb_diag_publish(cm55_usb_phase_t phase, uint32_t usb_state,
                           uint32_t cdc_handle_valid);
void cm55_usb_diag_set_endpoints(uint32_t ep_bulk_in, uint32_t ep_bulk_out,
                                 uint32_t ep_interrupt_in);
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
                                uint32_t speed_valid_mask);

#endif /* DEEPCRAFT_USB_DIAG_WRITER_H */
