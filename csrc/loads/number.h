/* braced loads: number parsing.
 *
 * Decimal to double uses the Eisel-Lemire algorithm (D. Lemire, "Number Parsing at a
 * Gigabyte per Second", 2021; M. Eisel). The code is derived from fast_float and
 * br_four_digits from simdjson, both MIT, see THIRD-PARTY-NOTICES.md; the table is computed by
 * csrc/generate_tables.py. Only the first 19 digits of a number take part; where the others
 * decide, br_number_slow compares exactly.
 *
 * Other code in the process may have set the processor to another rounding mode or to treat
 * subnormal numbers as zero, and the result must not depend on it. So this is integer arithmetic:
 * do not divide, compare or convert doubles here. The one exception is in br_number: on AArch64,
 * short numbers are divided after a look at the mode. */
#ifndef BRACED_NUMBER_H
#define BRACED_NUMBER_H

#include "reader.h"

/* Ints in [0, BR_SMALL_INTS) are preallocated and shared. */
#define BR_SMALL_INTS 1024

/* Other ints of at most 32 bits plus sign go through a direct-mapped cache, because ids and
 * references to them repeat. A hit compares the value; an int is only kept the second time
 * its slot sees the same value. After BR_INT_CREDIT more misses than hits the rest of the
 * document bypasses the cache. Bound: BR_INT_SLOTS ints of 32 bytes. */
#define BR_INT_SLOTS 2048
#define BR_INT_CREDIT 256
typedef struct {
    int64_t value;
    PyObject *obj; /* owned; NULL = value was seen once (or never, for the initial 0) */
} br_int_entry;

typedef struct {
    BR_LINE_ALIGNED PyObject *small[BR_SMALL_INTS];
    BR_LINE_ALIGNED br_int_entry seen[BR_INT_SLOTS];
} br_ints;

PyObject *br_int_get(br_ctx *c, br_ints *ints, int64_t v);

int br_ints_init(br_ints *ints);
void br_ints_release(br_ints *ints); /* leaves pointers to what it has released, see state.h */

extern const uint64_t br_pow10_u64[17];

#define BR_POW5_MIN (-342)
#define BR_POW5_MAX 308
extern const uint64_t br_pow5[BR_POW5_MAX - BR_POW5_MIN + 1][2];

/* Handles every number the inline path does not, from its first byte (digit or '-'). */
PyObject *br_number_slow(br_ctx *c, const uint8_t *start);

BR_INLINE uint64_t br_mul128(uint64_t a, uint64_t b, uint64_t *hi)
{
#ifdef __SIZEOF_INT128__
    unsigned __int128 r = (unsigned __int128)a * b;
    *hi = (uint64_t)(r >> 64);
    return (uint64_t)r;
#else
    uint64_t al = (uint32_t)a, ah = a >> 32, bl = (uint32_t)b, bh = b >> 32;
    uint64_t ll = al * bl, lh = al * bh, hl = ah * bl, hh = ah * bh;
    uint64_t mid = (ll >> 32) + (uint32_t)lh + (uint32_t)hl;
    *hi = hh + (lh >> 32) + (hl >> 32) + (mid >> 32);
    return (mid << 32) | (uint32_t)ll;
#endif
}

BR_INLINE double br_make_double(uint64_t bits)
{
    double d;
    memcpy(&d, &bits, 8);
    return d;
}

#define BR_INF_BITS (2047ULL << 52)

/* The bits of w * 10**q correctly rounded, BR_INF_BITS if it overflows. w != 0.
 *
 * The product is cut off after 128 bits. That the rest cannot change the result is proved by Mushtak
 * and Lemire, "Fast Number Parsing Without Fallback", 2023, and checked for the table by
 * test_no_product_is_undecided in tests/test_loads_numbers.py. */
BR_INLINE uint64_t br_eisel_lemire(uint64_t w, int64_t q)
{
    BR_CHECK(w != 0);
    if (BR_UNLIKELY(q < BR_POW5_MIN)) {
        return 0; /* w < 2**64 < 10**20, so the value is far below half the least subnormal */
    }
    if (BR_UNLIKELY(q > BR_POW5_MAX)) {
        return BR_INF_BITS;
    }
    const int lz = __builtin_clzll(w);
    w <<= lz;
    const uint64_t *t = br_pow5[q - BR_POW5_MIN];
    uint64_t hi;
    uint64_t lo = br_mul128(w, t[0], &hi);
    if (BR_UNLIKELY((hi & 0x1ff) == 0x1ff)) { /* the low half of the power could change the result */
        uint64_t hi2;
        (void)br_mul128(w, t[1], &hi2);
        lo += hi2;
        hi += lo < hi2;
    }
    const int upper = (int)(hi >> 63);
    const int shift = upper + 64 - 52 - 3;
    uint64_t m = hi >> shift; /* 53 bits plus one rounding bit */
    /* floor(q * log2(10)) + 63, exact over the table range */
    int64_t e = (((152170 + 65536) * q) >> 16) + 63 + upper - lz + 1023;
    if (BR_UNLIKELY(e <= 0)) { /* subnormal or zero */
        if (1 - e >= 64) {
            return 0;
        }
        m >>= 1 - e;
        m += m & 1;
        m >>= 1;
        return m; /* m == 2**52 is the least normal, encoded correctly */
    }
    /* Exactly halfway: only possible for small |q|; round to even. */
    if (BR_UNLIKELY(lo <= 1 && q >= -4 && q <= 23 && (m & 3) == 1) && (m << shift) == hi) {
        m &= ~1ULL;
    }
    m += m & 1;
    m >>= 1;
    if (m >= (2ULL << 52)) {
        m = 1ULL << 52;
        e++;
    }
    if (BR_UNLIKELY(e >= 2047)) {
        return BR_INF_BITS;
    }
    return (m & ~(1ULL << 52)) | ((uint64_t)e << 52);
}

/* High bit set in every byte that is not an ASCII digit. */
BR_INLINE uint64_t br_nondigits(uint64_t v)
{
    const uint64_t x = v ^ 0x3030303030303030ULL; /* digits become 0..9 */
    return (((x & 0x7f7f7f7f7f7f7f7fULL) + 0x7676767676767676ULL) | x) & 0x8080808080808080ULL;
}

BR_INLINE int br_four_digits(const uint8_t *s)
{
    const uint32_t v = br_load32(s);
    return ((v & 0xf0f0f0f0u) | (((v + 0x06060606u) & 0xf0f0f0f0u) >> 4)) == 0x33333333u;
}

/* Value of 8 ASCII digits, byte 0 most significant. Bytes of zero count as digit 0. */
BR_INLINE uint64_t br_parse8(uint64_t v)
{
    v &= 0x0f0f0f0f0f0f0f0fULL;
    v = (v * 10 + (v >> 8)) & 0x00ff00ff00ff00ffULL;
    v = (v * 100 + (v >> 16)) & 0x0000ffff0000ffffULL;
    return (v * 10000 + (v >> 32)) & 0xffffffffULL;
}

/* Append the run of 0..8 digits at s to *w; returns its length. Reads 8 bytes. */
BR_INLINE unsigned br_digits8(const uint8_t *s, uint64_t *w)
{
    const uint64_t v = br_load64(s);
    const uint64_t m = br_nondigits(v);
    if (m == 0) {
        *w = *w * 100000000ULL + br_parse8(v);
        return 8;
    }
    const unsigned n = (unsigned)__builtin_ctzll(m) >> 3;
    /* Right-align the digits; two shifts so that n == 0 is defined (and adds 0). */
    *w = *w * br_pow10_u64[n] + br_parse8((v << 8) << (56 - 8 * n));
    return n;
}

/* Append the run of 0..16 digits at s to *w, modulo 2**64; returns its length. Reads 16
 * bytes. No branches on the length: one instruction sequence for every run. */
BR_INLINE unsigned br_digits16(const uint8_t *s, uint64_t *w)
{
#if BR_NEON
    static const uint8_t align[32] = { /* align + n selects the n digits right-aligned */
        255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255,
        0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
    };
    static const uint8_t w1[16] = {10, 1, 10, 1, 10, 1, 10, 1, 10, 1, 10, 1, 10, 1, 10, 1};
    static const uint16_t w2[8] = {100, 1, 100, 1, 100, 1, 100, 1};
    static const uint32_t w3[4] = {10000, 1, 10000, 1};
    const uint8x16_t d = vsubq_u8(vld1q_u8(s), vdupq_n_u8('0'));
    const uint64_t m = vget_lane_u64(vreinterpret_u64_u8(vshrn_n_u16(
        vreinterpretq_u16_u8(vcgtq_u8(d, vdupq_n_u8(9))), 4)), 0);
    const unsigned n = m == 0 ? 16 : (unsigned)__builtin_ctzll(m) >> 2;
    const uint8x16_t r = vqtbl1q_u8(d, vld1q_u8(align + n));
    const uint16x8_t p2 = vpaddlq_u8(vmulq_u8(r, vld1q_u8(w1)));
    const uint32x4_t p4 = vpaddlq_u16(vmulq_u16(p2, vld1q_u16(w2)));
    const uint64x2_t p8 = vpaddlq_u32(vmulq_u32(p4, vld1q_u32(w3)));
    *w = *w * br_pow10_u64[n] + vgetq_lane_u64(p8, 0) * 100000000ULL + vgetq_lane_u64(p8, 1);
    return n;
#else
    unsigned n = br_digits8(s, w);
    if (n == 8) {
        n += br_digits8(s + 8, w);
    }
    return n;
#endif
}

/* Whether br_number divides numbers of at most 15 digits. The algorithm below takes less time than a
 * division on x86-64, and more on AArch64. */
#ifdef __aarch64__
#define BR_DIVIDE 1
#else
#define BR_DIVIDE 0
#endif

/* w * 10**-nf for 0 < w < 10**19, 0 < nf <= 19: the same algorithm with the cases that
 * cannot happen in this range removed (zero, subnormal, overflow). */
BR_INLINE uint64_t br_eisel_lemire_small(uint64_t w, unsigned nf)
{
    const int lz = __builtin_clzll(w);
    w <<= lz;
    const uint64_t *t = br_pow5[-BR_POW5_MIN - (int)nf];
    uint64_t hi;
    uint64_t lo = br_mul128(w, t[0], &hi);
    /* Always where short numbers come here: the branch would depend on whether the quotient is exact,
     * as for 1.5 and 2.0, which is hard to predict in them. */
    if (!BR_DIVIDE || BR_UNLIKELY((hi & 0x1ff) == 0x1ff)) {
        uint64_t hi2;
        (void)br_mul128(w, t[1], &hi2);
        lo += hi2;
        hi += lo < hi2;
    }
    const unsigned upper = (unsigned)(hi >> 63);
    const unsigned shift = upper + 9;
    uint64_t m = hi >> shift;
    const int e = ((-217706 * (int)nf) >> 16) + 63 + 1023 + (int)upper - lz;
    /* Where short numbers come here, lo <= 1 and (m & 3) == 1 in one branch, for the same reason. */
    if ((BR_DIVIDE ? BR_UNLIKELY(lo <= 1) && (m & 3) == 1 : BR_UNLIKELY(((lo >> 1) | ((m & 3) ^ 1)) == 0)) && nf <= 4
        && (m << shift) == hi) {
        m &= ~1ULL;
    }
    m = (m + 1) >> 1;
    /* m has its implicit bit (or rounded up to 2**53): adding it carries into e. */
    return ((uint64_t)(e - 1) << 52) + m;
}

#if BR_DIVIDE
extern const double br_pow10_f64[16];

/* Whether the processor rounds to nearest, as it does unless told otherwise. */
BR_INLINE int br_rounds_to_nearest(void)
{
    uint64_t fpcr;
    __asm__ volatile("mrs %0, fpcr" : "=r"(fpcr));
    return (fpcr & 0xc00000) == 0; /* RMode */
}
#endif

typedef struct {
    uint64_t w;
    const uint8_t *s;
} br_digits;

/* The rest of an integer with 8 or more digits at s, at most 16 of them: v is the first 8, w the
 * digits before them. The value is modulo 2**64. Reads 8 bytes at s + 8. */
BR_INLINE br_digits br_digits_from8(const uint8_t *s, uint64_t v, uint64_t w)
{
    w = w * 100000000ULL + br_parse8(v);
    const unsigned n = br_digits8(s + 8, &w);
    return (br_digits){w, s + 8 + n};
}

/* br_number is part of the parser's loop. GCC for AArch64 keeps the constants for 8 digits in
 * registers there, which makes other values slower (true, false and null by 5 % on Neoverse-V3), so
 * there it is a function of its own. Clang has registers left, and the call would cost more. */
#if defined(__aarch64__) && defined(__GNUC__) && !defined(__clang__)
br_digits br_long_digits(const uint8_t *s, uint64_t v, uint64_t w);
#else
#define br_long_digits br_digits_from8
#endif

/* Parse the number at p, whose first byte is '-' or a digit. Returns a new reference
 * and stores the end of the number in *pp; on failure returns NULL with c->err set.
 * *small says whether the number is one of br_ints.small. It is a constant on each path,
 * so a test of it after the call costs other numbers nothing.
 *
 * Budget: sign, 19 digits, '.' and a 16-byte block that starts at most 19 digits in:
 * every load ends within 1 + 20 + 1 + 32 = 54 bytes. Callers guarantee 56. The slow path
 * is bounded by c->end. */
BR_INLINE PyObject *br_number(br_ctx *c, br_ints *ints, const uint8_t *p, const uint8_t **pp, int *small)
{
    *small = 0;
    const uint8_t *const start = p;
    BR_CHECK(c->lim - p >= 56);
    const int neg = *p == '-';
    const uint8_t *s = p + neg;
    const uint8_t *const first = s;
    uint64_t w = (uint64_t)*s - '0';
    unsigned d;
    if (BR_UNLIKELY(w > 9)) {
        return br_fail(c, BR_E_DIGIT_SIGN, s);
    }
    s++;
    /* Short ints one digit at a time (their lengths predict well, and a branch does not
     * make the next token wait for a count), the rest of a long one in blocks of 8. Not
     * br_digits16: how many digits CPython needs for the int is a branch on the value that
     * is often predicted wrongly, and the value is there much later from vector code. */
    if ((d = (unsigned)*s - '0') <= 9) {
        if (BR_UNLIKELY(w == 0)) {
            return br_fail(c, BR_E_LEADING_ZERO, first);
        }
        w = w * 10 + d;
        s++;
        if ((d = (unsigned)*s - '0') <= 9) {
            w = w * 10 + d;
            s++;
            if ((d = (unsigned)*s - '0') <= 9) {
                w = w * 10 + d;
                s++;
                const uint64_t v = br_load64(s);
                if (br_nondigits(v) == 0) {
                    const br_digits r = br_long_digits(s, v, w);
                    w = r.w;
                    s = r.s;
                    if (BR_UNLIKELY(s - first > 19)) { /* w may have wrapped */
                        goto slow;
                    }
                }
                else {
                    while ((d = (unsigned)*s - '0') <= 9) { /* at most 7 times */
                        w = w * 10 + d;
                        s++;
                    }
                }
            }
        }
    }
    const uint8_t ch = *s;
    if (ch == '.') {
        const unsigned ni = (unsigned)(s - first);
        const uint8_t *const frac = ++s;
        if (br_four_digits(s)) {
            unsigned n = br_digits16(s, &w);
            s += n;
            if (BR_UNLIKELY(n == 16)) {
                s += br_digits16(s, &w);
            }
        }
        else {
            while ((d = (unsigned)*s - '0') <= 9) { /* at most 3 times */
                w = w * 10 + d;
                s++;
            }
            if (BR_UNLIKELY(s == frac)) {
                return br_fail(c, BR_E_DIGIT_POINT, s);
            }
        }
        const unsigned nf = (unsigned)(s - frac);
        if (BR_UNLIKELY((*s | 0x20) == 'e')) {
            goto slow;
        }
#if BR_DIVIDE
        /* Both operands are exact, so there is one rounding (Clinger), and the result is not
         * subnormal. In other modes, go on below. */
        if (ni + nf <= 15 && BR_LIKELY(br_rounds_to_nearest())) {
            const double quotient = (double)w / br_pow10_f64[nf];
            *pp = s;
            return PyFloat_FromDouble(neg ? -quotient : quotient);
        }
#endif
        if (BR_UNLIKELY(ni + nf > 19)) {
            goto slow;
        }
        const uint64_t bits = BR_LIKELY(w != 0) ? br_eisel_lemire_small(w, nf) : 0;
        *pp = s;
        return PyFloat_FromDouble(br_make_double(bits | (uint64_t)neg << 63));
    }
    if (BR_UNLIKELY((ch | 0x20) == 'e')) {
        goto slow;
    }
    *pp = s;
    if (w < BR_SMALL_INTS) {
        if (BR_UNLIKELY(neg)) {
            return PyLong_FromLongLong(-(long long)w);
        }
        *small = 1;
        return Py_NewRef(ints->small[w]);
    }
    if (w >> 32 == 0 && BR_LIKELY(c->int_credit > 0)) {
        return br_int_get(c, ints, neg ? -(int64_t)w : (int64_t)w);
    }
    if (BR_UNLIKELY(w > INT64_MAX)) {
        if (!neg) {
            return PyLong_FromUnsignedLongLong(w);
        }
        goto slow; /* -2**63 or beyond */
    }
    return PyLong_FromLongLong(neg ? -(long long)w : (long long)w);

slow:;
    PyObject *r = br_number_slow(c, start);
    *pp = c->p;
    return r;
}

#endif
