/* braced transcoding of PEP 393 strings without a cached UTF-8 form: UCS1/UCS2/UCS4 units to
 * escaped UTF-8 in one pass. Each function reads only [s, s+n) units and writes only
 * [p, p + BR_ESCAPE_BOUND(n)): escapes take 6 bytes, UTF-8 at most 4.
 * br_encode_ucs2/4 return NULL if they meet a surrogate (no exception set). */
#ifndef BR_STR_ENCODE_H
#define BR_STR_ENCODE_H

#include "str_escape.h"

BR_INLINE uint8_t *br_put_utf8_2(uint8_t *p, uint32_t c)
{
    p[0] = (uint8_t)(0xc0 | c >> 6);
    p[1] = (uint8_t)(0x80 | (c & 0x3f));
    return p + 2;
}
BR_INLINE uint8_t *br_put_utf8_3(uint8_t *p, uint32_t c)
{
    p[0] = (uint8_t)(0xe0 | c >> 12);
    p[1] = (uint8_t)(0x80 | (c >> 6 & 0x3f));
    p[2] = (uint8_t)(0x80 | (c & 0x3f));
    return p + 3;
}
BR_INLINE uint8_t *br_put_utf8_4(uint8_t *p, uint32_t c)
{
    p[0] = (uint8_t)(0xf0 | c >> 18);
    p[1] = (uint8_t)(0x80 | (c >> 12 & 0x3f));
    p[2] = (uint8_t)(0x80 | (c >> 6 & 0x3f));
    p[3] = (uint8_t)(0x80 | (c & 0x3f));
    return p + 4;
}
BR_INLINE uint8_t *br_put_ascii(uint8_t *p, uint32_t c)
{
    if (BR_UNLIKELY(br_needs_escape(c))) {
        return br_put_escape(p, c);
    }
    *p = (uint8_t)c;
    return p + 1;
}

/* One BMP code point; writes at most 8 bytes. Text mixes 1-, 2- and 3-byte characters in no
 * predictable order, so the length is selected without branching. */
BR_INLINE uint8_t *br_encode_bmp_unit(uint8_t *p, uint32_t c)
{
    if (BR_UNLIKELY(br_needs_escape(c))) {
        return br_put_escape(p, c);
    }
    if (BR_UNLIKELY((c & 0xf800) == 0xd800)) {
        return NULL;
    }
    uint32_t t = 0x80 | (c & 0x3f);
    uint32_t m = 0x80 | (c >> 6 & 0x3f);
    uint32_t b0 = c < 0x80 ? c : c < 0x800 ? (0xc0 | c >> 6) : (0xe0 | c >> 12);
    uint32_t b1 = c < 0x800 ? t : m;
    p[0] = (uint8_t)b0;
    p[1] = (uint8_t)b1;
    p[2] = (uint8_t)t;
    return p + 1 + (c >= 0x80) + (c >= 0x800);
}

#if defined(BR_STR_NEON)
#include "str_encode_tables.h"

/* Lanes that must take the scalar path: characters to escape, and surrogates. */
BR_INLINE int br_any_special_u16(uint16x8_t v)
{
    uint16x8_t low = vcltq_u16(veorq_u16(v, vdupq_n_u16(2)), vdupq_n_u16(0x21));
    uint16x8_t sur = vceqq_u16(vandq_u16(v, vdupq_n_u16(0xf800)), vdupq_n_u16(0xd800));
    uint16x8_t m = vorrq_u16(vorrq_u16(low, vceqq_u16(v, vdupq_n_u16('\\'))), sur);
    return vmaxvq_u16(m) != 0;
}
BR_INLINE int br_any_special_u32(uint32x4_t v)
{
    uint32x4_t low = vcltq_u32(veorq_u32(v, vdupq_n_u32(2)), vdupq_n_u32(0x21));
    uint32x4_t sur = vceqq_u32(vandq_u32(v, vdupq_n_u32(0xfffff800)), vdupq_n_u32(0xd800));
    uint32x4_t m = vorrq_u32(vorrq_u32(low, vceqq_u32(v, vdupq_n_u32('\\'))), sur);
    return vmaxvq_u32(m) != 0;
}

/* 8 code points < 0x800, none special. Writes 16 bytes. */
BR_INLINE uint8_t *br_pack_u16(uint8_t *p, uint16x8_t v)
{
    static const uint16_t bit[8] = {1, 2, 4, 8, 16, 32, 64, 128};
    uint16x8_t two = vcgeq_u16(v, vdupq_n_u16(0x80));
    uint16x8_t enc = vorrq_u16(vshrq_n_u16(v, 6),
                               vshlq_n_u16(vandq_u16(v, vdupq_n_u16(0x3f)), 8));
    enc = vbslq_u16(two, vorrq_u16(enc, vdupq_n_u16(0x80c0)), v);
    unsigned k = vaddvq_u16(vandq_u16(two, vld1q_u16(bit)));
    vst1q_u8(p, vqtbl1q_u8(vreinterpretq_u8_u16(enc), vld1q_u8(br_pack2[k])));
    return p + br_pack2_len[k];
}

/* 4 code points of any width, none special. Writes 16 bytes. */
BR_INLINE uint8_t *br_pack_u32(uint8_t *p, uint32x4_t v)
{
    static const int32_t pos[4] = {0, 2, 4, 6};
    const uint32x4_t six = vdupq_n_u32(0x3f);
    uint32x4_t ge2 = vcgeq_u32(v, vdupq_n_u32(0x80));
    uint32x4_t ge3 = vcgeq_u32(v, vdupq_n_u32(0x800));
    uint32x4_t ge4 = vcgeq_u32(v, vdupq_n_u32(0x10000));
    /* the 4-byte form, first byte lowest */
    uint32x4_t x = vorrq_u32(
        vorrq_u32(vshrq_n_u32(v, 18), vshlq_n_u32(vandq_u32(vshrq_n_u32(v, 12), six), 8)),
        vorrq_u32(vshlq_n_u32(vandq_u32(vshrq_n_u32(v, 6), six), 16),
                  vshlq_n_u32(v, 24)));
    uint32x4_t enc = vorrq_u32(vandq_u32(x, vdupq_n_u32(0x3fffffff)), vdupq_n_u32(0x808080f0));
    /* shorter forms use the last bytes, whose first one needs its lead marker */
    enc = vbslq_u32(ge4, enc, vorrq_u32(enc, vdupq_n_u32(0x00006000)));
    enc = vbslq_u32(vbicq_u32(ge2, ge3), vorrq_u32(enc, vdupq_n_u32(0x00400000)), enc);
    enc = vbslq_u32(ge2, enc, vshlq_n_u32(v, 24));
    uint32x4_t len = vsubq_u32(vdupq_n_u32(0), vaddq_u32(vaddq_u32(ge2, ge3), ge4));
    unsigned k = vaddvq_u32(vshlq_u32(len, vld1q_s32(pos)));
    vst1q_u8(p, vqtbl1q_u8(vreinterpretq_u8_u32(enc), vld1q_u8(br_pack4[k])));
    return p + br_pack4_len[k];
}

/* 8 BMP units, none special. Writes less than 8 bytes past the returned position. */
BR_INLINE uint8_t *br_encode8_u16(uint8_t *p, uint16x8_t v)
{
    if (vmaxvq_u16(v) < 0x800) {
        return br_pack_u16(p, v);
    }
    if (vminvq_u16(v) >= 0x800) {
        uint8x8x3_t o;
        o.val[0] = vorr_u8(vmovn_u16(vshrq_n_u16(v, 12)), vdup_n_u8(0xe0));
        o.val[1] = vorr_u8(vand_u8(vshrn_n_u16(v, 6), vdup_n_u8(0x3f)), vdup_n_u8(0x80));
        o.val[2] = vorr_u8(vand_u8(vmovn_u16(v), vdup_n_u8(0x3f)), vdup_n_u8(0x80));
        vst3_u8(p, o);
        return p + 24;
    }
    p = br_pack_u32(p, vmovl_u16(vget_low_u16(v)));
    return br_pack_u32(p, vmovl_high_u16(v));
}
#endif

/* The encoders handle a tail shorter than a vector by loading the last full vector of the string
 * and moving the remaining units to the front; the lanes behind them are filled with 'a', whose
 * one byte each is then taken back off the output position. */

static uint8_t *br_encode_ucs1(uint8_t *p, const Py_UCS1 *s, size_t n)
{
    size_t i = 0;
#if defined(BR_STR_NEON)
    while (n >= 16 && i < n) {
        uint8x16_t v;
        size_t fill = 0;
        if (n - i >= 16) {
            v = vld1q_u8(s + i);
        } else {
            uint8x16_t idx;
            fill = 16 - (n - i);
            idx = vld1q_u8(br_shift + fill);
            v = vqtbx1q_u8(vdupq_n_u8('a'), vld1q_u8(s + n - 16), idx);
        }
        if (BR_UNLIKELY(br_mask16(br_dirty16(v)) != 0)) {
            for (size_t end = i + 16 - fill; i < end; i++) {
                p = s[i] < 0x80 ? br_put_ascii(p, s[i]) : br_put_utf8_2(p, s[i]);
            }
            continue;
        }
        if (vmaxvq_u8(v) < 0x80) {
            vst1q_u8(p, v);
            p += 16;
        } else {
            p = br_pack_u16(p, vmovl_u8(vget_low_u8(v)));
            p = br_pack_u16(p, vmovl_high_u8(v));
        }
        p -= fill;
        i += 16 - fill;
    }
#endif
    for (; i < n; i++) {
        p = s[i] < 0x80 ? br_put_ascii(p, s[i]) : br_put_utf8_2(p, s[i]);
    }
    return p;
}

static uint8_t *br_encode_ucs2(uint8_t *p, const Py_UCS2 *s, size_t n)
{
    size_t i = 0;
#if defined(BR_STR_NEON)
    while (n >= 8 && i < n) {
        uint16x8_t v;
        size_t fill = 0;
        if (n - i >= 8) {
            v = vld1q_u16(s + i);
        } else {
            uint8x16_t idx;
            fill = 8 - (n - i);
            idx = vld1q_u8(br_shift + 2 * fill);
            v = vreinterpretq_u16_u8(vqtbx1q_u8(vreinterpretq_u8_u16(vdupq_n_u16('a')),
                                                vreinterpretq_u8_u16(vld1q_u16(s + n - 8)), idx));
        }
        if (BR_UNLIKELY(br_any_special_u16(v))) {
            for (size_t end = i + 8 - fill; i < end; i++) {
                p = br_encode_bmp_unit(p, s[i]);
                if (BR_UNLIKELY(p == NULL)) {
                    return NULL;
                }
            }
            continue;
        }
        p = br_encode8_u16(p, v) - fill;
        i += 8 - fill;
    }
#endif
    for (; i < n; i++) {
        p = br_encode_bmp_unit(p, s[i]);
        if (BR_UNLIKELY(p == NULL)) {
            return NULL;
        }
    }
    return p;
}

static uint8_t *br_encode_ucs4(uint8_t *p, const Py_UCS4 *s, size_t n)
{
    size_t i = 0;
#if defined(BR_STR_NEON)
    for (; n - i >= 4; i += 4) {
        uint32x4_t v = vld1q_u32(s + i);
        if (BR_LIKELY(!br_any_special_u32(v))) {
            p = br_pack_u32(p, v);
            continue;
        }
        for (size_t j = i; j < i + 4; j++) {
            p = s[j] < 0x10000 ? br_encode_bmp_unit(p, s[j]) : br_put_utf8_4(p, s[j]);
            if (BR_UNLIKELY(p == NULL)) {
                return NULL;
            }
        }
    }
#endif
    for (; i < n; i++) {
        p = s[i] < 0x10000 ? br_encode_bmp_unit(p, s[i]) : br_put_utf8_4(p, s[i]);
        if (BR_UNLIKELY(p == NULL)) {
            return NULL;
        }
    }
    return p;
}

#endif
