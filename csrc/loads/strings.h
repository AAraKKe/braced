/* braced loads: string scanning and str construction. */
#ifndef BRACED_STRINGS_H
#define BRACED_STRINGS_H

#include "reader.h"

/* New str from n bytes of UTF-8 (validated strictly here). On invalid input returns
 * NULL with c->err = BR_E_UTF8. `at` is only used to report the position. */
PyObject *br_str_from_utf8(br_ctx *c, const uint8_t *s, size_t n, const uint8_t *at);

/* Finish a string that starts at `s` (just after the opening quote) whose bytes
 * [s, q) are known to be plain ASCII. Sets c->p after the closing quote. If
 * raw_len is non-NULL it receives the length of the body when the body had no
 * escapes (so it equals the input bytes), else -1. */
PyObject *br_string_slow(br_ctx *c, const uint8_t *s, const uint8_t *q, Py_ssize_t *raw_len);

/* dst[0..n) = src[0..n), n <= 16, touching nothing outside either range. */
BR_INLINE void br_copy16(uint8_t *dst, const uint8_t *src, size_t n)
{
    if (n >= 8) {
        uint64_t a, b;
        memcpy(&a, src, 8);
        memcpy(&b, src + n - 8, 8);
        memcpy(dst, &a, 8);
        memcpy(dst + n - 8, &b, 8);
    }
    else if (n >= 4) {
        uint32_t a, b;
        memcpy(&a, src, 4);
        memcpy(&b, src + n - 4, 4);
        memcpy(dst, &a, 4);
        memcpy(dst + n - 4, &b, 4);
    }
    else if (n != 0) {
        dst[0] = src[0];
        dst[n >> 1] = src[n >> 1];
        dst[n - 1] = src[n - 1];
    }
}

/* New ASCII str of n >= 1 bytes known to be ASCII. */
BR_INLINE PyObject *br_str_ascii(const uint8_t *s, size_t n)
{
    PyObject *u = PyUnicode_New((Py_ssize_t)n, 127);
    if (BR_LIKELY(u != NULL)) {
        uint8_t *d = (uint8_t *)PyUnicode_1BYTE_DATA(u);
        if (n <= 16) {
            br_copy16(d, s, n);
        }
        else {
            memcpy(d, s, n);
        }
    }
    return u;
}

#if BR_NEON
/* 4 bits per input byte, set where the byte ends a plain ASCII run: '"', '\\',
 * control characters and (as negative signed bytes) anything non-ASCII. */
BR_INLINE uint64_t br_special_mask(uint8x16_t v)
{
    uint8x16_t m = vcltq_s8(vreinterpretq_s8_u8(v), vdupq_n_s8(0x20));
    m = vorrq_u8(m, vceqq_u8(v, vdupq_n_u8('"')));
    m = vorrq_u8(m, vceqq_u8(v, vdupq_n_u8('\\')));
    return vget_lane_u64(vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(m), 4)), 0);
}
#endif

BR_INLINE int br_is_special(uint8_t b)
{
    return b < 0x20 || b >= 0x80 || b == '"' || b == '\\';
}

/* Length of the plain ASCII run at s, looking at no more than 16 bytes (16 = all). */
BR_INLINE unsigned br_plain16(const uint8_t *s)
{
#if BR_NEON
    uint64_t m = br_special_mask(vld1q_u8(s));
    return m == 0 ? 16 : (unsigned)(__builtin_ctzll(m) >> 2);
#else
    unsigned i = 0;
    while (i < 16 && !br_is_special(s[i])) {
        i++;
    }
    return i;
#endif
}

/* First special byte at or after s, or lim. */
BR_INLINE const uint8_t *br_skip_plain(const uint8_t *s, const uint8_t *lim)
{
#if BR_NEON
    while (BR_LIKELY(lim - s >= 16)) {
        uint64_t m = br_special_mask(vld1q_u8(s));
        if (m != 0) {
            return s + (__builtin_ctzll(m) >> 2);
        }
        s += 16;
    }
#endif
    while (s < lim && !br_is_special(*s)) {
        s++;
    }
    return s;
}

#endif
