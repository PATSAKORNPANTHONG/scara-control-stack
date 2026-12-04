/*
 * Three-channel TCPWM pulse generator for the isolated field terminals.
 *
 * Device Configurator allocation:
 *   PULSE_GEN_1 / P16.4 -> TCPWM0 group 1 counter 4, LINE260
 *   PULSE_GEN_2 / P16.6 -> TCPWM0 group 0 counter 6, LINE6
 *   PULSE_GEN_3 / P17.4 -> TCPWM0 group 0 counter 4, LINE_COMPL4
 *
 * Every channel has its own counter, so enable and frequency are independent.
 * The signals pass through ISO6740 and an inverting TPL7407 low-side driver.
 * Disabling first returns the MCU pin mux to GPIO and drives LOW, which turns
 * the TPL7407 sink off. The field terminal then needs its normal field-side
 * load/pull-up; it is not a push-pull voltage source.
 *
 * Step mode supports continuous pulses only (count == 0). Pulse 1 additionally
 * supports a 50 Hz RC-servo mode.  In that mode TCPWM output polarity is
 * inverted so the second inversion in TPL7407 restores an active-high pulse at
 * the field terminal.
 */
#include "gateway_pulse_output.h"

#include "cy_gpio.h"
#include "cy_sysclk.h"
#include "cy_tcpwm.h"
#include "cy_tcpwm_pwm.h"
#include "cycfg_peripheral_clocks.h"
#include "cycfg_peripherals.h"
#include "cycfg_pins.h"
#include "gateway_io_map.h"

#define PULSE_CHANNEL_COUNT       (3U)
#define PULSE_MIN_FREQUENCY_HZ (20000U)
#define PULSE_MAX_FREQUENCY_HZ (50000U)
#define SERVO_FREQUENCY_HZ        (50U)
#define SERVO_MIN_PULSE_US       (500U)
#define SERVO_MAX_PULSE_US      (2500U)
#define SERVO_CLOCK_DIVIDER        (8U)
#define TCPWM_16BIT_TICKS       (65536UL)
#define PULSE_MODE_STEP            (0U)
#define PULSE_MODE_SERVO           (1U)

typedef struct {
    TCPWM_Type *hw;
    uint32_t counter_num;
    const cy_stc_tcpwm_pwm_config_t *config;
    en_clk_dst_t clock_dst;
    GPIO_PRT_Type *port;
    uint32_t pin;
    en_hsiom_sel_t hsiom;
    bool initialized;
    bool running;
    uint32_t clock_hz;
    uint32_t requested_hz;
    uint32_t actual_hz;
    uint16_t active_mode;
    uint16_t servo_pulse_us;
    bool output_inverted;
    uint32_t clock_prescaler;
} pulse_channel_t;

static pulse_channel_t pulse_channels[PULSE_CHANNEL_COUNT] = {
    {
        GATEWAY_PULSE_PWM_1_HW, GATEWAY_PULSE_PWM_1_NUM,
        &GATEWAY_PULSE_PWM_1_config,
        (en_clk_dst_t)PCLK_TCPWM0_CLOCK_COUNTER_EN260,
        PULSE_GEN_1_PORT, PULSE_GEN_1_PIN, PULSE_GEN_1_HSIOM,
        false, false, 0U, 0U, 0U, PULSE_MODE_STEP, 0U, false,
        CY_TCPWM_PWM_PRESCALER_DIVBY_1
    },
    {
        GATEWAY_PULSE_PWM_2_HW, GATEWAY_PULSE_PWM_2_NUM,
        &GATEWAY_PULSE_PWM_2_config,
        (en_clk_dst_t)PCLK_TCPWM0_CLOCK_COUNTER_EN6,
        PULSE_GEN_2_PORT, PULSE_GEN_2_PIN, PULSE_GEN_2_HSIOM,
        false, false, 0U, 0U, 0U, PULSE_MODE_STEP, 0U, false,
        CY_TCPWM_PWM_PRESCALER_DIVBY_1
    },
    {
        CYBSP_PWM_DVP_CAM_CTRL_HW, CYBSP_PWM_DVP_CAM_CTRL_NUM,
        &CYBSP_PWM_DVP_CAM_CTRL_config,
        (en_clk_dst_t)PCLK_TCPWM0_CLOCK_COUNTER_EN4,
        PULSE_GEN_3_PORT, PULSE_GEN_3_PIN, PULSE_GEN_3_HSIOM,
        false, false, 0U, 0U, 0U, PULSE_MODE_STEP, 0U, false,
        CY_TCPWM_PWM_PRESCALER_DIVBY_1
    }
};

static void force_pin_low(const pulse_channel_t *channel)
{
    /* Program the latch before enabling the strong GPIO driver. This prevents
     * a short HIGH glitch while changing the HSIOM route. */
    Cy_GPIO_Write(channel->port, channel->pin, 0U);
    Cy_GPIO_SetHSIOM(channel->port, channel->pin, HSIOM_SEL_GPIO);
    Cy_GPIO_SetDrivemode(channel->port, channel->pin,
                         CY_GPIO_DM_STRONG_IN_OFF);
}

static void stop_channel(pulse_channel_t *channel)
{
    force_pin_low(channel);
    if (channel->initialized) {
        Cy_TCPWM_TriggerStopOrKill_Single(channel->hw,
                                          channel->counter_num);
        Cy_TCPWM_PWM_Disable(channel->hw, channel->counter_num);
        Cy_TCPWM_PWM_SetCounter(channel->hw, channel->counter_num, 0U);
    }
    channel->running = false;
    channel->requested_hz = 0U;
    channel->actual_hz = 0U;
    channel->active_mode = PULSE_MODE_STEP;
    channel->servo_pulse_us = 0U;
}

static bool configure_counter(pulse_channel_t *channel, bool inverted,
                              uint32_t clock_prescaler)
{
    cy_stc_tcpwm_pwm_config_t config;

    if (!channel->initialized) return false;
    if (channel->output_inverted == inverted &&
        channel->clock_prescaler == clock_prescaler) return true;

    /* The pin is already forced LOW by stop_channel(). Re-initialize only the
     * selected counter; the other pulse channels continue independently. */
    Cy_TCPWM_PWM_DeInit(channel->hw, channel->counter_num, channel->config);
    config = *channel->config;
    config.clockPrescaler = clock_prescaler;
    /* Route the regular PWM line and apply the requested polarity with the
     * TCPWM PWM inversion bit.  This exactly matches the known-good GPIO
     * diagnostic: PULSE_GEN_1 must be LOW during the desired servo pulse so
     * the following TPL7407 low-side inverter releases the field terminal
     * HIGH.  Selecting INVERTED_PWM_SIGNAL through LINE_SEL was ambiguous on
     * this route and did not reproduce that GPIO waveform. */
    config.invertPWMOut = inverted ?
        CY_TCPWM_PWM_INVERT_ENABLE : CY_TCPWM_PWM_INVERT_DISABLE;
    config.line_out_sel = CY_TCPWM_OUTPUT_PWM_SIGNAL;
    config.line_out_sel_buff = CY_TCPWM_OUTPUT_PWM_SIGNAL;
    if (Cy_TCPWM_PWM_Init(channel->hw, channel->counter_num, &config) !=
        CY_TCPWM_SUCCESS) {
        channel->initialized = false;
        return false;
    }
    channel->output_inverted = inverted;
    channel->clock_prescaler = clock_prescaler;
    return true;
}

void gateway_pulse_output_apply_safe(void)
{
    uint32_t channel_index;

    for (channel_index = 0U; channel_index < PULSE_CHANNEL_COUNT;
         channel_index++) {
        stop_channel(&pulse_channels[channel_index]);
    }
}

bool gateway_pulse_output_init(void)
{
    uint32_t channel_index;
    bool all_ready = true;

    /* Pins must be safe before any counter is configured. */
    for (channel_index = 0U; channel_index < PULSE_CHANNEL_COUNT;
         channel_index++) {
        pulse_channel_t *channel = &pulse_channels[channel_index];

        force_pin_low(channel);
        channel->clock_hz = Cy_SysClk_PeriPclkGetFrequency(
            channel->clock_dst,
            CYBSP_PWM_DVP_CAM_CTRL_CLK_DIV_HW,
            CYBSP_PWM_DVP_CAM_CTRL_CLK_DIV_NUM);
        channel->initialized =
            (channel->clock_hz != 0U) &&
            (Cy_TCPWM_PWM_Init(channel->hw, channel->counter_num,
                               channel->config) == CY_TCPWM_SUCCESS);
        channel->output_inverted = false;
        channel->clock_prescaler = channel->config->clockPrescaler;
        if (!channel->initialized) all_ready = false;
    }

    gateway_pulse_output_apply_safe();
    return all_ready;
}

static bool start_continuous(pulse_channel_t *channel,
                             uint32_t frequency_hz)
{
    uint32_t period_ticks;
    uint32_t compare_ticks;

    if (!channel->initialized ||
        frequency_hz < PULSE_MIN_FREQUENCY_HZ ||
        frequency_hz > PULSE_MAX_FREQUENCY_HZ) {
        return false;
    }

    /* Nearest-integer divider. TCPWM counts from 0 through period inclusive. */
    period_ticks = (channel->clock_hz + (frequency_hz / 2U)) / frequency_hz;
    if (period_ticks < 2U || period_ticks > TCPWM_16BIT_TICKS) return false;
    compare_ticks = period_ticks / 2U;

    /* Keep only this physical pin LOW while changing its period and phase;
     * the other two independent channels continue running. */
    stop_channel(channel);
    if (!configure_counter(channel, false,
                           CY_TCPWM_PWM_PRESCALER_DIVBY_1)) return false;
    Cy_TCPWM_PWM_SetPeriod0(channel->hw, channel->counter_num,
                            period_ticks - 1U);
    Cy_TCPWM_PWM_SetCompare0Val(channel->hw, channel->counter_num,
                                compare_ticks);
    if (Cy_TCPWM_PWM_GetPeriod0(channel->hw, channel->counter_num) !=
            period_ticks - 1U ||
        Cy_TCPWM_PWM_GetCompare0Val(channel->hw, channel->counter_num) !=
            compare_ticks) return false;
    Cy_TCPWM_PWM_Enable(channel->hw, channel->counter_num);
    Cy_TCPWM_TriggerStart_Single(channel->hw, channel->counter_num);

    /* Route the pin only after the running waveform has a defined phase. */
    Cy_GPIO_SetDrivemode(channel->port, channel->pin,
                         CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetHSIOM(channel->port, channel->pin, channel->hsiom);
    channel->requested_hz = frequency_hz;
    channel->actual_hz = channel->clock_hz / period_ticks;
    channel->running = true;
    return true;
}

static bool start_servo(pulse_channel_t *channel, uint16_t pulse_width_us)
{
    uint32_t period_ticks;
    uint32_t pulse_ticks;
    uint32_t timer_clock_hz;

    if (!channel->initialized ||
        pulse_width_us < SERVO_MIN_PULSE_US ||
        pulse_width_us > SERVO_MAX_PULSE_US) {
        return false;
    }

    /* PULSE1 is a 16-bit TCPWM counter. At the generated ~24 MHz peripheral
     * clock, a direct 50 Hz period needs ~481k ticks and would be truncated.
     * Divide inside this counter only; shared peripheral clocks and the other
     * pulse channels remain unchanged. */
    timer_clock_hz = channel->clock_hz / SERVO_CLOCK_DIVIDER;
    period_ticks = (timer_clock_hz + (SERVO_FREQUENCY_HZ / 2U)) /
                   SERVO_FREQUENCY_HZ;
    pulse_ticks = (uint32_t)((((uint64_t)timer_clock_hz * pulse_width_us) +
                              500000ULL) / 1000000ULL);
    if (timer_clock_hz == 0U || period_ticks < 2U ||
        period_ticks > TCPWM_16BIT_TICKS || pulse_ticks == 0U ||
        pulse_ticks >= period_ticks) {
        return false;
    }

    stop_channel(channel);
    /* Normal TCPWM PWM is active-high for compare ticks. Invert it at the MCU
     * so the inverting low-side field driver produces the required active-high
     * SG90 signal. */
    if (!configure_counter(channel, true,
                           CY_TCPWM_PWM_PRESCALER_DIVBY_8)) return false;
    Cy_TCPWM_PWM_SetPeriod0(channel->hw, channel->counter_num,
                            period_ticks - 1U);
    Cy_TCPWM_PWM_SetCompare0Val(channel->hw, channel->counter_num,
                                pulse_ticks);
    /* Read back the programmed registers. This catches counter-width
     * truncation instead of reporting a calculated 50 Hz as if hardware had
     * accepted it. */
    if (Cy_TCPWM_PWM_GetPeriod0(channel->hw, channel->counter_num) !=
            period_ticks - 1U ||
        Cy_TCPWM_PWM_GetCompare0Val(channel->hw, channel->counter_num) !=
            pulse_ticks) return false;
    Cy_TCPWM_PWM_Enable(channel->hw, channel->counter_num);
    Cy_TCPWM_TriggerStart_Single(channel->hw, channel->counter_num);
    Cy_GPIO_SetDrivemode(channel->port, channel->pin,
                         CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetHSIOM(channel->port, channel->pin, channel->hsiom);
    channel->requested_hz = SERVO_FREQUENCY_HZ;
    channel->actual_hz = timer_clock_hz / period_ticks;
    channel->active_mode = PULSE_MODE_SERVO;
    channel->servo_pulse_us = pulse_width_us;
    channel->running = true;
    return true;
}

void gateway_pulse_output_poll(void)
{
    uint32_t channel_index;
    uint16_t enable_image[PULSE_CHANNEL_COUNT];
    uint32_t frequency_image[PULSE_CHANNEL_COUNT];
    uint32_t count_image[PULSE_CHANNEL_COUNT];
    uint16_t pulse1_mode;
    uint16_t pulse1_servo_width_us;

    /* Snapshot all channels under one map lock. Apart from reducing mutex
     * traffic, this guarantees that one poll sees one atomic pulse commit. */
    if (!gateway_io_map_get_pulse_image(enable_image, frequency_image,
                                        count_image)) {
        gateway_pulse_output_apply_safe();
        return;
    }
    if (!gateway_io_map_get_pulse1_servo(&pulse1_mode,
                                         &pulse1_servo_width_us)) {
        gateway_pulse_output_apply_safe();
        return;
    }

    for (channel_index = 0U; channel_index < PULSE_CHANNEL_COUNT;
         channel_index++) {
        pulse_channel_t *channel = &pulse_channels[channel_index];
        const uint16_t enable = enable_image[channel_index];
        const uint32_t frequency_hz = frequency_image[channel_index];
        const uint32_t count = count_image[channel_index];

        if (enable == 0U) {
            if (channel->running) stop_channel(channel);
            continue;
        }

        if (channel_index == 0U && pulse1_mode == PULSE_MODE_SERVO) {
            if (frequency_hz != SERVO_FREQUENCY_HZ || count != 0U ||
                pulse1_servo_width_us < SERVO_MIN_PULSE_US ||
                pulse1_servo_width_us > SERVO_MAX_PULSE_US) {
                stop_channel(channel);
                continue;
            }
            if (!channel->running ||
                channel->active_mode != PULSE_MODE_SERVO ||
                channel->servo_pulse_us != pulse1_servo_width_us) {
                if (!start_servo(channel, pulse1_servo_width_us))
                    stop_channel(channel);
            }
            continue;
        }

        /* The Modbus layer also validates these values. Keep this hardware
         * guard so a future map regression cannot create an unsafe output. */
        if (enable != 1U || count != 0U ||
            frequency_hz < PULSE_MIN_FREQUENCY_HZ ||
            frequency_hz > PULSE_MAX_FREQUENCY_HZ) {
            stop_channel(channel);
            continue;
        }

        if (!channel->running || channel->active_mode != PULSE_MODE_STEP ||
            frequency_hz != channel->requested_hz) {
            if (!start_continuous(channel, frequency_hz))
                stop_channel(channel);
        }
    }
}

bool gateway_pulse_output_is_running(uint8_t channel_index)
{
    return channel_index < PULSE_CHANNEL_COUNT &&
           pulse_channels[channel_index].running;
}

uint32_t gateway_pulse_output_actual_frequency_hz(uint8_t channel_index)
{
    return channel_index < PULSE_CHANNEL_COUNT ?
           pulse_channels[channel_index].actual_hz : 0U;
}

uint32_t gateway_pulse_output_clock_hz(uint8_t channel_index)
{
    return channel_index < PULSE_CHANNEL_COUNT ?
           pulse_channels[channel_index].clock_hz : 0U;
}

bool gateway_pulse_output_start_servo_test(uint16_t pulse_width_us)
{
    pulse_channel_t *channel = &pulse_channels[0];

    /* Do not restart the counter when the requested width is unchanged. */
    if (channel->running && channel->active_mode == PULSE_MODE_SERVO &&
        channel->servo_pulse_us == pulse_width_us) {
        return true;
    }
    return start_servo(channel, pulse_width_us);
}

void gateway_pulse_output_stop_servo_test(void)
{
    stop_channel(&pulse_channels[0]);
}
