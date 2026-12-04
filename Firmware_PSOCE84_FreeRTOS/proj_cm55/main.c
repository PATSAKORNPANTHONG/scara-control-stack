/*******************************************************************************
* File Name        : main.c
*
* Description      : This source file contains the main routine for CM55 CPU
*
* Related Document : See README.md
*
********************************************************************************
 * (c) 2023-2026, Infineon Technologies AG, or an affiliate of Infineon
 * Technologies AG. All rights reserved.
 * This software, associated documentation and materials ("Software") is
 * owned by Infineon Technologies AG or one of its affiliates ("Infineon")
 * and is protected by and subject to worldwide patent protection, worldwide
 * copyright laws, and international treaty provisions. Therefore, you may use
 * this Software only as provided in the license agreement accompanying the
 * software package from which you obtained this Software. If no license
 * agreement applies, then any use, reproduction, modification, translation, or
 * compilation of this Software is prohibited without the express written
 * permission of Infineon.
 *
 * Disclaimer: UNLESS OTHERWISE EXPRESSLY AGREED WITH INFINEON, THIS SOFTWARE
 * IS PROVIDED AS-IS, WITH NO WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
 * INCLUDING, BUT NOT LIMITED TO, ALL WARRANTIES OF NON-INFRINGEMENT OF
 * THIRD-PARTY RIGHTS AND IMPLIED WARRANTIES SUCH AS WARRANTIES OF FITNESS FOR A
 * SPECIFIC USE/PURPOSE OR MERCHANTABILITY.
 * Infineon reserves the right to make changes to the Software without notice.
 * You are responsible for properly designing, programming, and testing the
 * functionality and safety of your intended application of the Software, as
 * well as complying with any legal requirements related to its use. Infineon
 * does not guarantee that the Software will be free from intrusion, data theft
 * or loss, or other breaches ("Security Breaches"), and Infineon shall have
 * no liability arising out of any Security Breaches. Unless otherwise
 * explicitly approved by Infineon, the Software may not be used in any
 * application where a failure of the Product or any consequences of the use
 * thereof can reasonably be expected to result in personal injury.
*******************************************************************************/

/*******************************************************************************
* Header File
*******************************************************************************/
#include "cybsp.h"
#include <FreeRTOS.h>
#include <task.h>

#include "cm55_datalog.h"
#include "deepcraft_demo.h"
#include "deepcraft_usb_diag.h"
#include "payload_inference_task.h"
#include "protocol/protocol.h"
#include "usbd.h"

#define MAILBOX_TASK_STACK_WORDS (512U)
#define USB_TASK_STACK_WORDS     (1024U)
#define MAILBOX_TASK_PRIORITY    (2U)
#define USB_TASK_PRIORITY        (3U)

static void cm55_mailbox_task(void *argument)
{
    (void)argument;
    for (;;) {
        (void)cm55_datalog_poll(32U);
        (void)cm55_datalog_service_storage(32U);
        vTaskDelay(pdMS_TO_TICKS(1U));
    }
}

__attribute__((used, noreturn)) void cm55_hardfault_capture(uint32_t *stack_frame)
{
    cm55_usb_diag_publish(CM55_USB_PHASE_HARDFAULT, SCB->CFSR,
                          stack_frame[6]);
    for (;;) __NOP();
}

__attribute__((naked)) void HardFault_Handler(void)
{
    __asm volatile(
        "tst lr, #4              \n"
        "ite eq                  \n"
        "mrseq r0, msp           \n"
        "mrsne r0, psp           \n"
        "b cm55_hardfault_capture\n");
}

/*******************************************************************************
* Function Name: main
********************************************************************************
* Summary:
* This is the main function for CM55 application. 
* 
* CM33 application enables the CM55 CPU and then the CM55 CPU enters 
* deep sleep.
* 
* Parameters:
*  void
*
* Return:
*  int
*
*******************************************************************************/
int main(void)
{
    static const uint8_t serial_uuid[16] = {
        0x53U, 0x43U, 0x41U, 0x52U, 0x41U, 0x2DU, 0x45U, 0x38U,
        0x34U, 0x2DU, 0x44U, 0x43U, 0x2DU, 0x30U, 0x30U, 0x32U
    };
    const protocol_Version firmware_version = {
        .major = 1U, .minor = 2U, .build = 20261017U, .revision = 0U
    };
    protocol_t *protocol;

    if (cybsp_init() != CY_RSLT_SUCCESS)
        CY_ASSERT(0);

    __enable_irq();
    cm55_usb_diag_init();
    cm55_datalog_init();

    protocol = protocol_create("PSoC E84 SCARA Live", serial_uuid,
                               firmware_version);
    if (protocol == NULL || !deepcraft_demo_register(protocol))
        CY_ASSERT(0);
    cm55_usb_diag_publish(CM55_USB_PHASE_PROTOCOL_READY, 0U, 0U);

    if (!cm55_payload_inference_start() ||
        xTaskCreate(cm55_mailbox_task, "cm55_mail", MAILBOX_TASK_STACK_WORDS,
                    NULL, MAILBOX_TASK_PRIORITY, NULL) != pdPASS ||
        xTaskCreate(usbd_task, "deepcraft_usb", USB_TASK_STACK_WORDS,
                    protocol, USB_TASK_PRIORITY, NULL) != pdPASS)
        CY_ASSERT(0);
    vTaskStartScheduler();
    CY_ASSERT(0);
    return 0;
}

/* [] END OF FILE */
