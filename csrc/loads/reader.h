/* braced loads: input cursor and bounded loads.
 *
 * Invariants:
 *   J1  Every load of k bytes at p satisfies k <= lim - p.
 *   J2  The parser guarantees BR_MARGIN readable bytes at the start of every key and
 *       every array element (BR_ENSURE). Code that starts from such a point may use
 *       fixed-size loads as long as the bytes consumed plus the load width stay within
 *       BR_MARGIN; anything of unbounded length (strings, whitespace, digits) checks
 *       lim on every step.
 *   J3  The input bytes are immutable and alive for the whole parse (see loads.c).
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

#define BR_INLINE static inline __attribute__((always_inline))
#define BR_COLD __attribute__((noinline, cold))
#define BR_NOINLINE __attribute__((noinline))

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
    uint8_t *scratch;      /* unescape buffer, >= remaining input + 16 bytes */
    size_t scratch_cap;
    uint8_t *scratch_heap; /* the same when heap allocated, else NULL */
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
#if BR_NEON
    /* Table lookup classifies 0x00..0x0f; larger values look up as 0. */
    static const uint8_t tab[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xff, 0, 0, 0xff, 0, 0};
    const uint8x16_t t = vld1q_u8(tab);
    while (BR_LIKELY(lim - p >= 16)) {
        uint8x16_t v = vld1q_u8(p);
        uint8x16_t ws = vorrq_u8(vqtbl1q_u8(t, v), vceqq_u8(v, vdupq_n_u8(0x20)));
        uint64_t m = ~vget_lane_u64(
            vreinterpret_u64_u8(vshrn_n_u16(vreinterpretq_u16_u8(ws), 4)), 0);
        if (m != 0) {
            return p + (__builtin_ctzll(m) >> 2);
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
