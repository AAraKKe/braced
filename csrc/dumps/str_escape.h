/* braced string escaping kernels over UTF-8 (or ASCII) bytes.
 *
 * Contract: every function reads only [s, s+n) and writes only the range it documents. Bytes
 * that need escaping are < 0x20, '"' and '\\'; everything else is copied.
 *
 *   br_copy_short(p, s, n, &ok)  n < 16; writes [p, p+n); ok = 0 if something needs escaping
 *   br_copy_clean(p, s, n)       n >= 16; writes [p, p+n); returns the length of the leading run
 *                                that needs no escaping (n if the whole string is clean)
 *   br_escape(p, s, n)           any n; writes [p, p + BR_ESCAPE_BOUND(n)); returns new position
 *
 * The NEON and portable versions produce identical bytes. */
#ifndef BR_STR_ESCAPE_H
#define BR_STR_ESCAPE_H

#include "writer.h"

#if !defined(BRACED_NO_SIMD) && defined(__aarch64__) && defined(__ARM_NEON) && \
    __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#include <arm_neon.h>
#define BR_STR_NEON 1
#endif

/* 6 bytes per input byte plus one 16-byte block of slack. */
#define BR_ESCAPE_BOUND(n) (6 * (size_t)(n) + 16)

/* Escape sequence, padding, length in the last byte. Zero length = not escaped. */
#define BR_U4(hi, lo) {'\\', 'u', '0', '0', hi, lo, 0, 6}
#define BR_E2(c) {'\\', c, 0, 0, 0, 0, 0, 2}
static const uint8_t br_esc[96][8] = {
    BR_U4('0', '0'), BR_U4('0', '1'), BR_U4('0', '2'), BR_U4('0', '3'),
    BR_U4('0', '4'), BR_U4('0', '5'), BR_U4('0', '6'), BR_U4('0', '7'),
    BR_E2('b'),      BR_E2('t'),      BR_E2('n'),      BR_U4('0', 'b'),
    BR_E2('f'),      BR_E2('r'),      BR_U4('0', 'e'), BR_U4('0', 'f'),
    BR_U4('1', '0'), BR_U4('1', '1'), BR_U4('1', '2'), BR_U4('1', '3'),
    BR_U4('1', '4'), BR_U4('1', '5'), BR_U4('1', '6'), BR_U4('1', '7'),
    BR_U4('1', '8'), BR_U4('1', '9'), BR_U4('1', 'a'), BR_U4('1', 'b'),
    BR_U4('1', 'c'), BR_U4('1', 'd'), BR_U4('1', 'e'), BR_U4('1', 'f'),
    ['"'] = BR_E2('"'),
    ['\\'] = BR_E2('\\'),
};

BR_INLINE int br_needs_escape(uint32_t c)
{
    return c < 0x20 || c == '"' || c == '\\';
}

/* Writes 8 bytes. c must need escaping (so c < 96). */
BR_INLINE uint8_t *br_put_escape(uint8_t *p, uint32_t c)
{
    memcpy(p, br_esc[c], 8);
    return p + br_esc[c][7];
}

/* Nonzero if any byte of x needs escaping. Exact, and independent of byte order. */
BR_INLINE uint64_t br_dirty8(uint64_t x)
{
    const uint64_t L = 0x0101010101010101ull, H = 0x8080808080808080ull;
    /* x ^ 2 maps '"' to 0x20 and keeps controls below 0x20: one "< 0x21" test covers both */
    uint64_t a = ((x ^ (L * 2)) | H) - L * 0x21;
    uint64_t b = ((x ^ (L * '\\')) | H) - L;
    return ~(a & b) & ~x & H;
}

BR_INLINE uint64_t br_load64(const uint8_t *s) { uint64_t v; memcpy(&v, s, 8); return v; }
BR_INLINE uint32_t br_load32(const uint8_t *s) { uint32_t v; memcpy(&v, s, 4); return v; }

BR_INLINE uint8_t *br_escape_bytes(uint8_t *p, const uint8_t *s, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        uint8_t c = s[i];
        if (BR_UNLIKELY(br_needs_escape(c))) {
            p = br_put_escape(p, c);
        } else {
            *p++ = c;
        }
    }
    return p;
}

#if defined(BR_STR_NEON)
BR_INLINE uint8x16_t br_dirty16(uint8x16_t v)
{
    uint8x16_t low = vcltq_u8(veorq_u8(v, vdupq_n_u8(2)), vdupq_n_u8(0x21));
    return vorrq_u8(low, vceqq_u8(v, vdupq_n_u8('\\')));
}
/* 4 bits per byte lane */
BR_INLINE uint64_t br_mask16(uint8x16_t m)
{
    return vget_lane_u64(vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(m), 4)), 0);
}
#endif

BR_INLINE int br_copy_short(uint8_t *p, const uint8_t *s, size_t n)
{
    if (n >= 8) {
#if defined(BR_STR_NEON)
        uint8x8_t a = vld1_u8(s), b = vld1_u8(s + n - 8);
        vst1_u8(p, a);
        vst1_u8(p + n - 8, b);
        return br_mask16(br_dirty16(vcombine_u8(a, b))) == 0;
#else
        uint64_t a = br_load64(s), b = br_load64(s + n - 8);
        memcpy(p, &a, 8);
        memcpy(p + n - 8, &b, 8);
        return (br_dirty8(a) | br_dirty8(b)) == 0;
#endif
    }
    if (n >= 4) {
        uint32_t a = br_load32(s), b = br_load32(s + n - 4);
        memcpy(p, &a, 4);
        memcpy(p + n - 4, &b, 4);
        return br_dirty8(a | (uint64_t)b << 32) == 0;
    }
    if (n != 0) {
        uint8_t a = s[0], b = s[n >> 1], c = s[n - 1];
        p[0] = a;
        p[n >> 1] = b;
        p[n - 1] = c;
        return br_dirty8(0x2020202020000000ull | a | (uint64_t)b << 8 | (uint64_t)c << 16) == 0;
    }
    return 1;
}

#if defined(BR_STR_NEON)
/* Copies 16 bytes at offset i; returns the mask of bytes needing escapes. */
BR_INLINE uint8x16_t br_copy16(uint8_t *p, const uint8_t *s, size_t i)
{
    uint8x16_t v = vld1q_u8(s + i);
    vst1q_u8(p + i, v);
    return br_dirty16(v);
}
BR_INLINE uint8x16_t br_copy32(uint8_t *p, const uint8_t *s, size_t i)
{
    uint8x16x2_t v = vld1q_u8_x2(s + i);
    vst1q_u8_x2(p + i, v);
    return vorrq_u8(br_dirty16(v.val[0]), br_dirty16(v.val[1]));
}
/* Position of the first byte needing an escape, given that there is one. */
BR_INLINE size_t br_find_dirty(const uint8_t *s, size_t n)
{
    size_t i = 0;
    uint64_t m;
    for (; n - i >= 16; i += 16) {
        m = br_mask16(br_dirty16(vld1q_u8(s + i)));
        if (m != 0) {
            return i + ((size_t)__builtin_ctzll(m) >> 2);
        }
    }
    m = br_mask16(br_dirty16(vld1q_u8(s + n - 16)));
    return n - 16 + ((size_t)__builtin_ctzll(m) >> 2);
}
#endif

BR_INLINE size_t br_copy_clean(uint8_t *p, const uint8_t *s, size_t n)
{
#if defined(BR_STR_NEON)
    /* Size classes with overlapping blocks instead of loops: one branch per class. */
    uint8x16_t d;
    if (n <= 32) {
        d = vorrq_u8(br_copy16(p, s, 0), br_copy16(p, s, n - 16));
    } else if (n <= 64) {
        d = vorrq_u8(br_copy32(p, s, 0), br_copy32(p, s, n - 32));
    } else {
        size_t i = 0;
        for (; n - i > 64; i += 64) {
            d = vorrq_u8(br_copy32(p, s, i), br_copy32(p, s, i + 32));
            if (BR_UNLIKELY(br_mask16(d) != 0)) {
                return i + br_find_dirty(s + i, 64);
            }
        }
        d = vorrq_u8(br_copy32(p, s, n - 64), br_copy32(p, s, n - 32));
    }
    if (BR_LIKELY(br_mask16(d) == 0)) {
        return n;
    }
    return br_find_dirty(s, n);
#else
    size_t i = 0;
    for (; n - i >= 8; i += 8) {
        uint64_t v = br_load64(s + i);
        if (BR_UNLIKELY(br_dirty8(v) != 0)) {
            break;
        }
        memcpy(p + i, &v, 8);
    }
    for (; i < n && !br_needs_escape(s[i]); i++) {
        p[i] = s[i];
    }
    return i;
#endif
}

#if defined(BR_STR_NEON)
/* Sliding window over this table: shifts a vector left by k bytes, filling with zeros. */
static const uint8_t br_shift[32] = {0,    1,    2,    3,    4,    5,    6,    7,
                                     8,    9,    10,   11,   12,   13,   14,   15,
                                     0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
                                     0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff};

/* Escapes the first `len` (1..16) bytes of v. Writes [p, p + 6 * len + 16). */
BR_INLINE uint8_t *br_escape_block(uint8_t *p, uint8x16_t v, size_t len)
{
    uint64_t m = br_mask16(br_dirty16(v)) & (~0ull >> (64 - 4 * len));
    size_t done = 0;
    vst1q_u8(p, v);
    while (m != 0) {
        size_t pos = (size_t)__builtin_ctzll(m) >> 2;
        uint8x16_t rest = vqtbl1q_u8(v, vld1q_u8(br_shift + pos)); /* escapee first */
        p = br_put_escape(p + (pos - done), vgetq_lane_u8(rest, 0));
        done = pos + 1;
        m &= ~(0xfull << (pos * 4));
        vst1q_u8(p, vextq_u8(rest, rest, 1));
    }
    return p + (len - done);
}
#endif

BR_INLINE uint8_t *br_escape(uint8_t *p, const uint8_t *s, size_t n)
{
#if defined(BR_STR_NEON)
    if (n >= 16) {
        while (n > 16) {
            p = br_escape_block(p, vld1q_u8(s), 16);
            s += 16;
            n -= 16;
        }
        /* 1..16 bytes left: load the block that ends at the end of the string */
        uint8x16_t v = vld1q_u8(s + n - 16);
        return br_escape_block(p, vqtbl1q_u8(v, vld1q_u8(br_shift + (16 - n))), n);
    }
#endif
    return br_escape_bytes(p, s, n);
}

#endif
