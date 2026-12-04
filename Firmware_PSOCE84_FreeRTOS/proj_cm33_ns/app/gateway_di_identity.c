#include "gateway_di_identity.h"

#if !defined(GATEWAY_MG90S_TEST) && \
    !defined(GATEWAY_RS485_ECHO_TEST) && \
    !defined(GATEWAY_MKS_SERIAL_INJECT_TEST) && \
    !defined(GATEWAY_PULSE1_2HZ_TEST) && \
    !defined(GATEWAY_SG90_CONTINUOUS_TEST) && \
    !defined(GATEWAY_SG90_SERIAL_TEST)
#include "cy_crypto_core_hw.h"
#include "cy_crypto_core_trng.h"

#if defined(CY_IP_MXCRYPTO) && (CPUSS_CRYPTO_TR == 1) && \
    defined(CY_CRYPTO_CFG_TRNG_C) && !CY_CRYPTO_V1 && \
    defined(CY_CRYPTO_CFG_HW_V2_ENABLE)
#define GATEWAY_DI_IDENTITY_TRNG_AVAILABLE (1)
#endif
#endif

#define GATEWAY_DI_IDENTITY_POLL_BUDGET (2000000UL)

static gateway_di_identity_t boot_identity;

#if defined(GATEWAY_DI_IDENTITY_TRNG_AVAILABLE)
static bool poll_budget_take(uint32_t *budget)
{
    if (*budget == 0U) return false;
    --(*budget);
    return true;
}

/* Cy_Crypto_Core_Enable() also clears VU registers using unbounded FIFO waits.
 * The TRNG needs only these V2 power and control writes. */
static bool crypto_enable_for_trng(CRYPTO_Type *base)
{
    REG_CRYPTO_CTL(base) &= ~(_VAL2FLD(CRYPTO_V2_CTL_ENABLED, 1U) |
                              _VAL2FLD(CRYPTO_V2_CTL_ECC_EN, 1U));
    REG_CRYPTO_INSTR_FF_CTL(base) =
        (uint32_t)(_VAL2FLD(CRYPTO_V2_INSTR_FF_CTL_BLOCK, 1U) |
                   _VAL2FLD(CRYPTO_V2_INSTR_FF_CTL_CLEAR, 0U) |
                   _VAL2FLD(CRYPTO_V2_INSTR_FF_CTL_EVENT_LEVEL, 1U));
    REG_CRYPTO_CTL(base) |= _VAL2FLD(CRYPTO_V2_CTL_ENABLED, 1U);
    REG_CRYPTO_RAM_PWR_CTL(base) =
        _VAL2FLD(CRYPTO_V2_RAM_PWR_CTL_PWR_MODE, 3U);

    return Cy_Crypto_Core_IsEnabled(base) &&
           (_FLD2VAL(CRYPTO_V2_RAM_PWR_CTL_PWR_MODE,
                     REG_CRYPTO_RAM_PWR_CTL(base)) == 3U);
}

static bool wait_for_trng_ready(CRYPTO_Type *base, uint32_t *budget)
{
    while (poll_budget_take(budget)) {
        if (!Cy_Crypto_Core_IsEnabled(base)) return false;
        if (Cy_Crypto_Core_Trng_MonGetHealthStatus(base) != 0U) return false;
        if (Cy_Crypto_Core_Trng_IsReady(base)) return true;
    }

    return false;
}

static bool wait_for_trng_initialized(CRYPTO_Type *base, uint32_t *budget)
{
    while (poll_budget_take(budget)) {
        if (!Cy_Crypto_Core_IsEnabled(base)) return false;
        if (Cy_Crypto_Core_Trng_MonGetHealthStatus(base) != 0U) return false;
        if (Cy_Crypto_Core_Trng_IsInitialized(base)) return true;
    }

    return false;
}

static bool trng_read_healthy_word(CRYPTO_Type *base, uint32_t *budget,
                                  uint32_t *word)
{
    if (!wait_for_trng_ready(base, budget) ||
        (Cy_Crypto_Core_Trng_MonGetHealthStatus(base) != 0U)) {
        return false;
    }

    Cy_Crypto_Core_ClearInterrupt(base, CRYPTO_INTR_TR_DATA_AVAILABLE_Msk);
    REG_CRYPTO_TR_CTL2(base) = 32U;
    REG_CRYPTO_TR_CMD(base) = 1U;

    while (poll_budget_take(budget)) {
        const uint8_t health = Cy_Crypto_Core_Trng_MonGetHealthStatus(base);
        if (health != 0U) return false;

        if (Cy_Crypto_Core_Trng_IsRandomComplete(base)) {
            if ((Cy_Crypto_Core_GetInterruptStatus(base) &
                 CRYPTO_INTR_TR_DATA_AVAILABLE_Msk) == 0U) {
                return false;
            }

            *word = Cy_Crypto_Core_Trng_GetData(base);
            Cy_Crypto_Core_ClearInterrupt(base, CRYPTO_INTR_TR_DATA_AVAILABLE_Msk);
            return Cy_Crypto_Core_Trng_MonGetHealthStatus(base) == 0U;
        }
    }

    return false;
}

static bool configure_trng(CRYPTO_Type *base,
                           cy_stc_crypto_trng_config_t *config)
{
    const uint32_t monitor_mask =
        CRYPTO_TR_MON_CMD_START_AP_Msk | CRYPTO_TR_MON_CMD_START_RC_Msk;
    const uint32_t stop_mask =
        CRYPTO_TR_CTL0_STOP_ON_AP_DETECT_Msk |
        CRYPTO_TR_CTL0_STOP_ON_RC_DETECT_Msk;

    config->stopOnAPDetect = 1U;
    config->stopOnRCDetect = 1U;
    Cy_Crypto_Core_Trng_Init(base, config);
    Cy_Crypto_Core_Trng_MonEnableApTest(base);
    Cy_Crypto_Core_Trng_MonEnableRcTest(base);

    return Cy_Crypto_Core_Trng_AnyRoEnabled(base) &&
           (Cy_Crypto_Core_Trng_GetGaroPoly(base) == config->garo31Poly) &&
           (Cy_Crypto_Core_Trng_GetFiroPoly(base) == config->firo31Poly) &&
           ((REG_CRYPTO_TR_CTL0(base) & stop_mask) == stop_mask) &&
           ((REG_CRYPTO_TR_MON_CMD(base) & monitor_mask) == monitor_mask) &&
           (Cy_Crypto_Core_Trng_MonGetRcCC8(base) == config->monCutoffCount8) &&
           (Cy_Crypto_Core_Trng_MonGetApCC16(base) == config->monCutoffCount16) &&
           (Cy_Crypto_Core_Trng_MonGetApWinSize(base) == config->monWindowSize) &&
           (Cy_Crypto_Core_Trng_MonGetHealthStatus(base) == 0U);
}

static bool generate_boot_nonce(uint64_t *nonce)
{
    CRYPTO_Type *const base = (CRYPTO_Type *)CRYPTO;
    cy_stc_crypto_trng_config_t config = cy_trngDefaultConfig;
    uint32_t budget = GATEWAY_DI_IDENTITY_POLL_BUDGET;
    uint32_t high_word;
    uint32_t low_word;
    bool configured = false;
    bool generated = false;

    if (!crypto_enable_for_trng(base)) return false;

    configured = true;
    if (!configure_trng(base, &config) ||
        !wait_for_trng_initialized(base, &budget) ||
        !trng_read_healthy_word(base, &budget, &high_word) ||
        !trng_read_healthy_word(base, &budget, &low_word)) {
        goto cleanup;
    }

    const uint64_t candidate = ((uint64_t)high_word << 32U) |
                               (uint64_t)low_word;
    if (candidate == 0U) goto cleanup;

    *nonce = candidate;
    generated = true;

cleanup:
    if (configured) REG_CRYPTO_TR_CTL1(base) = 0U;
    return generated;
}
#endif

void gateway_di_identity_init(void)
{
    boot_identity.nonce = 0U;
    boot_identity.valid = false;

#if defined(GATEWAY_DI_IDENTITY_TRNG_AVAILABLE)
    uint64_t nonce;
    if (generate_boot_nonce(&nonce)) {
        boot_identity.nonce = nonce;
        boot_identity.valid = true;
    }
#endif
}

gateway_di_identity_t gateway_di_identity_get(void)
{
    return boot_identity;
}
