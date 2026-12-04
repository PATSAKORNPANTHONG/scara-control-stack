#ifndef PAYLOAD_CNN_LSTM_H
#define PAYLOAD_CNN_LSTM_H

#include <stddef.h>

#define PAYLOAD_CNN_LSTM_SAMPLES 55

/* Each call starts a new lift window and returns one estimate in grams. */
int payload_cnn_lstm_compute(const float *current_a, float *mass_g);

#endif
