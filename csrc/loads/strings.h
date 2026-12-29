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

/* The characters of a str that PyUnicode_New(n, 127) has just made. Such a str is ASCII, and its characters follow the
 * structure. PyUnicode_1BYTE_DATA has the same offset, but loads the state of the str to choose it: that load has to
 * wait, because the state was written a moment ago in smaller parts. */
BR_INLINE uint8_t *br_new_ascii_data(PyObject *u)
{
#if PY_VERSION_HEX < 0x03100000
    uint8_t *const d = (uint8_t *)((PyASCIIObject *)u + 1);
    BR_CHECK(d == PyUnicode_1BYTE_DATA(u));
    return d;
#else
    return PyUnicode_1BYTE_DATA(u);
#endif
}

/* New ASCII str of n >= 1 bytes known to be ASCII. */
BR_INLINE PyObject *br_str_ascii(const uint8_t *s, size_t n)
{
    PyObject *u = PyUnicode_New((Py_ssize_t)n, 127);
    if (BR_LIKELY(u != NULL)) {
        uint8_t *d = br_new_ascii_data(u);
        if (n <= 16) {
            br_copy16(d, s, n);
        }
        else {
            memcpy(d, s, n);
        }
    }
    return u;
}

#if BR_SIMD
/* Set where the byte ends a plain ASCII run: '"', '\\', control characters and anything
 * non-ASCII. */
BR_INLINE br_v16 br_special(br_v16 v)
{
    return br_vor(br_vcontrol_or_high(v), br_vor(br_veq(v, '"'), br_veq(v, '\\')));
}

BR_INLINE br_mask br_special_mask(br_v16 v)
{
    return br_vmask(br_special(v));
}
#endif

BR_INLINE int br_is_special(uint8_t b)
{
    return b < 0x20 || b >= 0x80 || b == '"' || b == '\\';
}

/* Length of the plain ASCII run at s, looking at no more than 16 bytes (16 = all). */
BR_INLINE unsigned br_plain16(const uint8_t *s)
{
#if BR_SIMD
    br_mask m = br_special_mask(br_vload(s));
    return m == 0 ? 16 : br_vfirst(m);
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
#if BR_SIMD
    while (BR_LIKELY(lim - s >= 16)) {
        br_mask m = br_special_mask(br_vload(s));
        if (m != 0) {
            return s + br_vfirst(m);
        }
        s += 16;
    }
#endif
    while (s < lim && !br_is_special(*s)) {
        s++;
    }
    return s;
}

/* The same for a run that may be long. On EPYC 9V45 the speed of the loop above depends on where it is in the code of
 * the parser: padding in front of it, without any other change, made strings of 1200 bytes take a third longer. So on
 * x86 there is no loop in the parser: the first 64 bytes are looked at one step after the other, and a function of
 * its own does the rest, and everything near the end of the input. */
#if BR_SSE
const uint8_t *br_skip_plain_long(const uint8_t *s, const uint8_t *lim);
BR_INLINE const uint8_t *br_skip_run(const uint8_t *s, const uint8_t *lim)
{
    if (BR_LIKELY(lim - s >= 64)) {
        br_mask m;
        if ((m = br_special_mask(br_vload(s))) != 0) {
            return s + br_vfirst(m);
        }
        if ((m = br_special_mask(br_vload(s + 16))) != 0) {
            return s + 16 + br_vfirst(m);
        }
        if ((m = br_special_mask(br_vload(s + 32))) != 0) {
            return s + 32 + br_vfirst(m);
        }
        if ((m = br_special_mask(br_vload(s + 48))) != 0) {
            return s + 48 + br_vfirst(m);
        }
        s += 64;
    }
    return br_skip_plain_long(s, lim);
}
#else
#define br_skip_run br_skip_plain
#endif

#endif
