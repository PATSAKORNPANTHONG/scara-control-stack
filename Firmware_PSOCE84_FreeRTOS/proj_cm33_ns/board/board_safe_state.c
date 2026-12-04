/* Safe-state implementation. Hardware-specific output writes live here. */
#include "board_safe_state.h"
#include "cycfg_pins.h"

void board_safe_state_apply(void)
{
    /* Pulse pins feed an isolator whose default state is not a substitute for
     * an application safe state. Force all three MCU-side inputs LOW. */
    Cy_GPIO_Write(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN, 0U);
    Cy_GPIO_Write(PULSE_GEN_2_PORT, PULSE_GEN_2_PIN, 0U);
    Cy_GPIO_Write(PULSE_GEN_3_PORT, PULSE_GEN_3_PIN, 0U);
    Cy_GPIO_SetHSIOM(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetHSIOM(PULSE_GEN_2_PORT, PULSE_GEN_2_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetHSIOM(PULSE_GEN_3_PORT, PULSE_GEN_3_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetDrivemode(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN,
                         CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetDrivemode(PULSE_GEN_2_PORT, PULSE_GEN_2_PIN,
                         CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetDrivemode(PULSE_GEN_3_PORT, PULSE_GEN_3_PIN,
                         CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_Write(DIR_CTRL_PORT, DIR_CTRL_PIN, 0U);
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_GPIO_Write(ETH_RST_PORT, ETH_RST_PIN, 1U);
}

void board_safe_state_init(void) { board_safe_state_apply(); }

void board_w5500_set_reset(bool asserted)
{
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_GPIO_Write(ETH_RST_PORT, ETH_RST_PIN, asserted ? 0U : 1U);
}
