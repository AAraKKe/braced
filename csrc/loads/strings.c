/* braced loads: escapes, strict UTF-8 decoding, str construction (see strings.h). */
#include "strings.h"

#if BR_SSE
BR_NOINLINE const uint8_t *br_skip_plain_long(const uint8_t *s, const uint8_t *lim)
{
    while (BR_LIKELY(lim - s >= 64)) {
        const br_v16 a = br_special(br_vload(s)), b = br_special(br_vload(s + 16));
        const br_v16 c = br_special(br_vload(s + 32)), d = br_special(br_vload(s + 48));
        if (br_vmask(br_vor(br_vor(a, b), br_vor(c, d))) != 0) {
            break; /* found again below, at most four steps away */
        }
        s += 64;
    }
    return br_skip_plain(s, lim);
}
#endif

/* ---- UTF-8 -> PyUnicode ------------------------------------------------- */

typedef struct {
    size_t chars;   /* bytes that are not continuation bytes */
    uint8_t max;    /* largest byte */
} utf8_stats;

#if BR_NEON
/* s[0..n) for n < 16, zero padded; reads nothing outside the range. */
BR_INLINE uint8x16_t load_partial(const uint8_t *s, size_t n)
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
    return vreinterpretq_u8_u64(vcombine_u64(vcreate_u64(lo), vcreate_u64(hi)));
}
#endif

static utf8_stats scan_utf8(const uint8_t *s, size_t n)
{
    utf8_stats st = {0, 0};
    size_t cont = 0, i = 0;
#if BR_NEON
    uint8x16_t max = vdupq_n_u8(0);
#define IS_CONT(v) vcltq_s8(vreinterpretq_s8_u8(v), vdupq_n_s8(-64))
    while (n - i >= 16) {
        /* Up to 255 blocks before the per-byte counters could wrap. */
        size_t blocks = (n - i) / 16;
        if (blocks > 255) {
            blocks = 255;
        }
        uint8x16_t cnt = vdupq_n_u8(0);
        for (size_t b = 0; b < blocks; b++, i += 16) {
            uint8x16_t v = vld1q_u8(s + i);
            max = vmaxq_u8(max, v);
            cnt = vsubq_u8(cnt, IS_CONT(v));
        }
        cont += vaddlvq_u8(cnt);
    }
    const uint8x16_t v = load_partial(s + i, n - i);
    cont += vaddvq_u8(vreinterpretq_u8_s8(vnegq_s8(vreinterpretq_s8_u8(IS_CONT(v)))));
    st.max = vmaxvq_u8(vmaxq_u8(max, v));
#undef IS_CONT
#else
#if BR_SSE
    __m128i max = _mm_setzero_si128();
    while (n - i >= 16) {
        /* as above */
        size_t blocks = (n - i) / 16;
        if (blocks > 255) {
            blocks = 255;
        }
        __m128i cnt = _mm_setzero_si128();
        for (size_t b = 0; b < blocks; b++, i += 16) {
            const __m128i v = br_vload(s + i);
            max = _mm_max_epu8(max, v);
            cnt = _mm_sub_epi8(cnt, _mm_cmplt_epi8(v, _mm_set1_epi8(-64)));
        }
        cnt = _mm_sad_epu8(cnt, _mm_setzero_si128());
        cont += (size_t)_mm_cvtsi128_si64(cnt) + (size_t)_mm_cvtsi128_si64(_mm_srli_si128(cnt, 8));
    }
    uint8_t lanes[16];
    br_vstore(lanes, max);
    for (size_t k = 0; k < 16; k++) {
        st.max = lanes[k] > st.max ? lanes[k] : st.max;
    }
#endif
    for (; i < n; i++) {
        cont += (s[i] & 0xc0) == 0x80;
        st.max = s[i] > st.max ? s[i] : st.max;
    }
#endif
    st.chars = n - cont;
    return st;
}

/* Block decoders: decode exactly 8 characters that all have the
 * encoded length of the first one, or none. All or nothing keeps the cursor predictable
 * by branches, which matters more than squeezing partial blocks. 0 means "use the scalar
 * decoder", which is also the only place that reports errors. Blocks are loaded only if
 * they end at or before e and stored only if they end at or before dend. */
#if BR_NEON
BR_INLINE int all8(uint8x8_t ok)
{
    return vget_lane_u64(vreinterpret_u64_u8(ok), 0) == UINT64_MAX;
}

/* Returns the number of input bytes consumed, 0 if the block does not qualify. */
BR_INLINE size_t block_bmp(uint16x8_t *out, const uint8_t *s, const uint8_t *e)
{
    const uint8_t b = *s;
    if (b < 0x80) {
        if (e - s < 8 || (br_load64(s) & 0x8080808080808080ULL) != 0) {
            return 0;
        }
        *out = vmovl_u8(vld1_u8(s));
        return 8;
    }
    if (b < 0xe0) {
        if (e - s < 16 || (s[14] & 0xe0) != 0xc0) {
            return 0;
        }
        const uint8x8x2_t v = vld2_u8(s);
        const uint8x8_t ok = vand_u8( /* lead C2..DF, continuation 80..BF */
            vcle_u8(vsub_u8(v.val[0], vdup_n_u8(0xc2)), vdup_n_u8(0xdf - 0xc2)),
            vclt_s8(vreinterpret_s8_u8(v.val[1]), vdup_n_s8(-64)));
        if (!all8(ok)) {
            return 0;
        }
        *out = vorrq_u16(vshll_n_u8(vand_u8(v.val[0], vdup_n_u8(0x1f)), 6),
                         vmovl_u8(vand_u8(v.val[1], vdup_n_u8(0x3f))));
        return 16;
    }
    if (b >= 0xf0 || e - s < 24 || (s[21] & 0xf0) != 0xe0) {
        return 0;
    }
    const uint8x8x3_t v = vld3_u8(s);
    const uint16x8_t cp = vorrq_u16(
        vorrq_u16(vshlq_n_u16(vmovl_u8(v.val[0]), 12),
                  vshll_n_u8(vand_u8(v.val[1], vdup_n_u8(0x3f)), 6)),
        vmovl_u8(vand_u8(v.val[2], vdup_n_u8(0x3f))));
    uint8x8_t ok = vceq_u8(vand_u8(v.val[0], vdup_n_u8(0xf0)), vdup_n_u8(0xe0));
    ok = vand_u8(ok, vclt_s8(vreinterpret_s8_u8(v.val[1]), vdup_n_s8(-64)));
    ok = vand_u8(ok, vclt_s8(vreinterpret_s8_u8(v.val[2]), vdup_n_s8(-64)));
    /* no overlongs (< U+0800), no surrogates (U+D800..U+DFFF) */
    const uint16x8_t top = vandq_u16(cp, vdupq_n_u16(0xf800));
    const uint16x8_t bad = vorrq_u16(vceqq_u16(top, vdupq_n_u16(0)),
                                     vceqq_u16(top, vdupq_n_u16(0xd800)));
    if (!all8(vbic_u8(ok, vmovn_u16(bad)))) {
        return 0;
    }
    *out = cp;
    return 24;
}

BR_INLINE size_t run_ucs1(Py_UCS1 *d, const Py_UCS1 *dend, const uint8_t **ps, const uint8_t *e)
{
    /* Only ASCII runs: accented letters rarely come in groups. */
    const uint8_t *s = *ps;
    if (*s >= 0x80 || e - s < 8 || dend - d < 8 ||
        (br_load64(s) & 0x8080808080808080ULL) != 0) {
        return 0;
    }
    memcpy(d, s, 8);
    *ps = s + 8;
    return 8;
}

BR_INLINE size_t run_ucs2(Py_UCS2 *d, const Py_UCS2 *dend, const uint8_t **ps, const uint8_t *e)
{
    uint16x8_t out;
    size_t used;
    if (dend - d < 8 || (used = block_bmp(&out, *ps, e)) == 0) {
        return 0;
    }
    vst1q_u16(d, out);
    *ps += used;
    return 8;
}

BR_INLINE size_t run_ucs4(Py_UCS4 *d, const Py_UCS4 *dend, const uint8_t **ps, const uint8_t *e)
{
    uint16x8_t out;
    size_t used;
    if (dend - d < 8 || (used = block_bmp(&out, *ps, e)) == 0) {
        return 0;
    }
    vst1q_u32(d, vmovl_u16(vget_low_u16(out)));
    vst1q_u32(d + 4, vmovl_u16(vget_high_u16(out)));
    *ps += used;
    return 8;
}
#else
#define run_ucs1(d, dend, ps, e) 0
#define run_ucs2(d, dend, ps, e) 0
#define run_ucs4(d, dend, ps, e) 0
#endif

/* Strict decoder (RFC 3629: no overlongs, surrogates or values past U+10FFFF), one
 * instance per storage width. `cap` is the number of non-continuation bytes in
 * [s, e). Every character written consumes exactly one such byte, so at most `cap`
 * are written whatever the input is; and the caller chose the width from the
 * largest byte, which bounds the largest character. */
#define DEFINE_DECODER(NAME, TYPE, RUN)                                                \
    static int NAME(TYPE *d, size_t cap, const uint8_t *s, const uint8_t *e)           \
    {                                                                                  \
        TYPE *const dend = d + cap;                                                    \
        while (s < e) {                                                                \
            const size_t k = RUN(d, dend, &s, e);                                      \
            d += k;                                                                    \
            if (k != 0) {                                                              \
                continue;                                                              \
            }                                                                          \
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

DEFINE_DECODER(decode_ucs1, Py_UCS1, run_ucs1)
DEFINE_DECODER(decode_ucs2, Py_UCS2, run_ucs2)
DEFINE_DECODER(decode_ucs4, Py_UCS4, run_ucs4)

PyObject *br_str_from_utf8(br_ctx *c, const uint8_t *s, size_t n, const uint8_t *at)
{
    if (n == 0) {
        return PyUnicode_New(0, 0);
    }
    const utf8_stats st = scan_utf8(s, n);
    if (st.max < 0x80) {
        return br_str_ascii(s, n);
    }
    /* Lead bytes: C2..C3 -> U+0080..U+00FF, C4..EF -> up to U+FFFF, F0.. -> above. */
    const Py_UCS4 maxchar = st.max >= 0xf0 ? 0x10ffff : st.max >= 0xc4 ? 0xffff : 0xff;
    PyObject *u = PyUnicode_New((Py_ssize_t)st.chars, maxchar);
    if (u == NULL) {
        return NULL;
    }
    int bad;
    if (st.chars == 0) {
        bad = -1; /* only continuation bytes; u is the shared empty str */
    }
    else if (maxchar == 0xff) {
        bad = decode_ucs1(PyUnicode_1BYTE_DATA(u), st.chars, s, s + n);
    }
    else if (maxchar == 0xffff) {
        bad = decode_ucs2(PyUnicode_2BYTE_DATA(u), st.chars, s, s + n);
    }
    else {
        bad = decode_ucs4(PyUnicode_4BYTE_DATA(u), st.chars, s, s + n);
    }
    if (BR_UNLIKELY(bad)) {
        Py_DECREF(u);
        return br_fail(c, BR_E_UTF8, at);
    }
    return u;
}

/* ---- escapes ------------------------------------------------------------ */

static int is_hex(uint8_t ch)
{
    return (unsigned)(ch - '0') <= 9 || (unsigned)((ch | 0x20) - 'a') <= 5;
}

static int hex4(const uint8_t *s, const uint8_t *end, uint32_t *out)
{
    uint32_t v = 0;
    if (end - s < 4) {
        return -1;
    }
    for (int i = 0; i < 4; i++) {
        const uint8_t ch = s[i];
        if (!is_hex(ch)) {
            return -1;
        }
        v = v << 4 | (ch <= '9' ? ch - '0' : (ch | 0x20) - 'a' + 10);
    }
    *out = v;
    return 0;
}

static uint8_t *put_utf8(uint8_t *d, uint32_t cp)
{
    if (cp < 0x80) {
        *d++ = (uint8_t)cp;
    }
    else if (cp < 0x800) {
        *d++ = (uint8_t)(0xc0 | cp >> 6);
        *d++ = (uint8_t)(0x80 | (cp & 0x3f));
    }
    else if (cp < 0x10000) {
        *d++ = (uint8_t)(0xe0 | cp >> 12);
        *d++ = (uint8_t)(0x80 | (cp >> 6 & 0x3f));
        *d++ = (uint8_t)(0x80 | (cp & 0x3f));
    }
    else {
        *d++ = (uint8_t)(0xf0 | cp >> 18);
        *d++ = (uint8_t)(0x80 | (cp >> 12 & 0x3f));
        *d++ = (uint8_t)(0x80 | (cp >> 6 & 0x3f));
        *d++ = (uint8_t)(0x80 | (cp & 0x3f));
    }
    return d;
}

static const uint8_t simple_escape[256] = {
    ['"'] = '"', ['\\'] = '\\', ['/'] = '/', ['b'] = '\b',
    ['f'] = '\f', ['n'] = '\n', ['r'] = '\r', ['t'] = '\t',
};

/* Is [s, end) the beginning of a \uXXXX escape or surrogate pair that the end of the
 * input cuts short? Then the error is "unexpected end", as in orjson. */
static BR_COLD int escape_cut_short(const uint8_t *s, const uint8_t *end)
{
    static const char *const want[12] = { /* allowed characters, NULL = any hex digit */
        "\\", "u", NULL, NULL, NULL, NULL, "\\", "u", "dD", "cdefCDEF", NULL, NULL,
    };
    const size_t len = (size_t)(end - s);
    if (len >= 12) {
        return 0;
    }
    for (size_t i = 0; i < len; i++) {
        if (want[i] != NULL ? s[i] == 0 || strchr(want[i], s[i]) == NULL : !is_hex(s[i])) {
            return 0;
        }
    }
    /* Past the first escape only a surrogate needs more. */
    return len < 6 || ((s[2] | 0x20) == 'd' && s[3] >= '8');
}

static BR_COLD const uint8_t *bad_escape(br_ctx *c, br_err e, const uint8_t *s)
{
    br_fail(c, escape_cut_short(s, c->end) ? BR_E_EOF : e,
            escape_cut_short(s, c->end) ? c->end : s);
    return NULL;
}

/* Decode the escape at s (s[0] == '\\', s < end). Returns the byte after it and
 * advances *dp, or NULL with c->err set. Writes fewer bytes than it consumes:
 * 2 -> 1, 6 -> 1..3, 12 -> 4. */
static const uint8_t *unescape_one(br_ctx *c, const uint8_t *s, uint8_t **dp)
{
    const uint8_t *const end = c->end;
    if (end - s < 2) {
        return bad_escape(c, BR_E_ESCAPE, s);
    }
    const uint8_t r = simple_escape[s[1]];
    if (BR_LIKELY(r != 0)) {
        *(*dp)++ = r;
        return s + 2;
    }
    uint32_t cp, lo;
    if (s[1] != 'u' || hex4(s + 2, end, &cp) < 0) {
        return bad_escape(c, BR_E_ESCAPE, s);
    }
    if (BR_LIKELY((cp & 0xf800) != 0xd800)) {
        *dp = put_utf8(*dp, cp);
        return s + 6;
    }
    if (cp >= 0xdc00) {
        return bad_escape(c, BR_E_HIGH_SURROGATE, s);
    }
    if (end - s < 8 || s[6] != '\\' || s[7] != 'u') {
        return bad_escape(c, BR_E_NO_LOW_SURROGATE, s);
    }
    if (hex4(s + 8, end, &lo) < 0) {
        return bad_escape(c, BR_E_ESCAPE_LOW, s);
    }
    if ((lo & 0xfc00) != 0xdc00) {
        return bad_escape(c, BR_E_LOW_SURROGATE, s);
    }
    *dp = put_utf8(*dp, 0x10000 + ((cp - 0xd800) << 10 | (lo - 0xdc00)));
    return s + 12;
}

/* Make c->scratch hold at least `need` bytes. The first string with an escape asks
 * for the whole remaining input, so this allocates at most once per document, plus
 * once more if that string was scanned in the main buffer. */
static int scratch_reserve(br_ctx *c, size_t need)
{
    if (BR_LIKELY(need <= c->scratch_cap)) {
        return 0;
    }
    uint8_t *b = PyMem_Malloc(need);
    if (b == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    PyMem_Free(c->scratch_heap);
    c->scratch = c->scratch_heap = b;
    c->scratch_cap = need;
    return 0;
}

#if BR_SIMD
/* Set for '"' and control characters. */
BR_INLINE br_v16 quote_or_control(br_v16 v) { return br_vor(br_vcontrol(v), br_veq(v, '"')); }
/* Set for '"', '\\' and control characters. */
BR_INLINE uint64_t string_end_mask(br_v16 v)
{
    return br_vmask(br_vor(br_vcontrol(v), br_vor(br_veq(v, '"'), br_veq(v, '\\'))));
}

/* ASCII string with up to MAX_ESC two-character escapes and no \u: find them all first,
 * then copy the pieces straight into a str of the final size. Going through the scratch
 * buffer would read back bytes written a moment ago by many small stores, which stalls.
 * [s, q) is plain ASCII and *q == '\\'. Returns NULL without an error set when the string
 * does not qualify (*handled stays 0). */
#define MAX_ESC 32
static PyObject *ascii_escapes(br_ctx *c, const uint8_t *s, const uint8_t *q, int *handled)
{
    const uint8_t *const lim = c->lim;
    const uint8_t *esc[MAX_ESC];
    size_t ne = 0;
    for (;;) {
        if (lim - q < 32) {
            return NULL;
        }
        const br_v16 block = br_vload(q);
        if (br_vany_high(block)) {
            return NULL;
        }
        uint64_t m = string_end_mask(block);
        size_t next = 16;
        while (m != 0) {
            const size_t i = br_vfirst(m);
            if (q[i] != '\\') {
                q += i;
                goto end;
            }
            if (ne == MAX_ESC || simple_escape[q[i + 1]] == 0) {
                return NULL;
            }
            esc[ne++] = q + i;
            if (i >= 14) {
                next = i + 2;
                break;
            }
            m = m >> (BR_LANE * (i + 2)) << (BR_LANE * (i + 2));
        }
        q += next;
    }
end:
    if (*q != '"') {
        return NULL; /* control character, reported by the general path */
    }
    *handled = 1;
    c->p = q + 1;
    const size_t n = (size_t)(q - s) - ne;
    PyObject *u = PyUnicode_New((Py_ssize_t)n, 127);
    if (u == NULL) {
        return NULL;
    }
    uint8_t *d = PyUnicode_1BYTE_DATA(u);
    uint8_t *const dend = d + n;
    for (size_t k = 0; k <= ne; k++) {
        const uint8_t *const stop = k < ne ? esc[k] : q;
        const size_t len = (size_t)(stop - s);
        BR_CHECK(len <= (size_t)(dend - d));
        if (BR_LIKELY(len <= 16 && dend - d >= 16)) {
            /* [s, s + 16) is readable: s < q + 1 and pass one saw lim - q >= 16. */
            BR_CHECK(lim - s >= 16);
            br_vstore(d, br_vload(s));
        }
        else if (len <= 16) {
            br_copy16(d, s, len);
        }
        else {
            memcpy(d, s, len);
        }
        d += len;
        if (k < ne) {
            *d++ = simple_escape[stop[1]];
            s = stop + 2;
        }
    }
    BR_CHECK(d == dend);
    return u;
}
#endif

#if BR_SIMD
/* The same for a string that ends less than 64 bytes after its first escape, at q: then the
 * escapes, the end and the length follow from three masks, and one pass copies it. */
static PyObject *ascii_escapes_short(br_ctx *c, const uint8_t *s, const uint8_t *q, int *handled)
{
    /* 64 bytes, and 16 from the last one that is copied */
    if (c->lim - q < 80 || q[1] == 'u') {
        return NULL;
    }
    const br_v16 v0 = br_vload(q), v1 = br_vload(q + 16), v2 = br_vload(q + 32), v3 = br_vload(q + 48);
    const uint64_t back = br_vbits64(br_veq(v0, '\\'), br_veq(v1, '\\'), br_veq(v2, '\\'), br_veq(v3, '\\'));
    /* In a run of backslashes every second one begins an escape, from the first on. Adding the
     * first bit of a run clears it and sets the bit behind it. */
    const uint64_t even = 0x5555555555555555ULL;
    const uint64_t from_even = back & ~(back + (back & ~(back << 1) & even));
    uint64_t esc = (from_even & even) | (back & ~from_even & ~even);
    const uint64_t stop = ~(esc << 1) & br_vbits64(quote_or_control(v0), quote_or_control(v1),
                                                  quote_or_control(v2), quote_or_control(v3));
    if (stop == 0) {
        return NULL;
    }
    const unsigned end = (unsigned)__builtin_ctzll(stop);
    const uint64_t before = (1ULL << end) - 1;
    if (q[end] != '"') {
        return NULL; /* control character, reported by the general path */
    }
    if (br_vany_high(br_vor(br_vor(v0, v1), br_vor(v2, v3)))
        && (before & br_vbits64(br_vhigh(v0), br_vhigh(v1), br_vhigh(v2), br_vhigh(v3))) != 0) {
        return NULL;
    }
    esc &= before;
    const size_t n = (size_t)(q - s) + end - br_popcount64(esc);
    PyObject *u = PyUnicode_New((Py_ssize_t)n, 127);
    if (u == NULL) {
        *handled = 1;
        return NULL;
    }
    uint8_t *d = PyUnicode_1BYTE_DATA(u);
    /* One round for each escape and one for the end. The usual round has three jumps: one test
     * decides whether 16 bytes may be copied, and the test of the escape is the jump back. */
    esc |= 1ULL << end;
    Py_ssize_t room = (Py_ssize_t)n - 16; /* bytes left in the str, less 16 */
    uint8_t r;
    do {
        const uint8_t *const stop_at = q + (unsigned)__builtin_ctzll(esc);
        const size_t len = (size_t)(stop_at - s);
        BR_CHECK((Py_ssize_t)len <= room + 16);
        if (BR_LIKELY(((16 - (Py_ssize_t)len) | room) >= 0)) { /* len <= 16 and room >= 0 */
            BR_CHECK(c->lim - s >= 16);
            br_vstore(d, br_vload(s));
        }
        else if (len > 16) {
            memcpy(d, s, len);
        }
        else {
            br_copy16(d, s, len);
        }
        d += len;
        esc &= esc - 1;
        if (esc == 0) {
            BR_CHECK(d == PyUnicode_1BYTE_DATA(u) + n);
            c->p = q + end + 1;
            *handled = 1;
            return u;
        }
        r = simple_escape[stop_at[1]];
        *d++ = r;
        room -= (Py_ssize_t)len + 1;
        s = stop_at + 2;
    } while (BR_LIKELY(r != 0));
    Py_DECREF(u); /* \u or not valid: the general path */
    return NULL;
}
#endif

PyObject *br_string_slow(br_ctx *c, const uint8_t *s, const uint8_t *q, Py_ssize_t *raw_len)
{
    const uint8_t *const lim = c->lim;
    const uint8_t *const end = c->end;
    const uint8_t *const plain_end = q; /* [s, plain_end) is ASCII */
    if (raw_len != NULL) {
        *raw_len = -1;
    }
#if BR_SIMD
    if (q < lim && *q == '\\') {
        int handled = 0;
        PyObject *u = ascii_escapes_short(c, s, q, &handled);
        if (handled) {
            return u;
        }
        u = ascii_escapes(c, s, q, &handled);
        if (handled) {
            return u;
        }
    }
    /* No escape so far: find the end without copying. */
    while (lim - q >= 16) {
        const uint64_t m = string_end_mask(br_vload(q));
        if (m != 0) {
            q += br_vfirst(m);
            break;
        }
        q += 16;
    }
#endif
    while (q < lim && *q >= 0x20 && *q != '"' && *q != '\\') {
        q++;
    }
    if (q >= end) {
        return br_fail(c, BR_E_EOF, end);
    }
    if (*q == '"') {
        c->p = q + 1;
        if (raw_len != NULL) {
            *raw_len = q - s;
        }
        return br_str_from_utf8(c, s, (size_t)(q - s), s);
    }
    if (*q != '\\') {
        return br_fail(c, BR_E_CONTROL, q);
    }

    /* Unescape into scratch. Output never exceeds input consumed, and block copies
     * write at most 16 bytes past it, so remaining input + 16 bytes are enough. */
    if (scratch_reserve(c, (size_t)(end - s) + 16) < 0) {
        return NULL;
    }
    uint8_t *const out = c->scratch;
    uint8_t *d = out;
    if (BR_LIKELY(q - s <= 16 && lim - s >= 16)) {
        memcpy(d, s, 16);
    }
    else {
        memcpy(d, s, (size_t)(q - s));
    }
    d += q - s;
    /* Any byte >= 0x80 seen, possibly just past the string (then only time is lost).
     * Tracked here because scanning the freshly written scratch buffer again would stall
     * on store forwarding. */
    uint8_t high = 0;
#if BR_SIMD
    br_v16 vhigh = {0};
#endif
    for (const uint8_t *t = plain_end; t < q; t++) {
        high |= *t;
    }
    for (;;) {
        BR_CHECK(d - out <= q - s);
#if BR_SIMD
        /* Walk the specials of a 16-byte block from one mask instead of rescanning after
         * every escape. Copies are 16 bytes wide, from at most q + 16. */
        while (lim - q >= 32) {
            const br_v16 block = br_vload(q);
            uint64_t m = string_end_mask(block);
            vhigh = br_vor(vhigh, block);
            size_t at = 0; /* bytes of the block already handled, up to 17 */
            while (m != 0) {
                const size_t i = br_vfirst(m);
                BR_CHECK((size_t)(d - out) + 16 <= c->scratch_cap);
                br_vstore(d, br_vload(q + at));
                d += i - at;
                const uint8_t r = simple_escape[q[i + 1]];
                if (BR_UNLIKELY(q[i] != '\\' || r == 0)) {
                    q += i;
                    goto special;
                }
                *d++ = r;
                at = i + 2;
                /* drop the bits of both bytes; i == 15 leaves nothing */
                m = i >= 14 ? 0 : m >> (BR_LANE * at) << (BR_LANE * at);
            }
            if (at < 16) {
                BR_CHECK((size_t)(d - out) + 16 <= c->scratch_cap);
                br_vstore(d, br_vload(q + at));
                d += 16 - at;
                at = 16;
            }
            q += at;
        }
#endif
        while (q < end && *q >= 0x20 && *q != '"' && *q != '\\') {
            high |= *q;
            *d++ = *q++;
        }
#if BR_SIMD
    special:
#endif
        if (q >= end) {
            return br_fail(c, BR_E_EOF, end);
        }
        if (*q == '"') {
            c->p = q + 1;
#if BR_SIMD
            high |= br_vany_high(vhigh) ? 0x80 : 0;
#endif
            if (high < 0x80 && d != out) {
                return br_str_ascii(out, (size_t)(d - out));
            }
            return br_str_from_utf8(c, out, (size_t)(d - out), s);
        }
        if (*q != '\\') {
            return br_fail(c, BR_E_CONTROL, q);
        }
        q = unescape_one(c, q, &d);
        if (q == NULL) {
            return NULL;
        }
        high |= d[-1]; /* multi-byte UTF-8 ends in a byte >= 0x80 */
    }
}
