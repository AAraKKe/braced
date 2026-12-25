/* braced loads: out-of-line number parsing (see number.h). */
#include "number.h"
#include "pow5_table.h"

PyObject *br_small_ints[BR_SMALL_INTS];

static struct {
    int64_t value;
    PyObject *obj; /* owned; NULL = value was seen once (or never, for the initial 0) */
} int_cache[BR_INT_SLOTS];

int br_number_init(void)
{
    for (int i = 0; i < BR_SMALL_INTS; i++) {
        if (br_small_ints[i] == NULL) {
            PyObject *o = PyLong_FromLong(i);
            if (o == NULL) { /* another import can have set it in the meantime, see parser.c */
                return -1;
            }
            br_small_ints[i] = o;
        }
    }
    return 0;
}

void br_number_forget(void)
{
    memset(br_small_ints, 0, sizeof(br_small_ints));
    memset(int_cache, 0, sizeof(int_cache));
}

void br_number_release(void)
{
    for (int i = 0; i < BR_SMALL_INTS; i++) {
        Py_XDECREF(br_small_ints[i]);
    }
    for (int i = 0; i < BR_INT_SLOTS; i++) {
        Py_XDECREF(int_cache[i].obj);
    }
    br_number_forget();
}

BR_NOINLINE PyObject *br_int_get(br_ctx *c, int64_t v)
{
    const size_t slot = (size_t)(((uint64_t)v * 0x9e3779b97f4a7c15ULL) >> 32) % BR_INT_SLOTS;
    PyObject *old = int_cache[slot].obj;
    if (int_cache[slot].value == v) {
        if (BR_LIKELY(old != NULL)) {
            c->int_credit += c->int_credit < BR_INT_CREDIT;
            return Py_NewRef(old);
        }
        PyObject *o = PyLong_FromLongLong(v);
        if (BR_LIKELY(o != NULL)) { /* else the slot can have changed, see parser.c */
            int_cache[slot].obj = Py_NewRef(o);
        }
        return o;
    }
    c->int_credit--;
    int_cache[slot].value = v;
    int_cache[slot].obj = NULL;
    Py_XDECREF(old);
    return PyLong_FromLongLong(v);
}

#ifndef br_long_digits
BR_NOINLINE br_digits br_long_digits(const uint8_t *s, uint64_t v, uint64_t w) { return br_digits_from8(s, v, w); }
#endif

const uint64_t br_pow10_u64[17] = {
    1ULL, 10ULL, 100ULL, 1000ULL, 10000ULL, 100000ULL, 1000000ULL, 10000000ULL,
    100000000ULL, 1000000000ULL, 10000000000ULL, 100000000000ULL, 1000000000000ULL,
    10000000000000ULL, 100000000000000ULL, 1000000000000000ULL, 10000000000000000ULL,
};

#if BR_DIVIDE
const double br_pow10_f64[16] = {
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15,
};
#endif

/* The midpoint of two doubles has at most 768 significant digits; beyond that only "is the rest
 * non-zero" matters. */
#define MAX_DIGITS 800

/* Integers for the comparison below, least significant word first. Both sides have the same size up
 * to a factor of two, and the larger of D and (2 * m + 1) * 5**1123 has less than 2700 bits. */
#define BIG_WORDS 48
typedef struct {
    size_t n;
    uint64_t w[BIG_WORDS];
} big;

/* b = b * f + c */
static void big_mul_add(big *b, uint64_t f, uint64_t c)
{
    for (size_t i = 0; i < b->n; i++) {
        uint64_t hi;
        const uint64_t lo = br_mul128(b->w[i], f, &hi) + c;
        b->w[i] = lo;
        c = hi + (lo < c);
    }
    BR_CHECK(c == 0 || b->n < BIG_WORDS);
    if (c != 0 && b->n < BIG_WORDS) {
        b->w[b->n++] = c;
    }
}

static void big_mul_pow5(big *b, int64_t k)
{
    for (; k >= 27; k -= 27) {
        big_mul_add(b, 7450580596923828125ULL, 0); /* 5**27 */
    }
    uint64_t f = 1;
    for (; k > 0; k--) {
        f *= 5;
    }
    big_mul_add(b, f, 0);
}

static void big_shift_left(big *b, int64_t bits)
{
    for (; bits >= 63; bits -= 63) {
        big_mul_add(b, 1ULL << 63, 0);
    }
    big_mul_add(b, 1ULL << bits, 0);
}

static int big_compare(const big *a, const big *b)
{
    if (a->n != b->n) {
        return a->n < b->n ? -1 : 1;
    }
    for (size_t i = a->n; i-- > 0;) {
        if (a->w[i] != b->w[i]) {
            return a->w[i] < b->w[i] ? -1 : 1;
        }
    }
    return 0;
}

/* D * 10**q, where D is digits[0..n) and the first digit is not 0, against the midpoint of the
 * finite double with these bits and the next one: negative, 0 or positive. D * 10**q is between the
 * two doubles, so -1123 <= q <= 308. */
static BR_COLD int compare_to_midpoint(const char *digits, size_t n, int64_t q, uint64_t bits)
{
    const int64_t e = (int64_t)(bits >> 52);
    const uint64_t m = (bits & ((1ULL << 52) - 1)) | (uint64_t)(e != 0) << 52;
    big value = {0}, middle = {1, {2 * m + 1}}; /* the midpoint is (2 * m + 1) * 2**shift */
    int64_t shift = (e != 0 ? e : 1) - 1075 - 1;
    for (size_t i = 0; i < n;) {
        uint64_t part = 0, scale = 1;
        for (; i < n && scale < 10000000000000000000ULL; i++) { /* at most 19 digits */
            part = part * 10 + (uint64_t)(digits[i] - '0');
            scale *= 10;
        }
        big_mul_add(&value, scale, part);
    }
    big_mul_pow5(q < 0 ? &middle : &value, q < 0 ? -q : q);
    shift -= q;
    big_shift_left(shift < 0 ? &value : &middle, shift < 0 ? -shift : shift);
    return big_compare(&value, &middle);
}

PyObject *br_number_slow(br_ctx *c, const uint8_t *start)
{
    const uint8_t *const end = c->end;
    const uint8_t *s = start;
#define IS_DIGIT(p) ((p) < end && (unsigned)(*(p) - '0') <= 9)
    const int neg = s < end && *s == '-';
    s += neg;
    const uint8_t *const int_start = s;
    if (!IS_DIGIT(s)) {
        return br_fail(c, BR_E_DIGIT_SIGN, s);
    }
    if (*s == '0' && IS_DIGIT(s + 1)) {
        return br_fail(c, BR_E_LEADING_ZERO, int_start);
    }
    while (IS_DIGIT(s)) {
        s++;
    }
    const uint8_t *const int_end = s;
    const uint8_t *frac_start = s, *frac_end = s;
    int is_float = 0;
    if (s < end && *s == '.') {
        is_float = 1;
        frac_start = ++s;
        if (!IS_DIGIT(s)) {
            return br_fail(c, BR_E_DIGIT_POINT, s);
        }
        while (IS_DIGIT(s)) {
            s++;
        }
        frac_end = s;
    }
    int64_t exp = 0;
    if (s < end && (*s | 0x20) == 'e') {
        is_float = 1;
        s++;
        const int eneg = s < end && *s == '-';
        s += s < end && (*s == '-' || *s == '+');
        if (!IS_DIGIT(s)) {
            return br_fail(c, BR_E_DIGIT_EXP, s);
        }
        while (IS_DIGIT(s)) {
            if (exp < (INT64_MAX / 100)) { /* saturate; compared against digit counts below */
                exp = exp * 10 + (*s - '0');
            }
            s++;
        }
        if (eneg) {
            exp = -exp;
        }
    }
#undef IS_DIGIT
    c->p = s;

    if (!is_float) {
        const ptrdiff_t n = int_end - int_start;
        if (n <= 20) {
            uint64_t v = 0;
            int overflow = 0;
            for (const uint8_t *q = int_start; q < int_end; q++) {
                overflow |= __builtin_mul_overflow(v, (uint64_t)10, &v);
                overflow |= __builtin_add_overflow(v, (uint64_t)(*q - '0'), &v);
            }
            if (!overflow) {
                if (!neg) {
                    return PyLong_FromUnsignedLongLong(v);
                }
                if (v <= (1ULL << 63)) {
                    return PyLong_FromLongLong((long long)(0 - v));
                }
            }
        }
        /* Beyond 64 bits orjson returns the nearest double. */
    }

    /* Collect significant digits: the first 19 in w, the first MAX_DIGITS in buf. */
    char buf[MAX_DIGITS];
    size_t nbuf = 0;
    uint64_t w = 0;
    int nw = 0;
    int64_t q = exp - (frac_end - frac_start); /* exponent of the last digit */
    int64_t dropped = 0;                       /* significant digits not in buf */
    int sticky = 0;
    for (int part = 0; part < 2; part++) {
        const uint8_t *d = part ? frac_start : int_start;
        const uint8_t *de = part ? frac_end : int_end;
        for (; d < de; d++) {
            if (nbuf == 0 && *d == '0') {
                continue;
            }
            if (nbuf < MAX_DIGITS) {
                buf[nbuf++] = (char)*d;
                if (nw < 19) {
                    w = w * 10 + (uint64_t)(*d - '0');
                    nw++;
                }
            }
            else {
                dropped++;
                sticky |= *d != '0';
            }
        }
    }
    uint64_t bits = 0;
    if (w != 0) {
        const int64_t total = (int64_t)nbuf + dropped;
        const int64_t qw = q + (total - nw); /* value is w.xxx * 10**qw */
        bits = br_eisel_lemire(w, qw);
        /* The true value lies in [w, w + 1) * 10**qw, so the result is this double or the next. */
        if (total > nw && bits != br_eisel_lemire(w + 1, qw)) {
            const int order = compare_to_midpoint(buf, nbuf, q + dropped, bits);
            bits += order > 0 || (order == 0 && (sticky || (bits & 1)));
        }
        if (bits == BR_INF_BITS) {
            return br_fail(c, BR_E_INF, start);
        }
    }
    return PyFloat_FromDouble(br_make_double(bits | (uint64_t)neg << 63));
}
