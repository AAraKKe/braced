/* Standalone check of the braced dumps kernels, meant to run under ASan + UBSan.
 *
 * Inputs and outputs live in malloc blocks of exactly the documented size, so any read outside
 * [s, s+n) or write outside the kernel's bound is reported. (Inside CPython an over-read of a
 * few bytes would land in the str object itself and go unnoticed.) Results are compared with
 * naive reference code.
 *
 *   cc -std=c11 -g -O1 -fsanitize=address,undefined -fno-sanitize-recover=undefined \
 *      $(python3-config --includes) -Icsrc/common -Icsrc/dumps fuzz/dumps_kernels.c -o kernels
 *   ./kernels [iterations] [seed]
 *
 * Add -DBRACED_NO_SIMD / -DBRACED_NO_INT128 to check the portable versions. */
#include "fmt_float.h"
#include "fmt_int.h"
#include "str_encode.h"
#include "str_escape.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

static uint64_t rng_state;
static uint64_t rnd(void)
{
    uint64_t z = (rng_state += 0x9e3779b97f4a7c15ull);
    z = (z ^ z >> 30) * 0xbf58476d1ce4e5b9ull;
    z = (z ^ z >> 27) * 0x94d049bb133111ebull;
    return z ^ z >> 31;
}

#define CHECK(cond, ...)                                     \
    do {                                                     \
        if (!(cond)) {                                       \
            fprintf(stderr, "FAILED %s:%d: ", __FILE__, __LINE__); \
            fprintf(stderr, __VA_ARGS__);                    \
            fputc('\n', stderr);                             \
            exit(1);                                         \
        }                                                    \
    } while (0)

static uint8_t *ref_char(uint8_t *p, uint32_t c)
{
    switch (c) {
    case '"': case '\\': *p++ = '\\'; *p++ = (uint8_t)c; return p;
    case '\b': memcpy(p, "\\b", 2); return p + 2;
    case '\f': memcpy(p, "\\f", 2); return p + 2;
    case '\n': memcpy(p, "\\n", 2); return p + 2;
    case '\r': memcpy(p, "\\r", 2); return p + 2;
    case '\t': memcpy(p, "\\t", 2); return p + 2;
    default: break;
    }
    if (c < 0x20) {
        char t[8];
        snprintf(t, sizeof t, "\\u%04x", (unsigned)c);
        memcpy(p, t, 6);
        return p + 6;
    }
    return c < 0x80 ? (*p = (uint8_t)c, p + 1)
           : c < 0x800 ? br_put_utf8_2(p, c)
           : c < 0x10000 ? br_put_utf8_3(p, c) : br_put_utf8_4(p, c);
}

/* Random character; `cls` picks how exotic the string is. */
static uint32_t rnd_char(unsigned cls, uint32_t max)
{
    uint64_t r = rnd();
    uint32_t c;
    switch (r % 16 < cls ? (r >> 8) % 5 : 5) {
    case 0: c = (uint32_t)(r >> 16) % 0x20; break;
    case 1: c = r >> 16 & 1 ? '"' : '\\'; break;
    case 2: c = 0x80 + (uint32_t)(r >> 16) % 0x780; break;
    case 3: c = 0x800 + (uint32_t)(r >> 16) % 0xf800; break;
    case 4: c = 0x10000 + (uint32_t)(r >> 16) % 0x100000; break;
    default: c = 0x20 + (uint32_t)(r >> 16) % 0x60; break;
    }
    if (c > max) {
        c = 'a' + c % 26;
    }
    return (c & 0xfffff800) == 0xd800 ? 0xe000 : c;
}

static void check_bytes(size_t n, unsigned cls)
{
    uint8_t *s = malloc(n ? n : 1), *ref = malloc(6 * n + 1), *r = ref;
    size_t dirty = n;
    if (n == 0) { free(s); s = malloc(1); }
    for (size_t i = 0; i < n; i++) {
        uint32_t c = rnd_char(cls, 0xff);
        s[i] = (uint8_t)c; /* bytes >= 0x80 must pass through untouched */
        if (c < 0x80) r = ref_char(r, c); else *r++ = (uint8_t)c;
        if (dirty == n && br_needs_escape(c)) dirty = i;
    }
    uint8_t *out = malloc(BR_ESCAPE_BOUND(n));
    uint8_t *e = br_escape(out, s, n);
    CHECK(e - out == r - ref && memcmp(out, ref, (size_t)(e - out)) == 0, "br_escape n=%zu", n);
    free(out);
    out = malloc(n ? n : 1);
    if (n < 16) {
        CHECK(br_copy_short(out, s, n) == (dirty == n), "br_copy_short n=%zu", n);
        CHECK(memcmp(out, s, n) == 0, "br_copy_short bytes n=%zu", n);
    } else {
        size_t k = br_copy_clean(out, s, n);
        CHECK(k == dirty, "br_copy_clean n=%zu got %zu want %zu", n, k, dirty);
        CHECK(memcmp(out, s, k) == 0, "br_copy_clean bytes n=%zu", n);
    }
    free(out);
    free(ref);
    free(s);
}

#define CHECK_ENCODE(NAME, T, MAX, SURROGATES)                                          \
    static void check_##NAME(size_t n, unsigned cls)                                    \
    {                                                                                   \
        T *s = malloc(n * sizeof(T) + (n == 0));                                        \
        uint8_t *ref = malloc(6 * n + 1), *r = ref, *out = malloc(BR_ESCAPE_BOUND(n));  \
        for (size_t i = 0; i < n; i++) {                                                \
            s[i] = (T)rnd_char(cls, MAX);                                               \
            r = ref_char(r, s[i]);                                                      \
        }                                                                               \
        uint8_t *e = br_encode_##NAME(out, s, n);                                       \
        CHECK(e != NULL && e - out == r - ref &&                                        \
              memcmp(out, ref, (size_t)(e - out)) == 0, #NAME " n=%zu", n);             \
        if (SURROGATES && n != 0) {                                                     \
            s[rnd() % n] = (T)(0xd800 + rnd() % 0x800);                                 \
            CHECK(br_encode_##NAME(out, s, n) == NULL, #NAME " surrogate n=%zu", n);    \
        }                                                                               \
        free(out);                                                                      \
        free(ref);                                                                      \
        free(s);                                                                        \
    }
CHECK_ENCODE(ucs1, Py_UCS1, 0xff, 0)
CHECK_ENCODE(ucs2, Py_UCS2, 0xffff, 1)
CHECK_ENCODE(ucs4, Py_UCS4, 0x10ffff, 1)

static void check_int(int64_t v)
{
    char ref[32];
    uint8_t *out = malloc(BR_MAX_INT);
    int n = snprintf(ref, sizeof ref, "%" PRId64, v);
    uint8_t *e = br_fmt_i64(out, v);
    CHECK(e - out == n && memcmp(out, ref, (size_t)n) == 0, "int %s", ref);
    free(out);
    out = malloc(BR_MAX_U64);
    n = snprintf(ref, sizeof ref, "%" PRIu64, (uint64_t)v);
    e = br_fmt_u64(out, (uint64_t)v);
    CHECK(e - out == n && memcmp(out, ref, (size_t)n) == 0, "uint %s", ref);
    free(out);
}

static void check_double(uint64_t bits)
{
    double v, back;
    memcpy(&v, &bits, 8);
    if (v - v != 0) {
        return;
    }
    uint8_t *out = malloc(BR_MAX_FLOAT);
    uint8_t *e = br_fmt_double(out, v);
    char text[BR_MAX_FLOAT + 1];
    size_t n = (size_t)(e - out);
    CHECK(n >= 3 && n <= 24, "length %zu for %a", n, v);
    memcpy(text, out, n);
    text[n] = 0;
    back = strtod(text, NULL);
    CHECK(memcmp(&back, &v, 8) == 0, "%s does not round-trip %a", text, v);
    free(out);
}

int main(int argc, char **argv)
{
    long iterations = argc > 1 ? strtol(argv[1], NULL, 10) : 200000;
    rng_state = argc > 2 ? strtoull(argv[2], NULL, 10) : 1;

    for (uint64_t u = 1, i = 0; i < 19; i++, u *= 10) {
        int64_t p = (int64_t)u;
        for (int d = -2; d <= 2; d++) {
            check_int(p + d);
            check_int(-p + d);
        }
    }
    for (int i = 0; i < 64; i++) {
        for (int d = -2; d <= 2; d++) {
            check_int((int64_t)((1ull << i) + (uint64_t)d));
        }
        check_double(1ull << i);
    }
    for (int64_t v = 0; v < 1100000; v++) {
        check_int(v);
    }
    for (uint64_t e = 0; e < 2047; e++) {
        for (uint64_t d = 0; d < 4; d++) {
            check_double((e << 52) + d);
            check_double((e << 52) - d);
            check_double(1ull << 63 | ((e << 52) + d));
        }
    }
    for (size_t n = 0; n < 300; n++) {
        for (unsigned cls = 0; cls <= 16; cls++) {
            check_bytes(n, cls);
            check_ucs1(n, cls);
            check_ucs2(n, cls);
            check_ucs4(n, cls);
        }
    }
    for (long i = 0; i < iterations; i++) {
        uint64_t r = rnd();
        size_t n = r % 200;
        unsigned cls = r >> 32 & 1 ? 0 : (unsigned)(r >> 40) % 17;
        if ((r >> 48) % 64 == 0) {
            n = r % 5000;
        }
        check_bytes(n, cls);
        check_ucs1(n, cls);
        check_ucs2(n, cls);
        check_ucs4(n, cls);
        check_int((int64_t)(rnd() >> (rnd() & 63)));
        check_int(-(int64_t)(rnd() >> 1 >> (rnd() % 63)));
        for (int k = 0; k < 8; k++) {
            check_double(rnd());
        }
        /* few significant bits: short decimals, halves, ties */
        double x = (double)(int64_t)(rnd() >> (rnd() & 63)) / 1000.0;
        uint64_t bits;
        memcpy(&bits, &x, 8);
        check_double(bits);
    }
    printf("ok: %ld iterations\n", iterations);
    return 0;
}
