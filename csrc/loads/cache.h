/* braced loads: object key cache and short value-string cache.
 *
 * Both are direct-mapped. The hash only picks the slot: a hit requires equal length
 * and equal bytes, compared against bytes stored in the entry (CVE-2026-111182 in
 * orjson was a hit on the hash alone). Entries own a reference to their str. Lookups return NEW
 * references, so evicting an entry can never invalidate a key the parser still holds.
 *
 * The caches are process-global and protected by the GIL. Free-threaded builds of CPython are
 * not supported. */
#ifndef BRACED_CACHE_H
#define BRACED_CACHE_H

#include "strings.h"

#define BR_KEY_MAX 64
#define BR_KEY_SLOTS 2048
#define BR_VAL_MAX 15
#define BR_VAL_SLOTS 1024

/* First 16 bytes of the string, zero-extended past its length. */
typedef struct { uint64_t a, b; } br_head;

typedef struct {
    uint64_t a, b;        /* stored key bytes 0..15, zero padded */
    uint64_t ma, mb;      /* masks selecting the bytes that belong to the key */
    PyObject *key;        /* owned, hash already computed; NULL = empty slot */
    uint32_t len;
    uint32_t next;        /* slot of the key that followed this one last time */
    uint8_t tail[BR_KEY_MAX - 16]; /* stored key bytes 16.., zero padded */
    uint32_t size_hint;   /* size of the last container that was this key's value */
} br_key_entry;

typedef struct {
    uint64_t a, b;
    PyObject *str;        /* owned; NULL = only the tag of a string seen once */
    uint32_t len;
    uint32_t tag;
} br_val_entry;

/* One extra key slot: the predecessor of the first key of a document. */
extern br_key_entry br_keys[BR_KEY_SLOTS + 1];
extern br_val_entry br_vals[BR_VAL_SLOTS];
extern uint64_t br_seed;
extern const uint64_t br_head_mask[17][2];

int br_cache_init(void);
void br_cache_release(void); /* back to the state before br_cache_init */
void br_cache_forget(void);  /* the same after the end of the interpreter, which has taken the objects along */

BR_INLINE br_head br_load_head(const uint8_t *s, size_t n)
{
    const size_t k = n < 16 ? n : 16;
    br_head h = {br_load64(s) & br_head_mask[k][0], br_load64(s + 8) & br_head_mask[k][1]};
    return h;
}

BR_INLINE uint64_t br_mix(br_head h, size_t n)
{
#ifdef BRACED_TEST_HASH
    (void)h; (void)n;
    return BRACED_TEST_HASH; /* test builds: every string lands in the same slot */
#else
    uint64_t x = (h.a ^ br_seed) * 0x9e3779b97f4a7c15ULL;
    x ^= x >> 32;
    x = (x ^ h.b ^ ((uint64_t)n << 56)) * 0xd6e8feb86659fd93ULL;
    return x ^ x >> 32;
#endif
}

/* s[16..n) == e->tail[0..n-16) for 16 < n <= BR_KEY_MAX. The tail is zero padded, so
 * whole blocks can be compared under a mask. Needs BR_KEY_MAX readable bytes at s. */
BR_INLINE int br_tail_equal(const br_key_entry *e, const uint8_t *s, size_t n)
{
#if BR_NEON
    static const uint8_t keep[32] = { /* keep + 16 - k has k leading 0xff bytes */
        255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255,
    };
    size_t i = 16;
    for (; n - i > 16; i += 16) {
        uint8x16_t d = veorq_u8(vld1q_u8(s + i), vld1q_u8(e->tail + i - 16));
        if (vmaxvq_u8(d) != 0) {
            return 0;
        }
    }
    uint8x16_t last = vandq_u8(vld1q_u8(s + i), vld1q_u8(keep + 16 - (n - i)));
    return vmaxvq_u8(veorq_u8(last, vld1q_u8(e->tail + i - 16))) == 0;
#else
    return memcmp(s + 16, e->tail, n - 16) == 0;
#endif
}

/* Does the input at s hold exactly this key followed by its closing quote? Pure byte
 * comparison: stored keys contain no quote or escape, so a match means the key in the
 * input has this length and these bytes. Needs BR_KEY_MAX + 1 readable bytes. An empty
 * slot never matches (ma == 0, a == 1). */
BR_INLINE int br_key_matches(const br_key_entry *e, const uint8_t *s)
{
    return (((br_load64(s) & e->ma) ^ e->a) | ((br_load64(s + 8) & e->mb) ^ e->b)) == 0 &&
           s[e->len] == '"' &&
           (e->len <= 16 || br_tail_equal(e, s, e->len));
}

/* Create and insert the key s[0..n), n <= BR_KEY_MAX, whose bytes are free of quotes,
 * escapes and control characters. `str` is the decoded key if the caller already has
 * it (consumed), else NULL for ASCII keys. Returns a new reference. */
PyObject *br_key_insert(br_key_entry *e, const uint8_t *s, size_t n, PyObject *str);

BR_INLINE size_t br_key_slot(const uint8_t *s, size_t n)
{
    uint64_t x = br_mix(br_load_head(s, n), n);
#ifndef BRACED_TEST_HASH
    if (n > 16) {
        /* Overlapping reads cover the rest; all inside [s, s + n). */
        for (size_t i = 16; i + 8 < n; i += 8) {
            x = (x ^ br_load64(s + i)) * 0x9e3779b97f4a7c15ULL;
            x ^= x >> 32;
        }
        x = (x ^ br_load64(s + n - 8)) * 0x9e3779b97f4a7c15ULL;
        x ^= x >> 32;
    }
#endif
    return (size_t)(x & (BR_KEY_SLOTS - 1));
}

/* Key lookup by bytes. Needs BR_KEY_MAX readable bytes at s even if n is smaller. */
BR_INLINE PyObject *br_key_get(const uint8_t *s, size_t n, br_key_entry **pe)
{
    br_key_entry *e = &br_keys[br_key_slot(s, n)];
    *pe = e;
    if (BR_LIKELY(e->len == n)) {
        const br_head h = br_load_head(s, n);
        if (BR_LIKELY(((h.a ^ e->a) | (h.b ^ e->b)) == 0 && e->key != NULL &&
                      (n <= 16 || br_tail_equal(e, s, n)))) {
            return Py_NewRef(e->key);
        }
    }
    return br_key_insert(e, s, n, NULL);
}

/* ASCII string value of n bytes, 1 <= n <= BR_VAL_MAX. A str is only cached the second
 * time its slot sees the same tag, so unique strings cost one tag write, no refcounts.
 * Needs 16 readable bytes at s. */
BR_INLINE PyObject *br_val_get(const uint8_t *s, size_t n)
{
    const br_head h = br_load_head(s, n);
    const uint64_t x = br_mix(h, n);
    const uint32_t tag = (uint32_t)(x >> 32) | 1;
    br_val_entry *e = &br_vals[x & (BR_VAL_SLOTS - 1)];
    if (((e->a ^ h.a) | (e->b ^ h.b) | (e->len ^ n)) == 0) { /* len is 0 when str is NULL */
        return Py_NewRef(e->str);
    }
    PyObject *u = br_str_ascii(s, n);
    if (BR_LIKELY(e->tag != tag)) {
        e->tag = tag;
        return u;
    }
    if (BR_LIKELY(u != NULL)) {
        PyObject *old = e->str;
        e->a = h.a;
        e->b = h.b;
        e->len = (uint32_t)n;
        e->str = Py_NewRef(u);
        Py_XDECREF(old);
    }
    return u;
}

#endif
