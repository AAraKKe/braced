/* braced loads: UTF-8 to the characters of a str (see text.h).
 *
 * The vector code treats every one of 16 bytes as if a character ended there and computes that character from
 * the byte and the up to three before it. Then it keeps the results of the bytes that do end a character. No
 * branch depends on the text before its end, so a mix of scripts, spaces and punctuation costs the same as a single
 * script. */
#include "text.h"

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
#define CONTINUES(a) vcltq_s8(vreinterpretq_s8_u8(a), vdupq_n_s8(-64))   /* 0x80 to 0xbf */
#define ABOVE(a, b) GE(a, b)                      /* in bit 7: a >= b; the other bits mean nothing */
#define SHL(a, n) vshlq_n_u8(a, n)
#define SHR(a, n) vshrq_n_u8(a, n)
#define SELECT(m, a, b) vbslq_u8(m, a, b)
#define AFTER(a, b, n) vextq_u8(a, b, n)          /* n bytes further on in a, then b */
#define UPPER(a) vcombine_u8(vget_high_u8(a), vget_high_u8(a))
#define LOAD(p) vld1q_u8(p)
#define PAIR(lo, hi) vreinterpretq_u8_u64(vcombine_u64(vcreate_u64(lo), vcreate_u64(hi)))
#define BYTES(u32) vreinterpretq_u8_u32(vdupq_n_u32(u32))
#define LOW64(a) vgetq_lane_u64(vreinterpretq_u64_u8(a), 0)
#define HIGH64(a) vgetq_lane_u64(vreinterpretq_u64_u8(a), 1)
BR_INLINE int all(vec m) { return vminvq_u8(m) == 0xff; }
BR_INLINE int any(vec v) { return vmaxvq_u8(v) >= 0x80; }     /* bit 7 of any byte */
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
#define TARGET __attribute__((target("ssse3")))   /* checked at import: braced needs x86-64-v2 */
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
#define CONTINUES(a) _mm_cmpgt_epi8(_mm_set1_epi8(-64), a)
#define ABOVE(a, b) _mm_subs_epu8(a, SPLAT((b) - 0x80))
#define SHL(a, n) _mm_and_si128(_mm_slli_epi16(a, n), SPLAT(0xff << (n)))
#define SHR(a, n) _mm_and_si128(_mm_srli_epi16(a, n), SPLAT(0xff >> (n)))
#define SELECT(m, a, b) _mm_or_si128(_mm_and_si128(m, a), _mm_andnot_si128(m, b))
#define AFTER(a, b, n) _mm_alignr_epi8(b, a, n)
#define UPPER(a) _mm_unpackhi_epi64(a, a)
#define LOAD(p) _mm_loadu_si128((const __m128i *)(p))
#define PAIR(lo, hi) _mm_set_epi64x((long long)(hi), (long long)(lo))
#define BYTES(u32) _mm_set1_epi32((int)(u32))
#define LOW64(a) ((uint64_t)_mm_cvtsi128_si64(a))
#define HIGH64(a) LOW64(UPPER(a))
BR_INLINE TARGET int all(vec m) { return _mm_movemask_epi8(m) == 0xffff; }
BR_INLINE TARGET int any(vec v) { return _mm_movemask_epi8(v) != 0; }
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

/* run2, run3 and run4: runs of characters of 2, 3 and 4 bytes, 8 of them at a time, or 4 of the longest. *ps is at the
 * start of a character, and afterwards behind the last one that was written. A block that is not entirely valid and of
 * that length is left to the caller. */
BR_INLINE TARGET uint8_t *run2(uint8_t *d, const uint8_t *dend, int width, const uint8_t **ps, const uint8_t *e)
{
    const vec zero = SPLAT(0), first = BYTES(0x00ff00ff);
    const uint8_t *s = *ps;
    /* the last lead byte first: it tells most often that the block does not qualify */
    for (; e - s >= 16 && dend - d >= 8 * width && (s[14] & 0xe0) == 0xc0; s += 16, d += 8 * width) {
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

#if BR_SSE
BR_INLINE TARGET uint8_t *run3(uint8_t *d, const uint8_t *dend, int width, const uint8_t **ps, const uint8_t *e)
{
    const uint8_t *s = *ps;
    for (; e - s >= 28 && dend - d >= 8 * width && (s[21] & 0xf0) == 0xe0; s += 24, d += 8 * width) {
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
    *ps = s;
    return d;
}
#endif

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

/* The first n bytes of v, at most 16. */
BR_INLINE TARGET void store_part(uint8_t *d, vec v, size_t n)
{
    if (n >= 16) {
        STORE(d, v);
        return;
    }
    uint64_t rest = LOW64(v);
    if (n & 8) {
        memcpy(d, &rest, 8);
        d += 8;
        rest = HIGH64(v);
    }
    if (n & 4) {
        memcpy(d, &rest, 4);
        d += 4;
        rest >>= 32;
    }
    if (n & 2) {
        memcpy(d, &rest, 2);
        d += 2;
        rest >>= 16;
    }
    if (n & 1) {
        *d = (uint8_t)rest;
    }
}

/* Up to 8 characters: the members of `set`, one after the other, and then others. Their bytes are in lo, hi and top,
 * all in the lower 8 lanes. The second half of `out` is for 32-bit characters only. */
BR_INLINE TARGET void gather(vec out[2], int width, vec lo, vec hi, vec top, unsigned set)
{
#if BR_NEON
    const uint8x8_t index = vcreate_u8(members[set]);
    const uint8x8_t l = vtbl1_u8(vget_low_u8(lo), index);
    out[0] = vcombine_u8(l, l);
    if (width == 1) {
        return;
    }
    out[0] = vzip1q_u8(out[0], vcombine_u8(vtbl1_u8(vget_low_u8(hi), index), l));
    if (width == 4) {
        const uint16x8_t t = vmovl_u8(vtbl1_u8(vget_low_u8(top), index)), lh = vreinterpretq_u16_u8(out[0]);
        out[0] = vreinterpretq_u8_u16(vzip1q_u16(lh, t));
        out[1] = vreinterpretq_u8_u16(vzip2q_u16(lh, t));
    }
#else
    const __m128i index = _mm_loadl_epi64((const __m128i *)&members[set]);
    out[0] = _mm_shuffle_epi8(lo, index);
    if (width == 1) {
        return;
    }
    out[0] = _mm_unpacklo_epi8(out[0], _mm_shuffle_epi8(hi, index));
    if (width == 4) {
        const __m128i t = _mm_unpacklo_epi8(_mm_shuffle_epi8(top, index), _mm_setzero_si128());
        out[1] = _mm_unpackhi_epi16(out[0], t);
        out[0] = _mm_unpacklo_epi16(out[0], t);
    }
#endif
}

/* All 8 of them; those that are no members of the set are overwritten later. */
BR_INLINE TARGET void store_all(uint8_t *d, int width, const vec v[2])
{
    if (width == 1) {
        const uint64_t low = LOW64(v[0]);
        memcpy(d, &low, 8);
        return;
    }
    STORE(d, v[0]);
    if (width == 4) {
        STORE(d + 16, v[1]);
    }
}

/* The first n bytes. Not by way of a buffer on the stack: a load of bytes from more than one store has to wait. */
BR_INLINE TARGET void store_some(uint8_t *d, int width, const vec v[2], size_t n)
{
    if (width == 4 && n > 16) {
        STORE(d, v[0]);
        store_part(d + 16, v[1], n - 16);
        return;
    }
    store_part(d, v[0], n);
}

/* `longest`: bytes of the longest character that can occur, 2 to 4. It and `width` are constants in each caller. */
BR_INLINE TARGET int decode(uint8_t *d, int width, int longest, size_t cap, const uint8_t *s, size_t n)
{
    const vec zero = SPLAT(0);
    uint8_t *const dend = d + cap * (size_t)width;
    vec before = zero, error = zero;        /* error: bit 7 of each byte */
    for (;;) {
        const vec here = n >= 16 ? LOAD(s) : load_partial(s, n);
        const vec b1 = AFTER(before, here, 15);         /* the byte before each */
        const vec more = CONTINUES(here);
        const vec lo = XOR(here, AND(more, XOR(SHL(b1, 6), SPLAT(0x80))));
        vec hi = zero, top = zero, inside = ABOVE(b1, 0xc0);    /* bit 7: has to be a continuation byte */
        error = OR(error, EQ(AND(here, SPLAT(0xfe)), 0xc0));    /* U+0000..U+007F in two bytes */
        if (width != 1) {
            hi = AND(SHR(b1, 2), SPLAT(0xf));           /* 3 bits of a lead byte for two, 4 of a continuation byte */
        }
        if (longest >= 3) {
            const vec b2 = AFTER(before, here, 14);
            hi = OR(hi, AND(CONTINUES(b1), SHL(b2, 4)));
            inside = OR(inside, ABOVE(b2, 0xe0));
            /* below U+0800, and surrogates */
            const vec block = AND(hi, SPLAT(0xf8));
            vec third = ABOVE(b2, 0xe0);
            if (longest == 4) {
                const vec b3 = AFTER(before, here, 13), fourth = GE(b3, 0xf0);
                top = AND(fourth, OR(AND(SHL(b3, 2), SPLAT(0x1c)), AND(SHR(b2, 4), SPLAT(3))));
                inside = OR(inside, fourth);
                /* below U+10000 or above U+10FFFF; the caller has excluded bytes above 0xf4 */
                error = OR(error, AND(fourth, OR(EQ(top, 0), GE(top, 0x11))));
                third = EQ(AND(b2, SPLAT(0xf0)), 0xe0);
            }
            error = OR(error, AND(third, OR(EQ(block, 0), EQ(block, 0xd8))));
        }
        if (width != 1) {
            hi = AND(hi, more);
        }
        error = OR(error, XOR(more, inside));
        const unsigned next = n > 16 && (s[16] & 0xc0) == 0x80;
        const unsigned set = ~(bits(more) >> 1 | next << 15) & (n >= 16 ? 0xffffu : (1u << n) - 1);
        const unsigned low = set & 0xff, high = set >> 8;
        const size_t first = (size_t)width * number[low], size = first + (size_t)width * number[high];
        vec one[2], two[2];
        gather(one, width, lo, hi, top, low);
        gather(two, width, UPPER(lo), UPPER(hi), UPPER(top), high);
        if (BR_LIKELY(dend - d >= 16 * width)) {
            store_all(d, width, one);
            store_all(d + first, width, two);
        }
        else {
            if (size > (size_t)(dend - d)) {
                return -1;      /* a continuation byte without a character in front */
            }
            store_some(d, width, one, first);
            store_some(d + first, width, two, size - first);
        }
        d += size;
        if (n < 16) {       /* the zeros after the text have shown whether the last character is complete */
            return any(error) ? -1 : 0;
        }
        before = here;
#if BR_SSE
        if (longest == 3 && (set == 0x9249 || set == 0x2492 || set == 0x4924)) {
            /* 16 bytes of three-byte characters: probably more of them follow the last one that ends here. */
            const uint8_t *const from = s + 16 - (set == 0x2492 ? 2 : set == 0x4924), *t = from;
            d = run3(d, dend, width, &t, s + n);
            if (t != from) {
                n -= (size_t)(t - s);
                s = t;
                before = zero;
                continue;
            }
        }
#endif
        s += 16;
        n -= 16;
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

/* Text of characters of one length, as far as the numbers tell: runs of them, and the general code for what is left. */
static BR_NOINLINE TARGET int only2(uint8_t *d, int width, size_t cap, const uint8_t *s, size_t n)
{
    const uint8_t *const from = s, *const e = s + n;
    d = width == 1 ? run2(d, d + cap, 1, &s, e) : run2(d, d + 2 * cap, 2, &s, e);
    n -= (size_t)(s - from);
    cap -= (size_t)(s - from) / 2;
    return width == 1 ? decode_latin1(d, cap, s, n) : decode_2bytes(d, cap, s, n);
}

static BR_NOINLINE TARGET int only4(uint8_t *d, size_t cap, const uint8_t *s, size_t n)
{
    const uint8_t *const from = s;
    d = run4(d, d + 4 * cap, &s, s + n);
    n -= (size_t)(s - from);
    return n == 0 ? 0 : decode_all(d, cap - (size_t)(s - from) / 4, s, n);
}

int br_decode_text(void *d, size_t cap, const uint8_t *s, size_t n, uint8_t max)
{
    if (max > 0xf4) {
        return -1;
    }
    if (max >= 0xf0) {
        return only4(d, cap, s, n);
    }
    if (n == 2 * cap && max < 0xe0) {   /* not a longer one that is cut off, which the code for two bytes does not know */
        return only2(d, max < 0xc4 ? 1 : 2, cap, s, n);
    }
    if (max >= 0xe0) {
        return decode_bmp(d, cap, s, n);
    }
    return max < 0xc4 ? decode_latin1(d, cap, s, n) : decode_2bytes(d, cap, s, n);
}
#endif
