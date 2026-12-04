/* USB CDC transport based on Infineon's DeepCraft Protocol v2 example. */
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#include <USB.h>
#include <USB_CDC.h>
#include <FreeRTOS.h>
#include <task.h>

#include "usbd.h"
#include "deepcraft_usb_diag.h"

#define USB_RX_POLL_TIMEOUT_MS (10U)

static USB_CDC_HANDLE add_cdc(usbd_t *usb)
{
    static U8 out_buffer[USB_HS_BULK_MAX_PACKET_SIZE];
    USB_CDC_INIT_DATA init_data;
    USB_ADD_EP_INFO bulk_in;
    USB_ADD_EP_INFO bulk_out;
    USB_ADD_EP_INFO int_in;

    memset(&init_data, 0, sizeof(init_data));
    memset(&bulk_in, 0, sizeof(bulk_in));
    memset(&bulk_out, 0, sizeof(bulk_out));
    memset(&int_in, 0, sizeof(int_in));
    bulk_in.InDir = USB_DIR_IN;
    bulk_in.MaxPacketSize = USB_HS_BULK_MAX_PACKET_SIZE;
    bulk_in.TransferType = USB_TRANSFER_TYPE_BULK;
    init_data.EPIn = USBD_AddEPEx(&bulk_in, NULL, 0U);
    bulk_out.InDir = USB_DIR_OUT;
    bulk_out.MaxPacketSize = USB_HS_BULK_MAX_PACKET_SIZE;
    bulk_out.TransferType = USB_TRANSFER_TYPE_BULK;
    init_data.EPOut = USBD_AddEPEx(&bulk_out, out_buffer, sizeof(out_buffer));
    int_in.InDir = USB_DIR_IN;
    int_in.Interval = 64U;
    int_in.MaxPacketSize = USB_HS_BULK_MAX_PACKET_SIZE;
    int_in.TransferType = USB_TRANSFER_TYPE_INT;
    init_data.EPInt = USBD_AddEPEx(&int_in, NULL, 0U);

    usb->ep_bulk_in = init_data.EPIn;
    usb->ep_bulk_out = init_data.EPOut;
    usb->ep_interrupt_in = init_data.EPInt;
    cm55_usb_diag_set_endpoints(usb->ep_bulk_in, usb->ep_bulk_out,
                                usb->ep_interrupt_in);
    if (init_data.EPIn == 0U || init_data.EPOut == 0U ||
        init_data.EPInt == 0U) {
        return -1;
    }
    return USBD_CDC_Add(&init_data);
}

static bool usb_read(pb_istream_t *stream, pb_byte_t *buffer, size_t count)
{
    usbd_t *usb = (usbd_t *)stream->state;
    pb_byte_t discard[64];
    size_t offset = 0U;

    /* Keep the protocol parser and the stream transmitter in this one task:
     * nanopb asks for exact byte counts, while DeepCraft output DataChunks are
     * allowed between host requests.  ReceivePoll lets us service the active
     * device every 10 ms without a second task writing/interleaving USB data. */
    while (offset < count) {
        size_t request = count - offset;
        pb_byte_t *destination = buffer != NULL ? buffer + offset : discard;
        int received;

        if (buffer == NULL && request > sizeof(discard)) {
            request = sizeof(discard);
        }

        if ((USBD_GetState() & USB_STAT_CONFIGURED) != USB_STAT_CONFIGURED) {
            return false;
        }

        received = USBD_CDC_ReceivePoll(
            usb->usb_cdcHandle, destination,
            (unsigned)request, USB_RX_POLL_TIMEOUT_MS);
        if (received < 0 || (size_t)received > request) {
            return false;
        }
        if (received > 0) {
            offset += (size_t)received;
        }

        /* Also poll after received packets, not only on timeout. The stream
         * callback itself rate-limits samples and only emits new frames. */
        (void)protocol_call_device_poll(usb->protocol, &usb->ostream);
    }
    return true;
}

static bool usb_write(pb_ostream_t *stream, const pb_byte_t *buffer, size_t count)
{
    usbd_t *usb = (usbd_t *)stream->state;
    int written;
    if ((USBD_GetState() & USB_STAT_CONFIGURED) != USB_STAT_CONFIGURED) {
        return false;
    }
    written = USBD_CDC_Write(usb->usb_cdcHandle, buffer, (unsigned)count, 0);
    if (written != (int)count)
        return false;
    return USBD_CDC_WaitForTX(usb->usb_cdcHandle, 0U) == 0;
}

void usbd_task(void *argument)
{
    protocol_t *protocol = (protocol_t *)argument;
    static usbd_t usb;
    static char serial[38];
    const pb_byte_t *uuid = protocol->board.serial.uuid;

    cm55_usb_diag_publish(CM55_USB_PHASE_TASK_ENTERED, 0U, 0U);

    (void)snprintf(serial, sizeof(serial),
                   "%02X%02X%02X%02X-%02X%02X-%02X%02X-%02X%02X-%02X%02X%02X%02X%02X%02X",
                   uuid[0], uuid[1], uuid[2], uuid[3], uuid[4], uuid[5],
                   uuid[6], uuid[7], uuid[8], uuid[9], uuid[10], uuid[11],
                   uuid[12], uuid[13], uuid[14], uuid[15]);
    usb.protocol = protocol;
    usb.usb_deviceInfo.sSerialNumber = serial;
    /* Prototype IDs inherited from the Infineon reference application.
       Allocate a product VID/PID before commercial release. */
    usb.usb_deviceInfo.VendorId = 0x058BU;
    usb.usb_deviceInfo.ProductId = 0x027DU;
    usb.usb_deviceInfo.sVendorName = "PSoC E84 SCARA";
    usb.usb_deviceInfo.sProductName = "DeepCraft SCARA Live";

    USBD_Init();
    cm55_usb_diag_publish(CM55_USB_PHASE_STACK_INITIALIZED,
                          (uint32_t)USBD_GetState(), 0U);
    usb.usb_cdcHandle = add_cdc(&usb);
    cm55_usb_diag_publish(CM55_USB_PHASE_CDC_READY,
                          (uint32_t)USBD_GetState(),
                          (usb.usb_cdcHandle >= 0) ? 1U : 0U);
    USBD_SetDeviceInfo(&usb.usb_deviceInfo);
    cm55_usb_diag_publish(CM55_USB_PHASE_DEVICE_INFO_SET,
                          (uint32_t)USBD_GetState(),
                          (usb.usb_cdcHandle >= 0) ? 1U : 0U);
    /* This phase is intentionally published before the library call: if it
       remains visible, USB hardware start did not return. */
    cm55_usb_diag_publish(CM55_USB_PHASE_START_REQUESTED,
                          (uint32_t)USBD_GetState(),
                          (usb.usb_cdcHandle >= 0) ? 1U : 0U);
    USBD_Start();
    cm55_usb_diag_publish(CM55_USB_PHASE_STARTED,
                          (uint32_t)USBD_GetState(),
                          (usb.usb_cdcHandle >= 0) ? 1U : 0U);
    usb.istream = (pb_istream_t){usb_read, &usb, SIZE_MAX, 0U};
    usb.ostream = (pb_ostream_t){usb_write, &usb, SIZE_MAX, 0U, NULL};

    for (;;) {
        static TickType_t next_report;
        while ((USBD_GetState() & USB_STAT_CONFIGURED) != USB_STAT_CONFIGURED) {
            if (xTaskGetTickCount() >= next_report) {
                cm55_usb_diag_publish(CM55_USB_PHASE_STARTED,
                                      (uint32_t)USBD_GetState(),
                                      (usb.usb_cdcHandle >= 0) ? 1U : 0U);
                next_report = xTaskGetTickCount() + pdMS_TO_TICKS(1000U);
            }
            vTaskDelay(pdMS_TO_TICKS(50U));
        }
        cm55_usb_diag_publish(CM55_USB_PHASE_CONFIGURED,
                              (uint32_t)USBD_GetState(),
                              (usb.usb_cdcHandle >= 0) ? 1U : 0U);
        /* protocol_process_request() handles the host's Start/Stop commands.
         * Do not force a stop after every request: Studio sends configuration
         * and start as separate protocol transactions. usb_read() uses timed
         * receive polling to send active DataChunks between those requests. */
        (void)protocol_process_request(protocol, &usb.istream, &usb.ostream);
    }
}
