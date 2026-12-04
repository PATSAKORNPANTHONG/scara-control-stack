/* Gateway-owned Modbus register/coil map for local I/O and health status. */
#ifndef GATEWAY_IO_MAP_H
#define GATEWAY_IO_MAP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define GATEWAY_IO_UNIT_ID (100U)
#define GATEWAY_IO_MAP_VERSION (8U)
#define GATEWAY_STATUS_VALID (1U)
#define GATEWAY_STATUS_OVERRANGE (2U)
#define GATEWAY_STATUS_CALIBRATED (4U)
#define GATEWAY_STATUS_STALE (8U)
/* IR81 bit 5 advertises the socket-bound FC04 keepalive extension. */
#define GATEWAY_STATUS_FC04_SESSION_KEEPALIVE (1U << 5U)
/* IR81 bit 6 advertises atomic masked writes across DO1..DO4. */
#define GATEWAY_STATUS_MASKED_DO (1U << 6U)
/* IR81 bit 7 means the LAN relay transport is connected and OFF4 initialized.
 * It is readiness only; it does not report physical relay feedback. */
#define GATEWAY_STATUS_LAN_RELAY_READY (1U << 7U)
/* IR81 bit 8 advertises the separately read payload-inference result block. */
#define GATEWAY_STATUS_PAYLOAD_INFERENCE (1U << 8U)
/* IR81 bit 9 reports the latched NC emergency-stop input; bit 10 advertises
 * this status indication. Neither bit changes input-map length or version. */
#define GATEWAY_STATUS_EMERGENCY_LATCHED (1U << 9U)
#define GATEWAY_STATUS_EMERGENCY_STATUS_SUPPORTED (1U << 10U)
/* IR120 appends the worst J1..J3 encoder-position age; IR0..IR119 do not move.
 * It extends the optional telemetry frame to 510 bytes, within the 512-byte
 * W5500 transfer buffer. */
/* Optional self-versioned Studio payload-tag mailbox. Send exactly one FC16
 * write of HR128..HR139 (Unit 100); FC06 and partial/overlapping FC16 writes
 * are rejected. Multiword values are high-word first. HR128 is schema 1,
 * HR129 is a nonzero 16-bit revision, HR130..131 session ID, HR132..133 trial
 * ID, HR134 phase (0 clear, 1 picking, 2 lifting, 3 finished, 4 aborted),
 * HR135 flags (bit0 mass known; bit1 capture next accepted J3-only MoveJ;
 * bit2 request inference, which requires bit1),
 * HR136..137 mass in mg (max 1,000,000,000),
 * and HR138..139 reserved zero. A clear keeps schema/revision and zeros every
 * other word. With bit1 set, HR128..139 remains the immutable request image;
 * the coherent datalog snapshot reports the CM33-correlated automatic phase.
 * This is operator/program metadata, never motion feedback or command ACK. */
#define GATEWAY_TAG_BASE_HR              (128U)
#define GATEWAY_TAG_SCHEMA_HR            (128U)
#define GATEWAY_TAG_REVISION_HR          (129U)
#define GATEWAY_TAG_SESSION_HR           (130U)
#define GATEWAY_TAG_TRIAL_HR             (132U)
#define GATEWAY_TAG_PHASE_HR             (134U)
#define GATEWAY_TAG_FLAGS_HR             (135U)
#define GATEWAY_TAG_MASS_MG_HR           (136U)
#define GATEWAY_TAG_RESERVED0_HR         (138U)
#define GATEWAY_TAG_RESERVED1_HR         (139U)
#define GATEWAY_TAG_LAST_HR              (GATEWAY_TAG_RESERVED1_HR)
#define GATEWAY_TAG_WORDS                (12U)
#define GATEWAY_TAG_SCHEMA_VERSION       (1U)
#define GATEWAY_TAG_PHASE_CLEAR          (0U)
#define GATEWAY_TAG_PHASE_PICKING        (1U)
#define GATEWAY_TAG_PHASE_LIFTING        (2U)
#define GATEWAY_TAG_PHASE_FINISHED       (3U)
#define GATEWAY_TAG_PHASE_ABORTED        (4U)
#define GATEWAY_TAG_FLAG_MASS_KNOWN      (1U << 0U)
#define GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z  (1U << 1U)
#define GATEWAY_TAG_FLAG_INFERENCE       (1U << 2U)
#define GATEWAY_TAG_ALLOWED_FLAGS        \
    (GATEWAY_TAG_FLAG_MASS_KNOWN | GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z | \
     GATEWAY_TAG_FLAG_INFERENCE)
#define GATEWAY_TAG_MAX_MASS_MG          (1000000000UL)
#define GATEWAY_IO_HOLDING_COUNT (140U)
#if (GATEWAY_TAG_LAST_HR - GATEWAY_TAG_BASE_HR + 1U) != GATEWAY_TAG_WORDS
#error "Payload-tag mailbox offsets and word count disagree"
#endif
#define GATEWAY_IO_INPUT_COUNT   (125U)
/* TLM1 schema 2 carries map v8 while retaining the schema-1 frame width:
 * 120 Holding and 121 Input words through IR120 (510 bytes). */
#define GATEWAY_IO_TELEMETRY_INPUT_COUNT (121U)
#define GATEWAY_IO_DO_COUNT (4U)
#define GATEWAY_DI_MIRROR_IR     (4U)
#define GATEWAY_DO_MIRROR_IR     (5U)
/* Exact FC16 extension for atomic DO updates. HR120 is the write mask, HR121
 * is the requested value. Only DO1..DO4 may be selected; unselected bits
 * remain unchanged. The coil image is the requested state, not relay readback. */
#define GATEWAY_MASKED_DO_MASK_HR         (120U)
#define GATEWAY_MASKED_DO_VALUE_HR        (121U)
#define GATEWAY_MASKED_DO_ALLOWED_MASK    ((1U << GATEWAY_IO_DO_COUNT) - 1U)
/* DI quality/age share the existing source-7 telemetry slots. */
#define GATEWAY_DI_STATUS_IR     (71U)
#define GATEWAY_DI_SAMPLE_AGE_IR (90U)
/* Map v8 DI acquisition identity, high WORD first for multiregister values. */
#define GATEWAY_DI_BOOT_NONCE_IR        (6U)
#define GATEWAY_DI_SAMPLE_SEQUENCE_IR   (10U)
#define GATEWAY_DI_ACQUISITION_TIME_IR  (12U)
#define GATEWAY_DI_SOURCE_FLAGS_IR      (14U)
#define GATEWAY_DI_SOURCE_SCHEMA_IR     (15U)
#define GATEWAY_DI_SOURCE_SCHEMA_VERSION (1U)
#define GATEWAY_DI_SOURCE_IDENTITY_VALID (1U << 0U)
#define GATEWAY_DI_SOURCE_SAMPLE_VALID   (1U << 1U)

/* Generic PWM command map (zero-based Holding Register offsets).  Each
 * channel occupies Frequency high/low WORDs followed by Duty in 0.01 %. */
#define GATEWAY_PWM_BASE_HR      (52U)
#define GATEWAY_PWM_COMMIT_HR    (61U)

/* SCARA/MKS motion mailbox.  These offsets intentionally begin after the
 * legacy Unit-100 image, so existing CODESYS projects retain their exact
 * AO/DO/pulse mapping.  All 32-bit values are Modbus high-word first. */
#define GATEWAY_MOTION_COMMAND_BASE_HR       (96U)
#define GATEWAY_MOTION_COMMAND_SEQUENCE_HR   (96U)
#define GATEWAY_MOTION_COMMAND_CODE_HR       (97U)
#define GATEWAY_MOTION_ACCELERATION_HR       (98U)
#define GATEWAY_MOTION_SPEED_RPM_HR          (99U)
#define GATEWAY_MOTION_J1_TARGET_HR          (100U)
#define GATEWAY_MOTION_J2_TARGET_HR          (102U)
#define GATEWAY_MOTION_J3_TARGET_HR          (104U)
#define GATEWAY_MOTION_TIMEOUT_HR            (106U)
#define GATEWAY_MOTION_AXIS_MASK_HR          (108U)
/* Optional coordinated MoveJ speeds. A zero value falls back to the legacy
 * common speed at HR99, so older 13-word clients remain compatible. */
#define GATEWAY_MOTION_SPEED_AXIS1_HR        (109U)
#define GATEWAY_MOTION_SPEED_AXIS2_HR        (110U)
#define GATEWAY_MOTION_SPEED_AXIS3_HR        (111U)
#define GATEWAY_MOTION_COMMAND_WORDS         (16U)

#define GATEWAY_MOTION_STATUS_BASE_IR        (96U)
#define GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR  (96U)
#define GATEWAY_MOTION_STATE_IR              (97U)
#define GATEWAY_MOTION_FAULT_IR              (98U)
#define GATEWAY_MOTION_ONLINE_MASK_IR        (99U)
#define GATEWAY_MOTION_J1_ACTUAL_IR          (100U)
#define GATEWAY_MOTION_J2_ACTUAL_IR          (102U)
#define GATEWAY_MOTION_J3_ACTUAL_IR          (104U)
#define GATEWAY_MOTION_STATUS_AXIS1_IR       (106U)
#define GATEWAY_MOTION_STATUS_AXIS2_IR       (107U)
#define GATEWAY_MOTION_STATUS_AXIS3_IR       (108U)
#define GATEWAY_MOTION_SPEED_AXIS1_IR        (109U)
#define GATEWAY_MOTION_SPEED_AXIS2_IR        (110U)
#define GATEWAY_MOTION_SPEED_AXIS3_IR        (111U)
#define GATEWAY_MOTION_COMMAND_AGE_IR        (112U)
#define GATEWAY_MOTION_ACTIVE_COMMAND_IR     (113U)
/* Additional motion safety telemetry occupies previously unused IR91..95. */
#define GATEWAY_MOTION_STATUS_AGE_AXIS1_IR   (91U)
#define GATEWAY_MOTION_STATUS_AGE_AXIS2_IR   (92U)
#define GATEWAY_MOTION_STATUS_AGE_AXIS3_IR   (93U)
#define GATEWAY_MOTION_STOP_SUCCESS_MASK_IR  (94U)
#define GATEWAY_MOTION_STOP_FAILURE_MASK_IR  (95U)
/* Worst age across the three encoder-position samples; 0xFFFF if any axis is
 * unavailable/stale. Ages are fresh only while strictly below 700 ms. The
 * elapsed-time hook ages the published words even if the MKS publisher stalls.
 * Appended so all existing Unit-100 addresses stay fixed. */
#define GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR (120U)
/* Shared strict status/position/speed freshness bound. */
#define GATEWAY_MOTION_FEEDBACK_MAX_AGE_MS       (700U)
/* Map v7 appends the latest verified MKS home-config masks to the full-map
 * FC04 snapshot, avoiding a separate FC03 transaction while controls are
 * enabled. The fields are coherent with the correlated CMD8 DONE snapshot. */
#define GATEWAY_MOTION_HOME_DIRECTION_IR       (121U)
#define GATEWAY_MOTION_HOME_CONFIG_VALID_IR    (122U)
#define GATEWAY_MOTION_HOME_ENDLIMIT_IR        (123U)
#define GATEWAY_MOTION_HOME_NOLIMIT_IR         (124U)
/* On-demand MKS homing configuration readback. These holding offsets are
 * read-only to Modbus clients; bit0..2 map to Units 1..3. */
#define GATEWAY_MOTION_HOME_DIRECTION_HR     (112U)
#define GATEWAY_MOTION_HOME_CONFIG_VALID_HR  (113U)
#define GATEWAY_MOTION_HOME_ENDLIMIT_HR      (114U)
#define GATEWAY_MOTION_HOME_NOLIMIT_HR       (115U)

/* Baud scan results, read-only to Modbus clients (holding 116..119).
 * HR118..119 pack 8 per-baud 3-bit masks: bit0/1/2 mean Units 1/2/3 replied. */
#define GATEWAY_BAUD_SCAN_STATE_HR           (116U)
#define GATEWAY_BAUD_SCAN_INDEX_HR           (117U)
#define GATEWAY_BAUD_SCAN_RESULT_HI_HR       (118U)
#define GATEWAY_BAUD_SCAN_RESULT_LO_HR       (119U)

/* RS-485 commissioning diagnostics. Counters wrap at 16 bits. */
#define GATEWAY_RTU_REQUEST_COUNT_IR          (114U)
#define GATEWAY_RTU_SUCCESS_COUNT_IR          (115U)
#define GATEWAY_RTU_EMPTY_TIMEOUT_COUNT_IR    (116U)
#define GATEWAY_RTU_INVALID_FRAME_COUNT_IR    (117U)
#define GATEWAY_RTU_LAST_RX_LENGTH_IR         (118U)
#define GATEWAY_RTU_LAST_RESULT_IR            (119U)

typedef enum {
    GATEWAY_DI_SAMPLE_UNAVAILABLE = 0,
    GATEWAY_DI_SAMPLE_AVAILABLE,
    GATEWAY_DI_SAMPLE_BUSY
} gateway_di_sample_result_t;

typedef struct {
    uint16_t sequence;
    uint16_t command;
    uint16_t acceleration;
    uint16_t speed_rpm;
    uint16_t axis_speed_rpm[3];
    int32_t target_counts[3];
    uint32_t timeout_ms;
    uint16_t axis_mask;
} gateway_motion_command_t;

/* A coherent tag snapshot paired with the datalog register image. */
typedef struct {
    uint16_t schema_version;
    uint16_t revision;
    uint32_t session_id;
    uint32_t trial_id;
    uint16_t phase;
    uint16_t flags;
    uint32_t mass_mg;
    uint32_t timestamp_ms;
} gateway_io_map_tag_snapshot_t;

/* Minimal PSoC/W5500/CODESYS bring-up map (zero-based Modbus offsets). */
#define GATEWAY_BRINGUP_COMMAND_HR (60U)
#define GATEWAY_BRINGUP_ECHO_IR (56U)
#define GATEWAY_BRINGUP_RESPONSE_IR (57U)
#define GATEWAY_BRINGUP_COUNTER_IR (58U)
#define GATEWAY_BRINGUP_SIGNATURE_IR (59U)
#define GATEWAY_BRINGUP_VERSION_IR (60U)
#define GATEWAY_BRINGUP_STATUS_IR (61U)
#define GATEWAY_BRINGUP_SIGNATURE (0x5500U)
#define GATEWAY_BRINGUP_RESPONSE_XOR (0xA5A5U)
#define GATEWAY_BRINGUP_STATUS_VERSION_OK (1U)
#define GATEWAY_BRINGUP_STATUS_LISTENING (2U)
#define GATEWAY_BRINGUP_STATUS_CLIENT_CONNECTED (4U)

void gateway_io_map_init(void);
typedef bool (*gateway_io_map_write_admission_fn)(void);
bool gateway_io_map_process(const uint8_t *pdu, size_t pdu_length,
                            uint8_t *response, size_t response_capacity,
                            size_t *response_length);
/* TCP path variant: calls admission only after a write is fully validated and
 * immediately before the map/mailbox is mutated. A rejected admission returns
 * a Modbus server-device-busy exception without changing state. */
bool gateway_io_map_process_with_admission(
    const uint8_t *pdu, size_t pdu_length,
    uint8_t *response, size_t response_capacity, size_t *response_length,
    gateway_io_map_write_admission_fn admission);

/* Acquisition/output integration hooks. Values are engineering units. */
/* Legacy DI update retains valid/age display behavior, but clears SFC sample
 * validity because the call has no acquisition timestamp/identity. */
void gateway_io_map_set_di(uint16_t value);
void gateway_io_map_set_di_boot_identity(uint64_t epoch, bool valid);
void gateway_io_map_publish_di(uint16_t value, uint32_t now_ms);
void gateway_io_map_mark_di_unavailable(void);
/* Non-blocking safety-consumer snapshot. Distinguishes contention from an
 * explicitly unavailable source so callers may use their last coherent sample
 * only while its acquisition stays fresh. */
gateway_di_sample_result_t gateway_io_map_try_get_di_sample(
    uint16_t *logical_inputs, uint16_t *status,
    uint32_t *acquisition_time_ms);
/* Does not lock. The caller must hold the map mutex, as a local
 * write-admission callback or the normal snapshot wrapper already does. */
gateway_di_sample_result_t gateway_io_map_get_di_sample_during_admission(
    uint16_t *logical_inputs, uint16_t *status,
    uint32_t *acquisition_time_ms);
void gateway_io_map_set_ai_raw(uint8_t channel, uint16_t value);
void gateway_io_map_set_ai_engineering(uint8_t channel, uint32_t value);
void gateway_io_map_publish_ai(uint8_t channel, uint16_t raw,
                               uint32_t engineering, uint16_t status);
void gateway_io_map_set_current(uint8_t channel, int32_t ma_x1000);
void gateway_io_map_publish_ina_current(uint8_t channel, int32_t ma_x1000,
                                        uint16_t status);
void gateway_io_map_publish_ina_aux(uint8_t channel, uint16_t bus_mv,
                                    uint32_t power_mw_x1000, uint16_t mask);
void gateway_io_map_set_ina_bus_voltage(uint8_t channel, uint16_t mv);
void gateway_io_map_set_ina_power(uint8_t channel, uint32_t mw_x1000);
void gateway_io_map_set_ina_mask(uint8_t channel, uint16_t mask);
/* This is the calibrated command accepted by the DAC, not a physical
 * measurement from the 0-10 V / 4-20 mA output terminal. */
void gateway_io_map_set_ao_applied(uint8_t channel, uint32_t value);
void gateway_io_map_set_ao_status(uint8_t channel, uint16_t value);
void gateway_io_map_publish_ao(uint8_t channel, uint32_t applied,
                               uint16_t status);
void gateway_io_map_set_plc_age(uint16_t age_ms);
void gateway_io_map_set_source_age(uint8_t index, uint16_t age_ms);
void gateway_io_map_tick_ages(void);
void gateway_io_map_tick_1ms(uint16_t plc_age_ms);
/* Advance once by elapsed kernel time; no replay loop after a delayed task. */
void gateway_io_map_advance_time(uint32_t elapsed_ms, uint16_t plc_age_ms);
void gateway_io_map_set_status(uint8_t index, uint16_t value);
void gateway_io_map_set_calibration(uint8_t channel, int32_t gain_ppm, int32_t offset);
uint32_t gateway_io_map_apply_calibration(uint8_t channel, uint32_t value);
uint16_t gateway_io_map_get_coils(void);
/* Clear only the requested DO image and its IR5 mirror. */
void gateway_io_map_clear_do(void);
/* Clears tag values while retaining the self-version and last revision. */
void gateway_io_map_clear_tag_metadata(void);
bool gateway_io_map_get_ao_command(uint8_t channel, uint16_t *value);
void gateway_io_map_apply_safe(void);
bool gateway_io_map_take_heartbeat_event(void);
void gateway_io_map_set_gateway_status(uint16_t status);
/* Set transport/OFF4 initialization readiness only; this is not relay feedback. */
void gateway_io_map_set_lan_relay_ready(bool ready);
void gateway_io_map_set_mks_stop_status(uint8_t success_mask, uint8_t failure_mask);
void gateway_io_map_set_i2c_ready_mask(uint8_t ready_mask);
void gateway_io_map_set_boot_diagnostics(uint32_t reset_reason, uint16_t watchdog_timeout_ms);
void gateway_io_map_set_bringup(uint32_t uptime_ms, uint8_t w5500_version,
                                bool listening, bool client_connected);
bool gateway_io_map_get_pulse(uint8_t channel, uint16_t *enable, uint32_t *frequency_hz, uint32_t *pulse_count);
bool gateway_io_map_get_pulse_image(uint16_t enable[3],
                                    uint32_t frequency_hz[3],
                                    uint32_t pulse_count[3]);
/* Pulse 1 can be switched from the normal step-pulse mode to RC-servo mode.
 * In servo mode the field-side pulse is active high despite the inverting
 * TPL7407 sink. */
bool gateway_io_map_get_pulse1_servo(uint16_t *mode,
                                     uint16_t *pulse_width_us);
bool gateway_io_map_get_pwm_image(uint32_t frequency_hz[3],
                                  uint16_t duty_x100[3]);
bool gateway_io_map_get_motion_command(gateway_motion_command_t *command);
/* now_ms uses the same wraparound uptime epoch whose deltas feed
 * advance_time(); clock divergence beyond one scheduler tick fails ages closed. */
void gateway_io_map_publish_motion(uint16_t accepted_sequence,
                                   uint32_t now_ms,
                                   uint16_t state, uint16_t fault,
                                   uint16_t online_mask,
                                   const int32_t target_counts[3],
                                   const uint16_t axis_status[3],
                                   const int16_t axis_speed_rpm[3],
                                   const uint16_t position_age_ms[3],
                                   const uint16_t speed_age_ms[3],
                                   const uint16_t status_age_ms[3],
                                   uint16_t speed_valid_mask,
                                   uint16_t stop_success_mask,
                                   uint16_t stop_failure_mask,
                                   uint16_t command_age_ms,
                                   uint16_t active_command);
void gateway_io_map_publish_home_config(uint16_t direction_mask,
                                        uint16_t valid_mask,
                                        uint16_t end_limit_mask,
                                        uint16_t no_limit_mask);
void gateway_io_map_publish_rtu_diagnostics(uint16_t request_count,
                                            uint16_t success_count,
                                            uint16_t empty_timeout_count,
                                            uint16_t invalid_frame_count,
                                            uint16_t last_rx_length,
                                            uint16_t last_result);
void gateway_io_map_publish_baud_scan(uint16_t state, uint16_t baud_index,
                                      uint32_t result_bits);
#if defined(GATEWAY_IO_MAP_TEST)
/* Inject a stable shared result and current producer boot for host tests. */
void gateway_io_map_test_set_payload_inference_result(
    const void *result, uint32_t producer_boot);
#endif
/* Coherent copy for the low-priority telemetry stream. The mutex is held only
 * for the bounded RAM copy; network transmission happens after it is released. */
bool gateway_io_map_snapshot(uint16_t *holding_destination,
                             size_t holding_capacity,
                             uint16_t *input_destination,
                             size_t input_capacity,
                             uint16_t *coil_bits,
                             uint16_t *discrete_input_bits);
/* Datalog variant takes the gateway image and RTU telemetry in one lock. */
bool gateway_io_map_snapshot_datalog(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask);
/* Datalog snapshot plus the tag's CM33 commit timestamp under the same map
 * lock, so the producer never pairs metadata with a torn register image. */
bool gateway_io_map_snapshot_datalog_with_tags(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask,
    gateway_io_map_tag_snapshot_t *tag_snapshot);

#if defined(GATEWAY_IO_MAP_TEST)
/* Test-only RTOS clock controls for proving read-time freshness and rollover. */
void gateway_io_map_test_set_kernel_tick(uint32_t now_ms);
void gateway_io_map_test_set_clock(uint32_t now_ms);
#endif

#endif
