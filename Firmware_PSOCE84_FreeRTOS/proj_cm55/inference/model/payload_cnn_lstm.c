#include <math.h>

#include "payload_cnn_lstm.h"
#include "payload_cnn_lstm_weights.inc"

enum {
    CHANNELS = 8,
    HIDDEN = 16,
    KERNEL = 5,
    STEPS = PAYLOAD_CNN_LSTM_SAMPLES / 2,
};

static float dot(const float *weights, const float *values, int count, float sum)
{
    for (int i = 0; i < count; ++i) {
        sum += weights[i] * values[i];
    }
    return sum;
}

static float convolution(const float *normalized, int channel, int position)
{
    float value = conv_0_bias[channel];
    for (int k = 0; k < KERNEL; ++k) {
        const int index = position + k - KERNEL / 2;
        if (index >= 0 && index < PAYLOAD_CNN_LSTM_SAMPLES) {
            value += normalized[index] * conv_0_weight[channel * KERNEL + k];
        }
    }
    return value;
}

static float sigmoid(float value)
{
    return 1.0f / (1.0f + expf(-value));
}

int payload_cnn_lstm_compute(const float *current_a, float *mass_g)
{
    float normalized[PAYLOAD_CNN_LSTM_SAMPLES];
    float hidden[HIDDEN] = {0};
    float cell[HIDDEN] = {0};
    float features[CHANNELS];
    float gates[4 * HIDDEN];
    float dense[CHANNELS];

    if (current_a == NULL || mass_g == NULL) {
        return -1;
    }
    for (int i = 0; i < PAYLOAD_CNN_LSTM_SAMPLES; ++i) {
        if (!isfinite(current_a[i])) {
            return -1;
        }
        normalized[i] = (current_a[i] - mean_current_a) / std_current_a;
    }

    for (int step = 0; step < STEPS; ++step) {
        for (int channel = 0; channel < CHANNELS; ++channel) {
            const float a = convolution(normalized, channel, 2 * step);
            const float b = convolution(normalized, channel, 2 * step + 1);
            features[channel] = fmaxf(0.0f, fmaxf(a, b));
        }
        for (int i = 0; i < 4 * HIDDEN; ++i) {
            gates[i] = dot(&lstm_weight_ih_l0[i * CHANNELS], features,
                           CHANNELS, lstm_bias_ih_l0[i]) +
                       dot(&lstm_weight_hh_l0[i * HIDDEN], hidden,
                           HIDDEN, lstm_bias_hh_l0[i]);
        }
        /* PyTorch LSTM stores input, forget, candidate, and output gates in order. */
        for (int i = 0; i < HIDDEN; ++i) {
            cell[i] = sigmoid(gates[HIDDEN + i]) * cell[i] +
                      sigmoid(gates[i]) * tanhf(gates[2 * HIDDEN + i]);
            hidden[i] = sigmoid(gates[3 * HIDDEN + i]) * tanhf(cell[i]);
        }
    }

    for (int i = 0; i < CHANNELS; ++i) {
        dense[i] = fmaxf(0.0f, dot(&head_0_weight[i * HIDDEN], hidden,
                                   HIDDEN, head_0_bias[i]));
    }
    *mass_g = dot(head_2_weight, dense, CHANNELS, head_2_bias[0]);
    return isfinite(*mass_g) ? 0 : -1;
}
