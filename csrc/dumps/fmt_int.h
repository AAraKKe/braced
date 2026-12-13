/* braced integer formatting.
 *
 * br_fmt_u64(p, v) writes the decimal digits of v at p and returns the new position. It may
 * touch up to BR_MAX_U64 bytes at p regardless of the length produced. */
#ifndef BR_FMT_INT_H
#define BR_FMT_INT_H

#include "writer.h"
#include "fmt_int_table.h"

#define BR_MAX_U64 24 /* 20 digits, rounded up to whole 8-byte stores */
#define BR_MAX_INT (1 + BR_MAX_U64)

#if !defined(BRACED_NO_SIMD) && defined(__BYTE_ORDER__) && \
    __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#define BR_INT_SWAR 1
#endif

#if defined(BR_INT_SWAR)

/* v < 10**8 -> its 8 decimal digits (0..9), most significant digit in the lowest byte.
 * Each step splits every lane into quotient (low half) and remainder (high half). Derived from
 * zmij 1.0.23 (MIT, see THIRD-PARTY-NOTICES.md). */
BR_INLINE uint64_t br_bcd8(uint32_t v)
{
    uint64_t x = v, q;
    q = (x * 109951163) >> 40;                              /* / 10000, exact for x < 10**8 */
    x = q | ((x - q * 10000) << 32);
    q = ((x * 5243) >> 19) & 0x0000007f0000007full;         /* / 100, exact for x < 10**4 */
    x = q | ((x - q * 100) << 16);
    q = ((x * 103) >> 10) & 0x000f000f000f000full;          /* / 10, exact for x < 100 */
    return q | ((x - q * 10) << 8);
}

#define BR_ASCII_ZEROS 0x3030303030303030ull

BR_INLINE uint8_t *br_put8(uint8_t *p, uint32_t v) /* exactly 8 digits */
{
    uint64_t x = br_bcd8(v) + BR_ASCII_ZEROS;
    memcpy(p, &x, 8);
    return p + 8;
}

#else /* portable reference: two digits at a time, no byte-order assumptions */

static const char br_digits2[201] =
    "0001020304050607080910111213141516171819202122232425262728293031323334353637383940414243444546"
    "4748495051525354555657585960616263646566676869707172737475767778798081828384858687888990919293"
    "949596979899";

BR_INLINE uint8_t *br_put8(uint8_t *p, uint32_t v)
{
    for (int i = 6; i >= 0; i -= 2) {
        memcpy(p + i, br_digits2 + 2 * (v % 100), 2);
        v /= 100;
    }
    return p + 8;
}

#endif

/* Exactly 3 digits of v < 1000; writes 4 bytes. */
BR_INLINE uint8_t *br_put3(uint8_t *p, uint32_t v)
{
    memcpy(p, br_digits3 + 4 * v, 4);
    return p + 3;
}

/* 1..3 digits of v < 1000; writes 4 bytes. */
BR_INLINE uint8_t *br_put1_3(uint8_t *p, uint32_t v)
{
    const uint8_t *e = br_digits3 + 4 * v;
    memcpy(p, e + e[3], 4);
    return p + 3 - e[3];
}

/* 1..9 digits of v < 10**9. */
BR_INLINE uint8_t *br_put1_9(uint8_t *p, uint32_t v)
{
    if (v < 1000) {
        return br_put1_3(p, v);
    }
    uint32_t hi = v / 1000;
    if (v < 1000000) {
        p = br_put1_3(p, hi);
    } else {
        p = br_put1_3(p, hi / 1000);
        p = br_put3(p, hi % 1000);
    }
    return br_put3(p, v - hi * 1000);
}

BR_INLINE uint8_t *br_fmt_u64(uint8_t *p, uint64_t v)
{
    if (BR_LIKELY(v < 1000000000)) {
        return br_put1_9(p, (uint32_t)v);
    }
    uint64_t hi = v / 100000000;
    uint32_t lo = (uint32_t)(v - hi * 100000000);
    if (hi >= 1000000000) {
        uint64_t top = hi / 100000000; /* at most 1844 */
        p = br_put1_9(p, (uint32_t)top);
        p = br_put8(p, (uint32_t)(hi - top * 100000000));
    } else {
        p = br_put1_9(p, (uint32_t)hi);
    }
    return br_put8(p, lo);
}

BR_INLINE uint8_t *br_fmt_i64(uint8_t *p, int64_t v)
{
    uint64_t u = (uint64_t)v;
    *p = '-';
    p += v < 0;
    return br_fmt_u64(p, v < 0 ? 0 - u : u);
}

#endif
