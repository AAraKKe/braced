/* braced shortest round-trip double formatting.
 *
 * The binary-to-decimal core (br_to_decimal) and the 16-digit NEON conversion
 * (br_digits16_neon) are derived from zmij 1.0.23 by David Tolnay, a port of Victor
 * Zverovich's zmij (MIT, see THIRD-PARTY-NOTICES.md), based on Schubfach (Raffaello Giulietti)
 * with optimizations by Xiang JunBo and Dougall Johnson. The layout step (digits to text) is
 * braced's own.
 *
 * Output format: fixed notation for decimal exponents -5..15 ("0.00001", "100.0"), otherwise
 * "1.5e+16" / "1e-7". At most 24 characters. */
#ifndef BR_FMT_FLOAT_H
#define BR_FMT_FLOAT_H

#include "fmt_int.h"
#include "fmt_float_tables.h"

#if !defined(BRACED_NO_SIMD) && defined(__aarch64__) && defined(__ARM_NEON) && \
    __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#include <arm_neon.h>
#define BR_FLOAT_NEON 1
#endif

/* Sign + (16-byte + 8-byte stores for the digits) + 8-byte exponent store, rounded up. */
#define BR_MAX_FLOAT 32

#if defined(__SIZEOF_INT128__) && !defined(BRACED_NO_INT128)
BR_INLINE uint64_t br_mul64(uint64_t a, uint64_t b, uint64_t *hi)
{
    unsigned __int128 r = (unsigned __int128)a * b;
    *hi = (uint64_t)(r >> 64);
    return (uint64_t)r;
}
#else
BR_INLINE uint64_t br_mul64(uint64_t a, uint64_t b, uint64_t *hi)
{
    uint64_t al = (uint32_t)a, ah = a >> 32, bl = (uint32_t)b, bh = b >> 32;
    uint64_t ll = al * bl, lh = al * bh, hl = ah * bl, hh = ah * bh;
    uint64_t mid = (ll >> 32) + (uint32_t)lh + (uint32_t)hl;
    *hi = hh + (lh >> 32) + (hl >> 32) + (mid >> 32);
    return (mid << 32) | (uint32_t)ll;
}
#endif

/* (x * 10 + c) >> 64 */
BR_INLINE uint32_t br_mul10_hi(uint64_t x, uint64_t c)
{
    uint64_t hi, lo = br_mul64(x, 10, &hi);
    return (uint32_t)(hi + (lo + c < lo));
}

typedef struct {
    uint64_t sig;    /* 15 or 16 digits (normal numbers) */
    int exp;         /* decimal exponent of the digit after sig */
    uint32_t last;   /* 17th digit */
    int has_last;
} br_decimal;

#define BR_F_EXTRA 6 /* must match EXTRA_SHIFT in csrc/generate_tables.py */
#define BR_F_EXP_OFFSET 1075
#define BR_F_THRESHOLD 1000000000000000ull /* 10**15 */

/* p = floor(10**k * 2**..., 128 bits) * x, upper 128 of 192 bits */
BR_INLINE uint64_t br_scale(const uint64_t *pow10, uint64_t x, uint64_t *lo_out)
{
    uint64_t hi, carry;
    uint64_t lo = br_mul64(pow10[0], x, &hi);
    (void)br_mul64(pow10[1], x, &carry);
    lo += carry;
    *lo_out = lo;
    return hi + (lo < carry);
}

/* Powers of two: the lower rounding interval is half as wide. */
static BR_COLD br_decimal br_to_decimal_irregular(uint64_t sig, int raw_exp)
{
    int bin_exp = raw_exp - BR_F_EXP_OFFSET;
    int dec_exp = (bin_exp * 315653 - 131072) >> 20;
    int shift = bin_exp + ((-(dec_exp + 1) * 217707) >> 16) + 1 + BR_F_EXTRA;
    const uint64_t *pow10 = br_pow10[-dec_exp - 1 - BR_POW10_MIN];
    uint64_t lo, hi = br_scale(pow10, sig << shift, &lo);
    uint64_t integral = hi >> BR_F_EXTRA;
    uint64_t frac = (hi << (64 - BR_F_EXTRA)) | (lo >> BR_F_EXTRA);
    uint64_t half_ulp = pow10[0] >> (BR_F_EXTRA + 1 - shift);
    int up = half_ulp > UINT64_MAX - frac;
    int down = (half_ulp >> 1) > frac;
    uint32_t last = br_mul10_hi(frac, (1ull << 63) - 1);
    uint32_t low = br_mul10_hi(frac - (half_ulp >> 1), UINT64_MAX);
    br_decimal d = {integral + (uint64_t)up, dec_exp, last < low ? low : last, !(up | down)};
    return d;
}

BR_INLINE br_decimal br_to_decimal(uint64_t sig, int raw_exp)
{
    int bin_exp = raw_exp - BR_F_EXP_OFFSET;
    int dec_exp = (bin_exp * 78913) >> 18;
    unsigned shift = br_exp_shift[raw_exp];
    const uint64_t *pow10 = br_pow10[-dec_exp - 1 - BR_POW10_MIN];
    uint64_t lo, hi = br_scale(pow10, sig << shift, &lo);
    uint64_t integral = hi >> BR_F_EXTRA;
    uint64_t frac = (hi << (64 - BR_F_EXTRA)) | (lo >> BR_F_EXTRA);
    uint64_t half_ulp = (pow10[0] >> (BR_F_EXTRA + 1 - shift)) + (1 - (sig & 1));
    int up = frac + half_ulp < frac;
    int down = half_ulp > frac;
    uint32_t last = br_mul10_hi(frac, (1ull << 63) + 6);
    if (frac == (1ull << 62)) {
        last = 2; /* round 2.5 to 2 */
    }
    br_decimal d = {integral + (uint64_t)up, dec_exp, last, !(up | down)};
    return d;
}

static BR_COLD br_decimal br_to_decimal_subnormal(uint64_t sig)
{
    br_decimal d = br_to_decimal(sig, 1);
    uint64_t s = d.sig * 10 + (d.has_last ? d.last : 0);
    while (s < BR_F_THRESHOLD) {
        s *= 10;
        d.exp--;
    }
    d.sig = s / 10;
    d.last = (uint32_t)(s % 10);
    d.has_last = d.last != 0;
    return d;
}

#if defined(BR_FLOAT_NEON)
/* v < 10**16 -> 16 digits (0..9), most significant first. */
BR_INLINE uint8x16_t br_digits16_neon(uint64_t v)
{
    uint64_t hi;
    (void)br_mul64(v, 0xabcc77118461cefdull, &hi);
    hi >>= 26; /* v / 10**8 */
    uint64_t lo = v - hi * 100000000;

    int32x2_t x = vreinterpret_s32_u64(vcreate_u64((lo << 32) | hi));
    /* / 10000 and % 10000 in each 32-bit lane */
    int32x2_t q = vreinterpret_s32_u32(
        vshr_n_u32(vreinterpret_u32_s32(vqdmulh_n_s32(x, 109951163)), 9));
    x = vmla_n_s32(x, q, 0x10000 - 10000);
    int32x4_t y = vreinterpretq_s32_u32(vshll_n_u16(vreinterpret_u16_s32(x), 0));
    __asm__("" : "+w"(y)); /* keep clang from splitting the multiply-add below */
    /* / 100 and % 100 */
    int32x4_t q100 = vqdmulhq_n_s32(y, 5243 << 12);
    int16x8_t z = vreinterpretq_s16_s32(vmlaq_n_s32(y, q100, 0x10000 - 100));
    /* / 10 and % 10 */
    int16x8_t q10 = vqdmulhq_n_s16(z, 0xce0);
    return vrev64q_u8(vreinterpretq_u8_s16(vmlaq_n_s16(z, q10, 0x100 - 10)));
}
#endif

/* Format a finite double. Touches at most BR_MAX_FLOAT bytes at p. */
BR_INLINE uint8_t *br_fmt_double(uint8_t *p, double value)
{
    uint64_t bits;
    memcpy(&bits, &value, 8);
    uint64_t sig = bits & 0x000fffffffffffffull;
    int raw_exp = (int)((bits >> 52) & 0x7ff);
    br_decimal d;

    *p = '-';
    p += bits >> 63;

    if (BR_LIKELY(raw_exp != 0 && sig != 0)) {
        d = br_to_decimal(sig | (1ull << 52), raw_exp);
    } else if (raw_exp != 0) {
        d = br_to_decimal_irregular(1ull << 52, raw_exp);
    } else if (sig == 0) {
        memcpy(p, "0.0", 3);
        return p + 3;
    } else {
        d = br_to_decimal_subnormal(sig);
    }

    /* The number is D[0].D[1]D[2]... * 10**e where D is the 16 digits of sig without the
     * leading zero (if sig has only 15), followed by the last digit. */
    unsigned lead = d.sig < BR_F_THRESHOLD;
    int e = d.exp + 16 - (int)lead;
    uint32_t last = d.has_last ? '0' + d.last : '0';
    unsigned ndig; /* significant digits in D */

#if defined(BR_FLOAT_NEON)
    uint8x16_t dig = br_digits16_neon(d.sig);
    uint64_t nz = vget_lane_u64(
        vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(vtstq_u8(dig, dig)), 4)), 0);
    ndig = 16 - ((unsigned)__builtin_clzll(nz) >> 2);
    ndig = (d.has_last ? 17 : ndig) - lead;
    dig = vorrq_u8(dig, vdupq_n_u8('0'));
#else
    uint8_t dig[40]; /* digits, last digit, zero padding */
    memset(dig, '0', sizeof dig);
    br_put8(dig, (uint32_t)(d.sig / 100000000));
    br_put8(dig + 8, (uint32_t)(d.sig % 100000000));
    dig[16] = (uint8_t)last;
    ndig = 17;
    while (dig[ndig - 1] == '0') {
        ndig--; /* sig != 0, so this stops */
    }
    ndig -= lead;
#endif

    int fixed = e >= -5 && e <= 15;
    if (BR_UNLIKELY(fixed && e < 0)) {
        /* 0.00001234 */
        unsigned at = (unsigned)(1 - e);
        memcpy(p, "0.000000", 8);
#if defined(BR_FLOAT_NEON)
        vst1q_u8(p + at - lead, dig);
        p[at - lead + 16] = (uint8_t)last;
#else
        memcpy(p + at - lead, dig, 17);
#endif
        p[1] = '.'; /* D's leading zero may have covered it */
        return p + at + ndig;
    }

    /* Place the point after D[point]: D[0..point] '.' D[point+1..] */
    unsigned point = fixed ? (unsigned)e : 0;
#if defined(BR_FLOAT_NEON)
    uint8x16x2_t src = {{dig, vreinterpretq_u8_u64(vsetq_lane_u64(
                                  0x3030303030302e00ull | last, vdupq_n_u64(0), 0))}};
    const uint8_t *shuf = br_point_shuffle[lead][point];
    vst1q_u8(p, vqtbl2q_u8(src, vld1q_u8(shuf)));
    vst1_u8(p + 16, vqtbl2_u8(src, vld1_u8(shuf + 16)));
#else
    memcpy(p, dig + lead, point + 1);
    p[point + 1] = '.';
    memcpy(p + point + 2, dig + lead + point + 1, 17 - point);
#endif
    if (BR_LIKELY(fixed)) {
        unsigned min = point + 2; /* "100.0": pad to one digit after the point */
        return p + 1 + (ndig > min ? ndig : min);
    }
    p += ndig + (ndig > 1); /* a lone digit has no point: 1e+16 */
    const uint8_t *es = br_exp_str[e - BR_EXP_STR_MIN];
    memcpy(p, es, 8);
    return p + es[7];
}

#endif
