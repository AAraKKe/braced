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
        if (br_small_ints[i] == NULL && (br_small_ints[i] = PyLong_FromLong(i)) == NULL) {
            return -1;
        }
    }
    return 0;
}

void br_number_release(void)
{
    for (int i = 0; i < BR_SMALL_INTS; i++) {
        Py_CLEAR(br_small_ints[i]);
    }
    for (int i = 0; i < BR_INT_SLOTS; i++) {
        Py_XDECREF(int_cache[i].obj);
    }
    memset(int_cache, 0, sizeof(int_cache));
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
        int_cache[slot].obj = Py_XNewRef(o);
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

const double br_pow10_f64[16] = {
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15,
};

/* 768 significant digits decide any halfway case; beyond that only "is the rest
 * non-zero" matters. */
#define MAX_DIGITS 800

/* Correctly rounded conversion of digits[0..n) * 10**q. Returns -1 with a Python
 * exception set only if CPython runs out of memory. */
static BR_COLD double exact_double(char *buf, size_t n, int64_t q)
{
    /* Anything outside this range is 0 or infinity whatever the digits are; clamping
     * keeps the exponent printable. */
    if (q > 100000) {
        q = 100000;
    }
    if (q < -100000) {
        q = -100000;
    }
    PyOS_snprintf(buf + n, 24, "e%lld", (long long)q);
    char *endptr;
    return PyOS_string_to_double(buf, &endptr, NULL);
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
    char buf[MAX_DIGITS + 32];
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
    double d;
    if (w == 0) {
        d = 0.0;
    }
    else {
        const int64_t total = (int64_t)nbuf + dropped;
        const int64_t qw = q + (total - nw); /* value is w.xxx * 10**qw */
        d = br_eisel_lemire(w, qw);
        if (total > nw && !isnan(d)) {
            /* The true value lies in [w, w + 1) * 10**qw. */
            if (d != br_eisel_lemire(w + 1, qw)) {
                d = NAN;
            }
        }
        if (isnan(d)) {
            int64_t qb = q + dropped;
            if (sticky) {
                buf[nbuf++] = '1';
                qb--;
            }
            d = exact_double(buf, nbuf, qb);
            if (d == -1.0 && PyErr_Occurred()) {
                return NULL;
            }
        }
        if (isinf(d)) {
            return br_fail(c, BR_E_INF, start);
        }
    }
    return PyFloat_FromDouble(neg ? -d : d);
}
