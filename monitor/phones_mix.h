// SPDX-License-Identifier: GPL-3.0-only
// Standalone monitor DSP. There is no MP-300 driver binding in this file.
#ifndef AMP2_PHONES_MIX_H
#define AMP2_PHONES_MIX_H
#include <math.h>
#include <stdbool.h>
#include <stddef.h>

typedef struct {
    float left, right;
} Frame;

typedef struct {
    float send_weight;
    float destination;
    float step;
    unsigned remaining;
} PhonesMix;

/* Zero-initialize to get MAIN passthrough. Call on changes from control code.
   The level is relative to MAIN. Crossfade linearly over about 5 ms. */
static inline void phones_set(PhonesMix *s, bool on, float send_db, unsigned sample_rate) {
    const float db = isfinite(send_db) ? fmaxf(-60.0f, fminf(send_db, 0.0f)) : -60.0f;
    const float gain = on ? powf(10.0f, db / 20.0f) : 0.0f;
    s->destination = gain / (1.0f + gain);
    s->remaining = sample_rate / 200u + 1u;
    s->step = (s->destination - s->send_weight) / (float)s->remaining;
}

/* Both source blocks remain read-only. The driver must provide a dedicated,
   non-overlapping PHONES buffer. Mono SEND uses its left channel in both ears. */
static inline void phones_process(PhonesMix *s, const Frame *main_out, const Frame *send,
                                  Frame *phones, size_t count, bool mono_left) {
    for (size_t i = 0; i < count; ++i) {
        if (s->remaining) {
            --s->remaining;
            s->send_weight = s->remaining ? s->send_weight + s->step : s->destination;
        }
        const float w = s->send_weight;
        if (w == 0.0f) {
            phones[i] = main_out[i];
        } else {
            const float r = mono_left ? send[i].left : send[i].right;
            phones[i].left = main_out[i].left * (1.0f - w) + send[i].left * w;
            phones[i].right = main_out[i].right * (1.0f - w) + r * w;
        }
    }
}
#endif
