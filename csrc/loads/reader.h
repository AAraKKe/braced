/* braced loads: input cursor and bounded loads.
 *
 * Invariants:
 *   J1  Every load of k bytes at p satisfies k <= lim - p.
 *   J2  The parser guarantees BR_MARGIN readable bytes at the start of every key and
 *       every array element (BR_ENSURE). Code that starts from such a point may use
 *       fixed-size loads as long as the bytes consumed plus the load width stay within
 *       BR_MARGIN; anything of unbounded length (strings, whitespace, digits) checks
 *       lim on every step.
 *   J3  The input bytes are immutable and alive for the whole parse: br_loads has a
 *       reference to the object, or a copy of a buffer that can change.
 *
 * How J2 is met near the end of the input without reading past it: the first time
 * fewer than BR_MARGIN bytes remain, those bytes (only those, < BR_MARGIN) are copied
 * to a zero-filled buffer of 2 * BR_MARGIN bytes and parsing continues there. `end`
 * is the logical end of input, `lim` the physical end of readable memory. NUL is not
 * valid anywhere in JSON outside an error, so no token ever extends past `end`, and
 * p <= end always holds. */
#ifndef BRACED_READER_H
#define BRACED_READER_H

#include "braced.h"
#include <string.h>

#if !defined(BRACED_NO_SIMD) && defined(__aarch64__) && defined(__ARM_NEON) && \
    __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#define BR_NEON 1
#include <arm_neon.h>
#else
#define BR_NEON 0
#endif
#if !defined(BRACED_NO_SIMD) && defined(__SSE2__)
#define BR_SSE 1
#include <emmintrin.h>      /* every x86-64 CPU has it; for 32-bit x86, setup.py asks for it */
#else
#define BR_SSE 0
#endif
#define BR_SIMD (BR_NEON || BR_SSE)

#define BR_INLINE static inline __attribute__((always_inline))
#define BR_COLD __attribute__((noinline, cold))
#define BR_NOINLINE __attribute__((noinline))
/* An array of entries whose size is a power of two has none that lies in two cache lines. */
#define BR_LINE_ALIGNED __attribute__((aligned(64)))

#define BR_MARGIN 128

/* Hide where a value came from, so the compiler cannot replace a guess that was just
 * compared equal to a computed value by the computed value. */
#define BR_OPAQUE(x) __asm__("" : "+r"(x))

#ifdef BRACED_SANITIZE
#define BR_CHECK(cond) do { if (!(cond)) { fprintf(stderr, "braced: check failed: %s (%s:%d)\n", #cond, __FILE__, __LINE__); abort(); } } while (0)
#else
#define BR_CHECK(cond) ((void)0)
#endif

/* Byte order independent: byte 0 of memory is the least significant byte. */
BR_INLINE uint64_t br_load64(const uint8_t *p)
{
    uint64_t v;
    memcpy(&v, p, 8);
#if __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    v = __builtin_bswap64(v);
#endif
    return v;
}

BR_INLINE uint32_t br_load32(const uint8_t *p)
{
    uint32_t v;
    memcpy(&v, p, 4);
#if __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    v = __builtin_bswap32(v);
#endif
    return v;
}

/* Sixteen bytes. A mask has BR_LANE bits per byte, byte 0 lowest: all set, or none. */
#if BR_SSE && SIZEOF_VOID_P == 4
typedef uint32_t br_mask;
#else
typedef uint64_t br_mask;
#endif
#if BR_NEON
typedef uint8x16_t br_v16;
#define BR_LANE 4
BR_INLINE br_v16 br_vload(const uint8_t *p) { return vld1q_u8(p); }
BR_INLINE void br_vstore(uint8_t *p, br_v16 v) { vst1q_u8(p, v); }
BR_INLINE br_v16 br_vor(br_v16 a, br_v16 b) { return vorrq_u8(a, b); }
BR_INLINE br_v16 br_veq(br_v16 v, uint8_t b) { return vceqq_u8(v, vdupq_n_u8(b)); }
BR_INLINE br_v16 br_vcontrol(br_v16 v) { return vcltq_u8(v, vdupq_n_u8(0x20)); }
/* Control characters and anything that is not ASCII, the negative signed bytes. */
BR_INLINE br_v16 br_vcontrol_or_high(br_v16 v) { return vcltq_s8(vreinterpretq_s8_u8(v), vdupq_n_s8(0x20)); }
BR_INLINE int br_vany_high(br_v16 v) { return vmaxvq_u8(v) >= 0x80; }
BR_INLINE br_mask br_vmask(br_v16 m)
{
    return vget_lane_u64(vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(m), 4)), 0);
}
/* One bit per byte of 64, byte 0 lowest. Every byte of the arguments is 0xff or 0. */
BR_INLINE uint64_t br_vbits64(br_v16 a, br_v16 b, br_v16 c, br_v16 d)
{
    const uint8x16_t bit = vreinterpretq_u8_u64(vdupq_n_u64(0x8040201008040201ULL));
    const uint8x16_t ab = vpaddq_u8(vandq_u8(a, bit), vandq_u8(b, bit));
    const uint8x16_t cd = vpaddq_u8(vandq_u8(c, bit), vandq_u8(d, bit));
    const uint8x16_t all = vpaddq_u8(ab, cd);
    return vgetq_lane_u64(vreinterpretq_u64_u8(vpaddq_u8(all, all)), 0);
}
BR_INLINE br_v16 br_vhigh(br_v16 v) { return vcltq_s8(vreinterpretq_s8_u8(v), vdupq_n_s8(0)); }
#elif BR_SSE
typedef __m128i br_v16;
#define BR_LANE 1
BR_INLINE br_v16 br_vload(const uint8_t *p) { return _mm_loadu_si128((const __m128i *)p); }
BR_INLINE void br_vstore(uint8_t *p, br_v16 v) { _mm_storeu_si128((__m128i *)p, v); }
BR_INLINE br_v16 br_vor(br_v16 a, br_v16 b) { return _mm_or_si128(a, b); }
BR_INLINE br_v16 br_veq(br_v16 v, uint8_t b) { return _mm_cmpeq_epi8(v, _mm_set1_epi8((char)b)); }
BR_INLINE br_v16 br_vcontrol(br_v16 v) { return _mm_cmpeq_epi8(_mm_min_epu8(v, _mm_set1_epi8(0x1f)), v); }
BR_INLINE br_v16 br_vcontrol_or_high(br_v16 v) { return _mm_cmplt_epi8(v, _mm_set1_epi8(0x20)); }
BR_INLINE int br_vany_high(br_v16 v) { return _mm_movemask_epi8(v) != 0; }
BR_INLINE br_mask br_vmask(br_v16 m) { return (uint32_t)_mm_movemask_epi8(m); }
/* One bit per byte of 64, byte 0 lowest: the highest bit of each. */
BR_INLINE uint64_t br_vbits64(br_v16 a, br_v16 b, br_v16 c, br_v16 d)
{
    const uint32_t ab = (uint32_t)(br_vmask(a) | br_vmask(b) << 16), cd = (uint32_t)(br_vmask(c) | br_vmask(d) << 16);
    return ab | (uint64_t)cd << 32;
}
BR_INLINE br_v16 br_vhigh(br_v16 v) { return v; }
#endif
/* x86 has an instruction for this only since x86-64-v2, which loads does not need. */
BR_INLINE unsigned br_popcount64(uint64_t v)
{
#if BR_NEON
    return (unsigned)__builtin_popcountll(v);
#else
    v -= v >> 1 & 0x5555555555555555ULL;
    v = (v & 0x3333333333333333ULL) + (v >> 2 & 0x3333333333333333ULL);
    return (unsigned)(((v + (v >> 4)) & 0x0f0f0f0f0f0f0f0fULL) * 0x0101010101010101ULL >> 56);
#endif
}
#if BR_SIMD
/* Byte that the lowest bit of a mask belongs to; m != 0. */
BR_INLINE unsigned br_vfirst(br_mask m)
{
#if BR_SSE && SIZEOF_VOID_P == 4
    return (unsigned)__builtin_ctz(m) / BR_LANE;
#else
    return (unsigned)__builtin_ctzll(m) / BR_LANE;
#endif
}
#endif

/* Error codes; the messages are in loads.c. */
typedef enum {
    BR_E_NONE = 0,     /* with a NULL result: a Python exception is already set */
    BR_E_EMPTY,
    BR_E_EOF,
    BR_E_UTF8,
    BR_E_VALUE,
    BR_E_LITERAL_TRUE,
    BR_E_LITERAL_FALSE,
    BR_E_LITERAL_NULL,
    BR_E_KEY,
    BR_E_COLON,
    BR_E_ARR_SEP,
    BR_E_OBJ_SEP,
    BR_E_TRAILING_COMMA,
    BR_E_TRAILING,
    BR_E_DEPTH,
    BR_E_CONTROL,
    BR_E_ESCAPE,
    BR_E_ESCAPE_LOW,
    BR_E_HIGH_SURROGATE,
    BR_E_LOW_SURROGATE,
    BR_E_NO_LOW_SURROGATE,
    BR_E_LEADING_ZERO,
    BR_E_DIGIT_SIGN,
    BR_E_DIGIT_POINT,
    BR_E_DIGIT_EXP,
    BR_E_INF,
} br_err;

/* Parse context. Hot cursors live in locals of the parser; out-of-line helpers
 * report the new cursor through `p` and failures through `err` / `errp`. */
typedef struct {
    const uint8_t *end;    /* logical end of input */
    const uint8_t *lim;    /* end of readable memory (== end in the main buffer) */
    const uint8_t *p;      /* out: cursor after an out-of-line helper */
    const uint8_t *errp;   /* where the error is */
    br_err err;
    int int_credit;        /* see br_int_get; <= 0: do not use the int cache */
    int row_credit;        /* <= 0: no longer look for rows of small ints, see small_ints in parser.c */
    int constant_credit;   /* the same for rows of true, false and null */
    uint8_t *scratch;      /* unescape buffer, >= remaining input + 16 bytes */
    size_t scratch_cap;
    uint8_t *scratch_heap; /* the same when heap allocated, else NULL */
    /* Seldom needed by br_parse, where they would take registers from other variables. */
    const uint8_t *begin;    /* of the input */
    PyObject **stack_inline; /* the value stack that the parse starts with */
    uint8_t scratch_stack[512];
} br_ctx;

BR_INLINE PyObject *br_fail(br_ctx *c, br_err e, const uint8_t *at)
{
    /* Running into the end of the document is always reported as such. */
    if (at >= c->end) {
        at = c->end;
        e = BR_E_EOF;
    }
    c->err = e;
    c->errp = at;
    return NULL;
}

/* First byte in [p, lim) that is not JSON whitespace, or lim. */
BR_INLINE const uint8_t *br_skip_ws(const uint8_t *p, const uint8_t *lim)
{
#if BR_SIMD
#if BR_NEON
    /* Table lookup classifies 0x00..0x0f; larger values look up as 0. */
    static const uint8_t tab[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xff, 0, 0, 0xff, 0, 0};
    const uint8x16_t t = vld1q_u8(tab);
#endif
    while (BR_LIKELY(lim - p >= 16)) {
        const br_v16 v = br_vload(p);
#if BR_NEON
        const br_v16 ws = br_vor(vqtbl1q_u8(t, v), br_veq(v, ' '));
#else
        const br_v16 ws = br_vor(br_vor(br_veq(v, ' '), br_veq(v, '\n')), br_vor(br_veq(v, '\r'), br_veq(v, '\t')));
#endif
        const br_mask m = br_vmask(ws) ^ (br_mask)(UINT64_MAX >> (64 - 16 * BR_LANE));
        if (m != 0) {
            return p + br_vfirst(m);
        }
        p += 16;
    }
#else
    while (lim - p >= 8 && br_load64(p) == 0x2020202020202020ULL) {
        p += 8;
    }
#endif
    while (p < lim && (*p == ' ' || *p == '\n' || *p == '\r' || *p == '\t')) {
        p++;
    }
    return p;
}

#endif
