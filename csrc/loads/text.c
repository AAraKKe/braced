/* braced loads: UTF-8 to the characters of a str (see text.h).
 *
 * The vector code treats every one of 16 bytes as if a character began there and computes that character from
 * the byte and the up to three after it. Then it keeps the results of the bytes that do begin a character. No
 * branch depends on the text, so a mix of scripts, spaces and punctuation costs the same as a single script. */
#include "text.h"

/* Strict decoder (RFC 3629: no overlongs, surrogates or values past U+10FFFF), one
 * instance per storage width. `cap` is the number of non-continuation bytes in
 * [s, e). Every character written consumes exactly one such byte, so at most `cap`
 * are written whatever the input is; and the caller chose the width from the
 * largest byte, which bounds the largest character. */
#define DEFINE_DECODER(NAME, TYPE)                                                     \
    static int NAME(TYPE *d, size_t cap, const uint8_t *s, const uint8_t *e)           \
    {                                                                                  \
        TYPE *const dend = d + cap;                                                    \
        while (s < e) {                                                                \
            const uint32_t b = *s;                                                     \
            if (b < 0x80) {                                                            \
                BR_CHECK(d < dend);                                                    \
                *d++ = (TYPE)b;                                                        \
                s++;                                                                   \
            }                                                                          \
            else if (b < 0xe0) {                                                       \
                if (b < 0xc2 || e - s < 2 || (s[1] & 0xc0) != 0x80) {                  \
                    return -1;                                                         \
                }                                                                      \
                BR_CHECK(d < dend);                                                    \
                *d++ = (TYPE)((b & 0x1f) << 6 | (s[1] & 0x3fu));                       \
                s += 2;                                                                \
            }                                                                          \
            else if (b < 0xf0) {                                                       \
                if (e - s < 3 || (s[1] & 0xc0) != 0x80 || (s[2] & 0xc0) != 0x80) {     \
                    return -1;                                                         \
                }                                                                      \
                uint32_t cp = (b & 0xf) << 12 | (s[1] & 0x3fu) << 6 | (s[2] & 0x3fu);  \
                if (cp < 0x800 || (cp & 0xf800) == 0xd800) {                           \
                    return -1;                                                         \
                }                                                                      \
                BR_CHECK(d < dend);                                                    \
                *d++ = (TYPE)cp;                                                       \
                s += 3;                                                                \
            }                                                                          \
            else {                                                                     \
                if (b > 0xf4 || e - s < 4 || (s[1] & 0xc0) != 0x80 ||                  \
                    (s[2] & 0xc0) != 0x80 || (s[3] & 0xc0) != 0x80) {                  \
                    return -1;                                                         \
                }                                                                      \
                uint32_t cp = (b & 7) << 18 | (s[1] & 0x3fu) << 12 |                   \
                              (s[2] & 0x3fu) << 6 | (s[3] & 0x3fu);                    \
                if (cp < 0x10000 || cp > 0x10ffff) {                                   \
                    return -1;                                                         \
                }                                                                      \
                BR_CHECK(d < dend);                                                    \
                *d++ = (TYPE)cp;                                                       \
                s += 4;                                                                \
            }                                                                          \
        }                                                                              \
        (void)dend;                                                                    \
        return 0;                                                                      \
    }

DEFINE_DECODER(decode_ucs1, uint8_t)
DEFINE_DECODER(decode_ucs2, uint16_t)
DEFINE_DECODER(decode_ucs4, uint32_t)

static int scalar(void *d, int width, size_t cap, const uint8_t *s, const uint8_t *e)
{
    return width == 1 ? decode_ucs1(d, cap, s, e) : width == 2 ? decode_ucs2(d, cap, s, e) : decode_ucs4(d, cap, s, e);
}

#if BR_NEON
#define TARGET
typedef uint8x16_t vec;
#define SPLAT(b) vdupq_n_u8(b)
#define AND(a, b) vandq_u8(a, b)
#define OR(a, b) vorrq_u8(a, b)
#define XOR(a, b) veorq_u8(a, b)
#define EQ_V(a, b) vceqq_u8(a, b)
#define STORE(p, a) vst1q_u8(p, a)
#define EQ(a, b) EQ_V(a, SPLAT(b))
#define GE(a, b) vcgeq_u8(a, SPLAT(b))
#define SHL(a, n) vshlq_n_u8(a, n)
#define SHR(a, n) vshrq_n_u8(a, n)
#define SELECT(m, a, b) vbslq_u8(m, a, b)
#define AFTER(a, b, n) vextq_u8(a, b, n)          /* n bytes further on in a, then b */
#define UPPER(a) vcombine_u8(vget_high_u8(a), vget_high_u8(a))
#define LOAD(p) vld1q_u8(p)
#define PAIR(lo, hi) vreinterpretq_u8_u64(vcombine_u64(vcreate_u64(lo), vcreate_u64(hi)))
#define BYTES(u32) vreinterpretq_u8_u32(vdupq_n_u32(u32))
BR_INLINE int all(vec m) { return vminvq_u8(m) == 0xff; }
BR_INLINE int any(vec v) { return vmaxvq_u8(v) != 0; }
BR_INLINE unsigned bits(vec m)
{
    const uint8x16_t bit = vreinterpretq_u8_u64(vdupq_n_u64(0x8040201008040201ULL));
    uint8x16_t v = vandq_u8(m, bit);
    v = vpaddq_u8(v, v);
    v = vpaddq_u8(v, v);
    v = vpaddq_u8(v, v);
    return vgetq_lane_u16(vreinterpretq_u16_u8(v), 0);
}
#elif BR_SSE
#define TARGET __attribute__((target("ssse3,popcnt")))   /* checked at import: braced needs x86-64-v2 */
#include <tmmintrin.h>
typedef __m128i vec;
#define SPLAT(b) _mm_set1_epi8((char)(b))
#define AND(a, b) _mm_and_si128(a, b)
#define OR(a, b) _mm_or_si128(a, b)
#define XOR(a, b) _mm_xor_si128(a, b)
#define EQ_V(a, b) _mm_cmpeq_epi8(a, b)
#define STORE(p, a) _mm_storeu_si128((__m128i *)(p), a)
#define EQ(a, b) EQ_V(a, SPLAT(b))
#define GE(a, b) _mm_cmpeq_epi8(_mm_max_epu8(a, SPLAT(b)), a)
#define SHL(a, n) _mm_and_si128(_mm_slli_epi16(a, n), SPLAT(0xff << (n)))
#define SHR(a, n) _mm_and_si128(_mm_srli_epi16(a, n), SPLAT(0xff >> (n)))
#define SELECT(m, a, b) _mm_or_si128(_mm_and_si128(m, a), _mm_andnot_si128(m, b))
#define AFTER(a, b, n) _mm_alignr_epi8(b, a, n)
#define UPPER(a) _mm_unpackhi_epi64(a, a)
#define LOAD(p) _mm_loadu_si128((const __m128i *)(p))
#define PAIR(lo, hi) _mm_set_epi64x((long long)(hi), (long long)(lo))
#define BYTES(u32) _mm_set1_epi32((int)(u32))
BR_INLINE TARGET int all(vec m) { return _mm_movemask_epi8(m) == 0xffff; }
BR_INLINE TARGET int any(vec v) { return _mm_movemask_epi8(_mm_cmpeq_epi8(v, _mm_setzero_si128())) != 0xffff; }
BR_INLINE TARGET unsigned bits(vec m) { return (unsigned)_mm_movemask_epi8(m); }
#endif

#if BR_SIMD
/* For each set of 8 bytes, one bit for each: the indices of its members in ascending order, one in each byte. */
#define S0(a) a, (a) << 8 | 0
#define S1(a) S0(a), S0((a) << 8 | 1)
#define S2(a) S1(a), S1((a) << 8 | 2)
#define S3(a) S2(a), S2((a) << 8 | 3)
#define S4(a) S3(a), S3((a) << 8 | 4)
#define S5(a) S4(a), S4((a) << 8 | 5)
#define S6(a) S5(a), S5((a) << 8 | 6)
#define S7(a) S6(a), S6((a) << 8 | 7)
static const uint64_t members[256] = {S7(0ULL)};
#define N1(a) a, a + 1, a + 1, a + 2
#define N2(a) N1(a), N1(a + 1), N1(a + 1), N1(a + 2)
#define N3(a) N2(a), N2(a + 1), N2(a + 1), N2(a + 2)
static const uint8_t number[256] = {N3(0), N3(1), N3(1), N3(2)};

/* 8 characters of the BMP, 16 bits each */
BR_INLINE TARGET void store_bmp(uint8_t *d, int width, vec cp)
{
#if BR_NEON
    if (width == 1) {
        vst1_u8(d, vmovn_u16(vreinterpretq_u16_u8(cp)));
    }
    else if (width == 2) {
        vst1q_u8(d, cp);
    }
    else {
        vst1q_u8(d, vreinterpretq_u8_u32(vmovl_u16(vget_low_u16(vreinterpretq_u16_u8(cp)))));
        vst1q_u8(d + 16, vreinterpretq_u8_u32(vmovl_u16(vget_high_u16(vreinterpretq_u16_u8(cp)))));
    }
#else
    if (width == 1) {
        _mm_storel_epi64((__m128i *)d, _mm_packus_epi16(cp, cp));
    }
    else if (width == 2) {
        _mm_storeu_si128((__m128i *)d, cp);
    }
    else {
        _mm_storeu_si128((__m128i *)d, _mm_unpacklo_epi16(cp, _mm_setzero_si128()));
        _mm_storeu_si128((__m128i *)(d + 16), _mm_unpackhi_epi16(cp, _mm_setzero_si128()));
    }
#endif
}

BR_INLINE TARGET uint8_t *run2(uint8_t *d, const uint8_t *dend, int width, const uint8_t **ps, const uint8_t *e)
{
    const vec zero = SPLAT(0), first = BYTES(0x00ff00ff);
    const uint8_t *s = *ps;
    for (; e - s >= 16 && dend - d >= 8 * width; s += 16, d += 8 * width) {
        const vec v = LOAD(s);
        const vec ok = AND(EQ_V(AND(v, BYTES(0xc0e0c0e0)), BYTES(0x80c080c0)), OR(GE(v, 0xc2), GE(BYTES(0xff00ff00), 1)));
        if (!all(ok)) {
            break;
        }
        const vec lo = OR(AND(AFTER(v, zero, 1), SPLAT(0x3f)), SHL(v, 6)), hi = AND(SHR(v, 2), SPLAT(7));
        store_bmp(d, width, SELECT(first, lo, AFTER(zero, hi, 15)));
    }
    *ps = s;
    return d;
}

BR_INLINE TARGET uint8_t *run4(uint8_t *d, const uint8_t *dend, const uint8_t **ps, const uint8_t *e)
{
    const vec zero = SPLAT(0), first = BYTES(0xff);
    const uint8_t *s = *ps;
    for (; e - s >= 16 && dend - d >= 16; s += 16, d += 16) {
        const vec v = LOAD(s), n1 = AFTER(v, zero, 1), n2 = AFTER(v, zero, 2), n3 = AFTER(v, zero, 3);
        const vec top = AND(first, OR(AND(SHL(v, 2), SPLAT(0x1c)), AND(SHR(n1, 4), SPLAT(3))));
        const vec ok = AND(EQ_V(AND(v, BYTES(0xc0c0c0f8)), BYTES(0x808080f0)),
                           OR(GE(BYTES(0xffffff00), 1), AND(GE(top, 1), EQ_V(GE(top, 0x11), zero))));
        if (!all(ok)) {
            break;
        }
        const vec lo = AND(first, OR(AND(n3, SPLAT(0x3f)), SHL(n2, 6)));
        const vec hi = AND(first, OR(SHL(n1, 4), AND(SHR(n2, 2), SPLAT(0xf))));
        STORE(d, OR(lo, OR(AFTER(zero, hi, 15), AFTER(zero, top, 14))));
    }
    *ps = s;
    return d;
}

/* Runs of characters of the same length, 8 at a time: *s is at the start of a character and behind the last one
 * that was written afterwards. A block that is not entirely valid and of that length is left to the caller. */
BR_INLINE TARGET uint8_t *run3(uint8_t *d, const uint8_t *dend, int width, const uint8_t **ps, const uint8_t *e)
{
    const uint8_t *s = *ps;
#if BR_NEON
    while (e - s >= 24 && dend - d >= 8 * width) {
        const uint8x8x3_t v = vld3_u8(s);
        const uint8x8_t lo = vorr_u8(vand_u8(v.val[2], vdup_n_u8(0x3f)), vshl_n_u8(v.val[1], 6));
        const uint8x8_t hi = vsli_n_u8(vand_u8(vshr_n_u8(v.val[1], 2), vdup_n_u8(0xf)), v.val[0], 4);
        const uint8x8_t block = vand_u8(hi, vdup_n_u8(0xf8));
        uint8x8_t ok = vceq_u8(vand_u8(v.val[0], vdup_n_u8(0xf0)), vdup_n_u8(0xe0));
        ok = vand_u8(ok, vclt_s8(vreinterpret_s8_u8(vmax_u8(v.val[1], v.val[2])), vdup_n_s8(-64)));
        ok = vand_u8(ok, vclt_s8(vreinterpret_s8_u8(vmin_u8(v.val[1], v.val[2])), vdup_n_s8(-64)));
        ok = vbic_u8(ok, vorr_u8(vceqz_u8(block), vceq_u8(block, vdup_n_u8(0xd8))));
        if (vget_lane_u64(vreinterpret_u64_u8(ok), 0) != UINT64_MAX) {
            break;
        }
        store_bmp(d, width, vzip1q_u8(vcombine_u8(lo, lo), vcombine_u8(hi, hi)));
        d += 8 * width;
        s += 24;
    }
#else
    for (; e - s >= 28 && dend - d >= 8 * width; s += 24, d += 8 * width) {
        /* the three bytes of each character, last one first, in 32 bits */
        const __m128i order = _mm_setr_epi8(2, 1, 0, -1, 5, 4, 3, -1, 8, 7, 6, -1, 11, 10, 9, -1);
        const __m128i a = _mm_shuffle_epi8(LOAD(s), order), b = _mm_shuffle_epi8(LOAD(s + 12), order);
        const __m128i mask = BYTES(0xfff0c0c0), want = BYTES(0x00e08080);
        /* the last two bytes and the first one, in 16 bits each */
        const __m128i l = _mm_packs_epi32(_mm_srai_epi32(_mm_slli_epi32(a, 16), 16), _mm_srai_epi32(_mm_slli_epi32(b, 16), 16));
        const __m128i first = _mm_packs_epi32(_mm_srli_epi32(a, 16), _mm_srli_epi32(b, 16));
        const __m128i cp = _mm_or_si128(_mm_slli_epi16(first, 12),
            _mm_or_si128(_mm_srli_epi16(_mm_and_si128(l, _mm_set1_epi16(0x3f00)), 2), _mm_and_si128(l, _mm_set1_epi16(0x3f))));
        const __m128i block = _mm_and_si128(cp, _mm_set1_epi16((short)0xf800));
        const __m128i bad = _mm_or_si128(_mm_cmpeq_epi16(block, _mm_setzero_si128()), _mm_cmpeq_epi16(block, _mm_set1_epi16((short)0xd800)));
        const __m128i ok = _mm_and_si128(_mm_cmpeq_epi8(_mm_and_si128(a, mask), want), _mm_cmpeq_epi8(_mm_and_si128(b, mask), want));
        if (!all(_mm_andnot_si128(bad, ok))) {
            break;
        }
        store_bmp(d, width, cp);
    }
#endif
    *ps = s;
    return d;
}

/* s[0..n) for n < 16, then zeros; reads nothing outside the range. */
BR_INLINE TARGET vec load_partial(const uint8_t *s, size_t n)
{
    uint64_t lo = 0, hi = 0;
    if (n >= 8) {
        lo = br_load64(s);
        hi = n == 8 ? 0 : br_load64(s + n - 8) >> (8 * (16 - n));
    }
    else if (n >= 4) {
        lo = br_load32(s) | (uint64_t)br_load32(s + n - 4) << (8 * (n - 4));
    }
    else if (n != 0) {
        lo = s[0] | (uint64_t)s[n >> 1] << (8 * (n >> 1)) | (uint64_t)s[n - 1] << (8 * (n - 1));
    }
    return PAIR(lo, hi);
}

BR_INLINE void copy_small(uint8_t *d, const uint8_t *s, size_t n)
{
    if (n >= 32) {
        memcpy(d, s, 32);
        memcpy(d + n - 32, s + n - 32, 32);
    }
    else if (n >= 16) {
        memcpy(d, s, 16);
        memcpy(d + n - 16, s + n - 16, 16);
    }
    else if (n >= 8) {
        memcpy(d, s, 8);
        memcpy(d + n - 8, s + n - 8, 8);
    }
    else if (n >= 4) {
        memcpy(d, s, 4);
        memcpy(d + n - 4, s + n - 4, 4);
    }
    else {
        for (size_t i = 0; i < n; i++) {
            d[i] = s[i];
        }
    }
}

/* Writes 8 characters of which the first ones are the members of `set`; the rest is overwritten later. The bytes
 * of the characters are in lo, hi and top, all in the lower 8 lanes. */
BR_INLINE TARGET void store8(uint8_t *d, int width, vec lo, vec hi, vec top, unsigned set)
{
#if BR_NEON
    const uint8x8_t index = vcreate_u8(members[set]);
    const uint8x8_t l = vtbl1_u8(vget_low_u8(lo), index);
    if (width == 1) {
        vst1_u8(d, l);
        return;
    }
    const uint8x16_t lh = vzip1q_u8(vcombine_u8(l, l), vcombine_u8(vtbl1_u8(vget_low_u8(hi), index), l));
    if (width == 2) {
        vst1q_u8(d, lh);
        return;
    }
    const uint16x8_t t = vmovl_u8(vtbl1_u8(vget_low_u8(top), index));
    vst1q_u8(d, vreinterpretq_u8_u16(vzip1q_u16(vreinterpretq_u16_u8(lh), t)));
    vst1q_u8(d + 16, vreinterpretq_u8_u16(vzip2q_u16(vreinterpretq_u16_u8(lh), t)));
#else
    const __m128i index = _mm_loadl_epi64((const __m128i *)&members[set]);
    lo = _mm_shuffle_epi8(lo, index);
    if (width == 1) {
        _mm_storel_epi64((__m128i *)d, lo);
        return;
    }
    const __m128i lh = _mm_unpacklo_epi8(lo, _mm_shuffle_epi8(hi, index));
    if (width == 2) {
        _mm_storeu_si128((__m128i *)d, lh);
        return;
    }
    const __m128i t = _mm_unpacklo_epi8(_mm_shuffle_epi8(top, index), _mm_setzero_si128());
    _mm_storeu_si128((__m128i *)d, _mm_unpacklo_epi16(lh, t));
    _mm_storeu_si128((__m128i *)(d + 16), _mm_unpackhi_epi16(lh, t));
#endif
}

/* `longest`: bytes of the longest character that can occur, 2 to 4. It and `width` are constants in each caller. */
BR_INLINE TARGET int decode(uint8_t *d, int width, int longest, size_t cap, const uint8_t *s, size_t n)
{
    const vec zero = SPLAT(0);
    uint8_t *const dend = d + cap * (size_t)width;
    vec before = zero, error = zero;
    vec here = n >= 16 ? LOAD(s) : load_partial(s, n);
    for (;;) {
        const vec next = n >= 32 ? LOAD(s + 16) : n > 16 ? load_partial(s + 16, n - 16) : zero;
        const vec starts2 = GE(here, 0xc0);     /* and longer ones */
        const vec n1 = AFTER(here, next, 1);
        vec inside = GE(AFTER(before, here, 15), 0xc0);     /* the bytes that have to be continuation bytes */
        vec lo, hi = zero, top = zero;
        error = OR(error, AND(starts2, XOR(GE(here, 0xc2), SPLAT(0xff))));                  /* U+0000..U+007F */
        if (width == 1) {
            lo = SELECT(starts2, OR(n1, SHL(AND(here, SPLAT(1)), 6)), here);
        }
        else {
            lo = SELECT(starts2, OR(AND(n1, SPLAT(0x3f)), SHL(here, 6)), here);
            hi = AND(starts2, AND(SHR(here, 2), SPLAT(7)));
        }
        if (longest >= 3) {
            const vec starts3 = GE(here, 0xe0), n2 = AFTER(here, next, 2);
            const vec h = OR(SHL(here, 4), AND(SHR(n1, 2), SPLAT(0xf)));
            lo = SELECT(starts3, OR(AND(n2, SPLAT(0x3f)), SHL(n1, 6)), lo);
            hi = SELECT(starts3, h, hi);
            inside = OR(inside, GE(AFTER(before, here, 14), 0xe0));
            /* below U+0800, and surrogates */
            vec wrong = AND(starts3, OR(EQ(AND(h, SPLAT(0xf8)), 0), EQ(AND(h, SPLAT(0xf8)), 0xd8)));
            if (longest == 4) {
                const vec starts4 = GE(here, 0xf0), n3 = AFTER(here, next, 3);
                top = AND(starts4, OR(AND(SHL(here, 2), SPLAT(0x1c)), AND(SHR(n1, 4), SPLAT(3))));
                lo = SELECT(starts4, OR(AND(n3, SPLAT(0x3f)), SHL(n2, 6)), lo);
                hi = SELECT(starts4, OR(SHL(n1, 4), AND(SHR(n2, 2), SPLAT(0xf))), hi);
                inside = OR(inside, GE(AFTER(before, here, 13), 0xf0));
                /* below U+10000 or above U+10FFFF; the caller has excluded bytes above 0xf4 */
                wrong = SELECT(starts4, OR(EQ(top, 0), GE(top, 0x11)), wrong);
            }
            error = OR(error, wrong);
        }
        const vec more = EQ(AND(here, SPLAT(0xc0)), 0x80);
        error = OR(error, XOR(more, inside));
        const unsigned set = ~bits(more) & (n >= 16 ? 0xffffu : (1u << n) - 1);
        if (longest == 3 && (set == 0x9249 || set == 0x2492 || set == 0x4924)) {
            /* 16 bytes of three-byte characters: probably more of them follow. The bytes before the first one belong
             * to one that is written and have been checked above. */
            const uint8_t *t = s + __builtin_ctz(set), *const from = t;
            d = run3(d, dend, width, &t, s + n);
            if (t != from) {
                n -= (size_t)(t - s);
                s = t;
                before = zero;
                here = n >= 16 ? LOAD(s) : load_partial(s, n);
                continue;
            }
        }
        const unsigned low = set & 0xff, high = set >> 8;
        const size_t first = (size_t)width * number[low], size = first + (size_t)width * number[high];
        uint8_t last[64];
        const int room = dend - d >= 16 * width;
        uint8_t *const to = BR_LIKELY(room) ? d : last;
        store8(to, width, lo, hi, top, low);
        store8(to + first, width, UPPER(lo), UPPER(hi), UPPER(top), high);
        if (BR_UNLIKELY(!room)) {
            BR_CHECK((size_t)(dend - d) >= size);
            copy_small(d, last, size);
        }
        d += size;
        if (n < 16) {       /* the zeros after the text have shown whether the last character is complete */
            return any(error) ? -1 : 0;
        }
        s += 16;
        n -= 16;
        before = here;
        here = next;
    }
}

/* One function for each, so that short strings do not pay for the registers of the longest one. */
#define DEFINE(name, width, longest)                                                                   \
    static BR_NOINLINE TARGET int name(uint8_t *d, size_t cap, const uint8_t *s, size_t n)              \
    {                                                                                                  \
        return decode(d, width, longest, cap, s, n);                                                   \
    }
DEFINE(decode_latin1, 1, 2)
DEFINE(decode_2bytes, 2, 2)
DEFINE(decode_bmp, 2, 3)
DEFINE(decode_all, 4, 4)

static BR_NOINLINE TARGET uint8_t *only2(uint8_t *d, const uint8_t *dend, int width, const uint8_t **ps, const uint8_t *e)
{
    return width == 1 ? run2(d, dend, 1, ps, e) : width == 2 ? run2(d, dend, 2, ps, e) : run2(d, dend, 4, ps, e);
}

static BR_NOINLINE TARGET uint8_t *only3(uint8_t *d, const uint8_t *dend, int width, const uint8_t **ps, const uint8_t *e)
{
    return width == 2 ? run3(d, dend, 2, ps, e) : width == 4 ? run3(d, dend, 4, ps, e) : d;
}

static BR_NOINLINE TARGET uint8_t *only4(uint8_t *d, const uint8_t *dend, const uint8_t **ps, const uint8_t *e)
{
    return run4(d, dend, ps, e);
}

int br_decode_utf8(void *out, int width, size_t cap, const uint8_t *s, size_t n, uint8_t max)
{
    uint8_t *d = out;
    const uint8_t *const e = s + n;
    if (max > 0xf4) {
        return -1;
    }
    /* Text of characters of one length, as far as the numbers tell. What is left goes through the general code. */
    if (n == 2 * cap) {
        d = only2(d, d + cap * (size_t)width, width, &s, e);
    }
    else if (n == 3 * cap) {
        d = only3(d, d + cap * (size_t)width, width, &s, e);
    }
    else if (n == 4 * cap && width == 4) {
        d = only4(d, d + cap * 4, &s, e);
    }
    cap -= (size_t)(d - (uint8_t *)out) / (size_t)width;
    n = (size_t)(e - s);
    if (n <= 12) {      /* faster than setting up the general code */
        return scalar(d, width, cap, s, e);
    }
    return width == 1 ? decode_latin1(d, cap, s, n)
         : max < 0xe0 ? decode_2bytes(d, cap, s, n)
         : width == 2 ? decode_bmp(d, cap, s, n)
         : decode_all(d, cap, s, n);
}
#else
int br_decode_utf8(void *d, int width, size_t cap, const uint8_t *s, size_t n, uint8_t max)
{
    (void)max;
    return scalar(d, width, cap, s, s + n);
}
#endif
