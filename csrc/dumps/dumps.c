/* braced.dumps: type dispatch, containers, `default`, argument parsing.
 *
 * No raw buffer writes happen here except single bytes inside a BR_RESERVE()d token.
 *
 * Reference rules. Functions marked
 * BR_MAY_RUN_PYTHON can execute arbitrary Python code, including code that mutates or frees any
 * object reachable from the input:
 *   - exact str, int, float, bool and None are leaves: writing them never runs Python, so they
 *     are used borrowed;
 *   - every other value is kept alive by a strong reference while it is written, taken by the
 *     function that writes it; this also covers the container being iterated;
 *   - after a BR_MAY_RUN_PYTHON call nothing borrowed is reused: lists re-read size and items,
 *     dicts are checked for a size change before PyDict_Next runs again. Dropping the child's
 *     reference counts as such a call (finalizers), so the checks come after the Py_DECREF.
 *
 * Errors: a function returns NULL with a Python exception set. */
#include "fmt_float.h"
#include "fmt_int.h"
#include "str_encode.h"
#include "str_escape.h"
#include "writer.h"
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <pthread.h>
#endif
#if defined(__linux__) && !defined(__GLIBC__)
#include <sys/resource.h>
#include <sys/syscall.h>
#include <unistd.h>
#endif

#define BR_MAY_RUN_PYTHON /* documentation marker */

#define BR_MAX_DEFAULT_CALLS 255
#define BR_STRICT_INT_MAX 9007199254740991ll

typedef struct {
    uint64_t prefix; /* first 8 UTF-8 bytes, big-endian: decides most comparisons */
    PyObject *key;   /* owned */
    PyObject *value; /* owned */
} sort_item;

typedef struct {
    br_writer w;
    PyObject *default_; /* owned by br_dumps(), or NULL */
    unsigned opts;
    int depth;          /* open containers */
    int default_calls;  /* nested default() results being written */
    /* The lowest address of the thread's stack, and how much of it to leave. Never added up: the stack of a 32-bit
     * program can end so close to 4 GiB that the sum wraps around. Not _Thread_local: if there is no memory for that,
     * the first use in a thread ends the process on some systems. */
    uintptr_t stack_end; /* 0: not asked yet; UINTPTR_MAX: unknown */
    size_t stack_reserve;
    /* OPT_SORT_KEYS: stack of snapshots, one run per open dict */
    sort_item *items;
    size_t nitems, capitems;
} ser;

enum { COMPACT = 0, PRETTY = 1 };

/* Non-leaf values; all BR_MAY_RUN_PYTHON, and all hold a reference to `o` while they run. */
static uint8_t *write_list_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre);
static uint8_t *write_list_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre);
static uint8_t *write_dict_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre);
static uint8_t *write_dict_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre);
static uint8_t *write_other_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre);
static uint8_t *write_other_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre);

/* ---- errors ------------------------------------------------------------ */

static BR_COLD uint8_t *fail(const char *msg)
{
    PyErr_SetString(br_JSONEncodeError, msg);
    return NULL;
}

/* Raise "Type is not JSON serializable: X"; a pending exception becomes its __cause__. */
static BR_COLD uint8_t *fail_type(PyObject *o)
{
#if PY_VERSION_HEX >= 0x030C0000
    PyObject *cause = PyErr_GetRaisedException();
    PyErr_Format(br_JSONEncodeError, "Type is not JSON serializable: %s", Py_TYPE(o)->tp_name);
    if (cause != NULL) {
        PyObject *exc = PyErr_GetRaisedException();
        PyException_SetCause(exc, cause); /* steals cause */
        PyErr_SetRaisedException(exc);
    }
#else
    PyObject *ct, *cv, *ctb;
    PyErr_Fetch(&ct, &cv, &ctb);
    if (ct != NULL) {
        PyErr_NormalizeException(&ct, &cv, &ctb);
        if (ctb != NULL && cv != NULL) {
            PyException_SetTraceback(cv, ctb);
        }
    }
    PyErr_Format(br_JSONEncodeError, "Type is not JSON serializable: %s", Py_TYPE(o)->tp_name);
    if (cv != NULL) {
        PyObject *t, *v, *tb;
        PyErr_Fetch(&t, &v, &tb);
        PyErr_NormalizeException(&t, &v, &tb);
        PyException_SetCause(v, Py_NewRef(cv)); /* steals the new reference */
        PyErr_Restore(t, v, tb);
    }
    Py_XDECREF(ct);
    Py_XDECREF(cv);
    Py_XDECREF(ctb);
#endif
    return NULL;
}

/* ---- scalars ----------------------------------------------------------- */

/* The rest of a string with something to escape, and the closing quote. Long strings go out in
 * bounded chunks, each its own reservation. */
static BR_NOINLINE uint8_t *write_str_dirty(ser *s, uint8_t *p, const uint8_t *str, size_t n)
{
    enum { CHUNK = 1024 };
    while (n > CHUNK) {
        BR_RESERVE(&s->w, p, BR_ESCAPE_BOUND(CHUNK));
        p = br_escape(p, str, CHUNK);
        BR_COMMIT(&s->w, p);
        str += CHUNK;
        n -= CHUNK;
    }
    BR_RESERVE(&s->w, p, BR_ESCAPE_BOUND(n) + 1);
    p = br_escape(p, str, n);
    *p++ = '"';
    BR_COMMIT(&s->w, p);
    return p;
}

/* str is UTF-8 or ASCII */
BR_INLINE uint8_t *write_utf8(ser *s, uint8_t *p, const uint8_t *str, size_t n, uint8_t pre)
{
    if (BR_LIKELY(n < 16)) {
        BR_RESERVE(&s->w, p, 2 + BR_ESCAPE_BOUND(15) + 1);
        p = br_put_prefix(p, pre);
        *p++ = '"';
        if (BR_LIKELY(br_copy_short(p, str, n))) {
            p += n;
        } else {
            p = br_escape_bytes(p, str, n);
        }
        *p++ = '"';
        BR_COMMIT(&s->w, p);
        return p;
    }
    size_t need;
    if (BR_UNLIKELY(__builtin_add_overflow(n, 3, &need))) {
        PyErr_NoMemory();
        return NULL;
    }
    BR_RESERVE(&s->w, p, need);
    p = br_put_prefix(p, pre);
    *p++ = '"';
    size_t clean = br_copy_clean(p, str, n);
    if (BR_LIKELY(clean == n)) {
        p += n;
        *p++ = '"';
        BR_COMMIT(&s->w, p);
        return p;
    }
    clean &= ~(size_t)15; /* keep at least 16 bytes when the tail allows it */
    if (n - clean < 16) {
        clean = n - 16;
    }
    p += clean;
    BR_COMMIT(&s->w, p);
    return write_str_dirty(s, p, str + clean, n - clean);
}

static const char surrogate_msg[] = "str is not valid UTF-8: surrogates not allowed";

/* The UTF-8 form CPython cached on this compact non-ASCII str, if any. Never creates one: PyUnicode_AsUTF8AndSize
 * would attach a copy to the caller's object for its lifetime (OPT_CACHE_UTF8 asks for that). */
BR_INLINE const uint8_t *cached_utf8(PyObject *o, size_t *n)
{
#if defined(Py_GIL_DISABLED)
    return NULL;
#else
    const PyCompactUnicodeObject *u = (const PyCompactUnicodeObject *)o;
    *n = (size_t)u->utf8_length;
    return (const uint8_t *)u->utf8;
#endif
}

static int has_surrogate(PyObject *str);

/* A str that is not ASCII and has no cached UTF-8. */
static BR_NOINLINE uint8_t *write_str_encode(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
    enum { CHUNK = 1024 };
#if PY_VERSION_HEX < 0x030C0000
    if (PyUnicode_READY(o) < 0) {
        return NULL;
    }
#endif
    const int kind = (int)PyUnicode_KIND(o);
    const void *data = PyUnicode_DATA(o);
    const size_t n = (size_t)PyUnicode_GET_LENGTH(o);
    if (PyUnicode_IS_ASCII(o)) { /* legacy, non-compact */
        return write_utf8(s, p, data, n, pre);
    }
    if (BR_UNLIKELY(s->opts & BR_OPT_CACHE_UTF8)) {
        /* Look for surrogates first: for them CPython would call the "strict" error handler,
         * which users can replace by Python code. All that can go wrong then is a lack of
         * memory. */
        if (has_surrogate(o)) {
            return fail(surrogate_msg);
        }
        Py_ssize_t len;
        const char *str = PyUnicode_AsUTF8AndSize(o, &len);
        return str == NULL ? NULL : write_utf8(s, p, (const uint8_t *)str, (size_t)len, pre);
    }
    BR_RESERVE(&s->w, p, 2);
    p = br_put_prefix(p, pre);
    *p++ = '"';
    BR_COMMIT(&s->w, p);
    for (size_t i = 0; i < n;) {
        size_t c = n - i < CHUNK ? n - i : CHUNK;
        BR_RESERVE(&s->w, p, BR_ESCAPE_BOUND(c));
        switch (kind) {
        case PyUnicode_1BYTE_KIND: p = br_encode_ucs1(p, (const Py_UCS1 *)data + i, c); break;
        case PyUnicode_2BYTE_KIND: p = br_encode_ucs2(p, (const Py_UCS2 *)data + i, c); break;
        default:                   p = br_encode_ucs4(p, (const Py_UCS4 *)data + i, c); break;
        }
        if (BR_UNLIKELY(p == NULL)) {
            return fail(surrogate_msg);
        }
        BR_COMMIT(&s->w, p);
        i += c;
    }
    BR_RESERVE(&s->w, p, 1);
    *p++ = '"';
    BR_COMMIT(&s->w, p);
    return p;
}

BR_INLINE uint8_t *write_str(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
    const uint8_t *str;
    size_t n;
    if (BR_LIKELY(PyUnicode_IS_COMPACT_ASCII(o))) {
        str = PyUnicode_1BYTE_DATA(o);
        n = (size_t)PyUnicode_GET_LENGTH(o);
    } else if (!PyUnicode_IS_COMPACT(o) || (str = cached_utf8(o, &n)) == NULL) {
        return write_str_encode(s, p, o, pre);
    }
    return write_utf8(s, p, str, n, pre);
}

static BR_NOINLINE uint8_t *write_int_big(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
    int overflow;
    uint64_t u;
    int neg = 0;
#if SIZEOF_LONG == 8
    long v = PyLong_AsLongAndOverflow(o, &overflow);
#else
    long long v = PyLong_AsLongLongAndOverflow(o, &overflow);
#endif
    if (BR_LIKELY(overflow == 0)) {
        if (v == -1 && PyErr_Occurred()) {
            return NULL;
        }
        neg = v < 0;
        u = neg ? 0 - (uint64_t)v : (uint64_t)v;
    } else if (overflow > 0) {
        unsigned long long big = PyLong_AsUnsignedLongLong(o);
        if (big == (unsigned long long)-1 && PyErr_Occurred()) {
            PyErr_Clear();
            return fail("Integer exceeds 64-bit range");
        }
        u = big;
    } else {
        return fail("Integer exceeds 64-bit range");
    }
    if (BR_UNLIKELY((s->opts & BR_OPT_STRICT_INTEGER) && u > (uint64_t)BR_STRICT_INT_MAX)) {
        return fail("Integer exceeds 53-bit range");
    }
    BR_RESERVE(&s->w, p, 1 + BR_MAX_INT);
    p = br_put_prefix(p, pre);
    *p = '-';
    p = br_fmt_u64(p + neg, u);
    BR_COMMIT(&s->w, p);
    return p;
}

BR_INLINE uint8_t *write_int(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
#if PY_VERSION_HEX >= 0x030C0000
    if (BR_LIKELY(PyUnstable_Long_IsCompact((const PyLongObject *)o))) {
        int64_t v = PyUnstable_Long_CompactValue((const PyLongObject *)o);
        BR_RESERVE(&s->w, p, 1 + BR_MAX_INT);
        p = br_put_prefix(p, pre);
        p = br_fmt_i64(p, v);
        BR_COMMIT(&s->w, p);
        return p;
    }
#endif
    return write_int_big(s, p, o, pre);
}

BR_INLINE uint8_t *write_float(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
    double v = PyFloat_AS_DOUBLE(o);
    BR_RESERVE(&s->w, p, 1 + BR_MAX_FLOAT);
    p = br_put_prefix(p, pre);
    if (BR_LIKELY(v - v == 0)) { /* finite */
        p = br_fmt_double(p, v);
    } else {
        memcpy(p, "null", 4);
        p += 4;
    }
    BR_COMMIT(&s->w, p);
    return p;
}

/* o is None, True or False. Branch-free on which one it is. */
BR_INLINE uint8_t *write_const(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
    static const char text[3][8] = {"null", "true", "false"};
    unsigned i = (unsigned)(o == Py_True) | (unsigned)(o == Py_False) << 1;
    BR_RESERVE(&s->w, p, 1 + 8);
    p = br_put_prefix(p, pre);
    memcpy(p, text[i], 8);
    p += 4 + (i >> 1);
    BR_COMMIT(&s->w, p);
    return p;
}

/* ---- containers -------------------------------------------------------- */

BR_INLINE uint8_t *put_char(ser *s, uint8_t *p, uint8_t c)
{
    BR_RESERVE(&s->w, p, 1);
    *p++ = c;
    BR_COMMIT(&s->w, p);
    return p;
}

BR_INLINE uint8_t *put_empty(ser *s, uint8_t *p, uint8_t pre, const char *two)
{
    if (BR_UNLIKELY(s->depth >= BR_DUMPS_MAX_DEPTH)) { /* as orjson: applies to these too */
        return fail("Recursion limit reached");
    }
    BR_RESERVE(&s->w, p, 3);
    p = br_put_prefix(p, pre);
    memcpy(p, two, 2);
    p += 2;
    BR_COMMIT(&s->w, p);
    return p;
}

/* Any value. BR_MAY_RUN_PYTHON iff the value is not a leaf; *leaf reports which. */
BR_INLINE uint8_t *write_value(ser *s, uint8_t *p, PyObject *o, uint8_t pre, const int mode,
                               int *leaf)
{
    PyTypeObject *t = Py_TYPE(o);
    *leaf = 1;
    if (t == &PyUnicode_Type) {
        return write_str(s, p, o, pre);
    }
    if (t == &PyLong_Type) {
        return write_int(s, p, o, pre);
    }
    if (o == Py_None || t == &PyBool_Type) {
        return write_const(s, p, o, pre);
    }
    if (t == &PyFloat_Type) {
        return write_float(s, p, o, pre);
    }
    *leaf = 0;
    if (t == &PyDict_Type) {
        if (PyDict_GET_SIZE(o) == 0) {
            return put_empty(s, p, pre, "{}");
        }
        return mode == COMPACT ? write_dict_c(s, p, o, pre) : write_dict_p(s, p, o, pre);
    }
    if (t == &PyList_Type) {
        if (PyList_GET_SIZE(o) == 0) {
            return put_empty(s, p, pre, "[]");
        }
        return mode == COMPACT ? write_list_c(s, p, o, pre) : write_list_p(s, p, o, pre);
    }
    return mode == COMPACT ? write_other_c(s, p, o, pre) : write_other_p(s, p, o, pre);
}

/* Pretty mode: newline and indentation for the current depth, after an optional `first` byte.
 * The last space is left to the caller, as the prefix byte of the next value. */
static BR_NOINLINE uint8_t *put_newline(ser *s, uint8_t *p, uint8_t first, int spaces)
{
    BR_RESERVE(&s->w, p, 2 + (size_t)spaces);
    p = br_put_prefix(p, first);
    *p++ = '\n';
    memset(p, ' ', (size_t)spaces);
    p += spaces;
    BR_COMMIT(&s->w, p);
    return p;
}

static int stack_exhausted(ser *s);

/* Opens a non-empty container and takes a reference to it for the duration. Enforces the depth
 * limit and checks the C stack every 16 levels: a frame here is small, but `default` can nest
 * dumps() calls inside each other, and a sanitizer makes it several times larger. Pair with leave(). */
BR_INLINE int enter(ser *s, PyObject *o)
{
    if (BR_UNLIKELY(s->depth >= BR_DUMPS_MAX_DEPTH)) {
        fail("Recursion limit reached");
        return -1;
    }
    if (BR_UNLIKELY((s->depth & 15) == 15) && (stack_exhausted(s) || Py_EnterRecursiveCall(" in braced.dumps"))) {
        return -1;
    }
    s->depth++;
    Py_INCREF(o);
    return 0;
}

BR_INLINE void leave(ser *s, PyObject *o)
{
    s->depth--;
#if PY_VERSION_HEX < 0x030E0000 /* a plain stack-pointer check since 3.14, nothing to undo */
    if (BR_UNLIKELY((s->depth & 15) == 15)) {
        Py_LeaveRecursiveCall();
    }
#endif
    Py_DECREF(o);
}

/* One array element. `c` is '[' before the first element and ',' before the others. */
#define WRITE_ELEMENT(item)                                            \
    do {                                                               \
        int leaf;                                                      \
        if (mode == PRETTY) {                                          \
            p = put_newline(s, p, c, 2 * s->depth - 1);                \
            if (BR_UNLIKELY(p == NULL)) goto done;                     \
            p = write_value(s, p, (item), ' ', mode, &leaf);           \
        } else {                                                       \
            p = write_value(s, p, (item), c, mode, &leaf);             \
        }                                                              \
        if (BR_UNLIKELY(p == NULL)) goto done;                         \
        c = ',';                                                       \
    } while (0)

BR_INLINE uint8_t *write_close(ser *s, uint8_t *p, uint8_t c, const int mode)
{
    if (mode == PRETTY) {
        p = put_newline(s, p, 0, 2 * (s->depth - 1));
        if (BR_UNLIKELY(p == NULL)) {
            return NULL;
        }
    }
    return put_char(s, p, c);
}

/* BR_MAY_RUN_PYTHON. Not empty.
 * At most the initial number of elements is written, so a `default` that keeps appending cannot
 * loop forever; a list that shrinks just ends early. */
BR_INLINE uint8_t *write_list(ser *s, uint8_t *p, PyObject *list, uint8_t pre, const int mode)
{
    const Py_ssize_t n = PyList_GET_SIZE(list);
    uint8_t c = '[';
    if (BR_UNLIKELY(enter(s, list) < 0)) {
        return NULL;
    }
    if (pre != 0) {
        p = put_char(s, p, pre);
        if (BR_UNLIKELY(p == NULL)) goto done;
    }
    for (Py_ssize_t i = 0; i < n && i < PyList_GET_SIZE(list); i++) {
        WRITE_ELEMENT(PyList_GET_ITEM(list, i));
    }
    p = write_close(s, p, ']', mode);
done:
    leave(s, list);
    return p;
}

/* BR_MAY_RUN_PYTHON. Not empty. Tuples are immutable and own their items. */
BR_INLINE uint8_t *write_tuple(ser *s, uint8_t *p, PyObject *tuple, uint8_t pre, const int mode)
{
    const Py_ssize_t n = PyTuple_GET_SIZE(tuple);
    uint8_t c = '[';
    if (BR_UNLIKELY(enter(s, tuple) < 0)) {
        return NULL;
    }
    if (pre != 0) {
        p = put_char(s, p, pre);
        if (BR_UNLIKELY(p == NULL)) goto done;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        WRITE_ELEMENT(PyTuple_GET_ITEM(tuple, i));
    }
    p = write_close(s, p, ']', mode);
done:
    leave(s, tuple);
    return p;
}

static BR_COLD uint8_t *fail_key(ser *s)
{
    return fail(s->opts & BR_OPT_NON_STR_KEYS
                    ? "Dict key must a type serializable with OPT_NON_STR_KEYS"
                    : "Dict key must be str");
}

/* One dict entry. The key is fully written before the value, so nothing borrowed from the dict
 * is used after the value has run Python code. */
BR_INLINE uint8_t *write_pair(ser *s, uint8_t *p, PyObject *key, PyObject *value, uint8_t c,
                              const int mode, int *leaf)
{
    if (BR_UNLIKELY(!PyUnicode_CheckExact(key))) {
        return fail_key(s);
    }
    if (mode == PRETTY) {
        p = put_newline(s, p, c, 2 * s->depth - 1);
        if (BR_UNLIKELY(p == NULL)) {
            return NULL;
        }
        p = write_str(s, p, key, ' ');
        if (BR_UNLIKELY(p == NULL)) {
            return NULL;
        }
        p = put_char(s, p, ':');
        if (BR_UNLIKELY(p == NULL)) {
            return NULL;
        }
        return write_value(s, p, value, ' ', mode, leaf);
    }
    p = write_str(s, p, key, c);
    if (BR_UNLIKELY(p == NULL)) {
        return NULL;
    }
    return write_value(s, p, value, ':', mode, leaf);
}

static BR_COLD uint8_t *fail_mutated(void)
{
    PyErr_SetString(PyExc_RuntimeError, "dictionary changed size during iteration");
    return NULL;
}

/* ---- OPT_SORT_KEYS ---- */

static int has_surrogate(PyObject *str)
{
    const Py_ssize_t n = PyUnicode_GET_LENGTH(str);
    if (PyUnicode_KIND(str) == PyUnicode_2BYTE_KIND) {
        const Py_UCS2 *d = PyUnicode_2BYTE_DATA(str);
        for (Py_ssize_t i = 0; i < n; i++) {
            if ((d[i] & 0xf800) == 0xd800) return 1;
        }
    } else if (PyUnicode_KIND(str) == PyUnicode_4BYTE_KIND) {
        const Py_UCS4 *d = PyUnicode_4BYTE_DATA(str);
        for (Py_ssize_t i = 0; i < n; i++) {
            if ((d[i] & 0xfffff800) == 0xd800) return 1;
        }
    }
    return 0;
}

/* First 8 bytes of the UTF-8 form, zero padded, as a big-endian number. UTF-8 sorts like code
 * points, so comparing prefixes agrees with PyUnicode_Compare whenever they differ. */
static uint64_t key_prefix(PyObject *str)
{
    const Py_ssize_t n = PyUnicode_GET_LENGTH(str);
    uint64_t r = 0;
    int have = 0;
    if (PyUnicode_IS_ASCII(str)) {
        const uint8_t *d = PyUnicode_1BYTE_DATA(str);
        for (; have < 8 && have < n; have++) {
            r = r << 8 | d[have];
        }
    } else {
        const int kind = (int)PyUnicode_KIND(str);
        const void *data = PyUnicode_DATA(str);
        for (Py_ssize_t i = 0; have < 8 && i < n; i++) {
            uint8_t b[4];
            uint32_t c = PyUnicode_READ(kind, data, i);
            uint8_t *e = c < 0x80      ? (b[0] = (uint8_t)c, b + 1)
                         : c < 0x800   ? br_put_utf8_2(b, c)
                         : c < 0x10000 ? br_put_utf8_3(b, c)
                                       : br_put_utf8_4(b, c);
            for (uint8_t *q = b; q < e && have < 8; q++, have++) {
                r = r << 8 | *q;
            }
        }
    }
    return have == 0 ? 0 : r << (8 * (8 - have));
}

static int item_less(const sort_item *a, const sort_item *b)
{
    if (a->prefix != b->prefix) {
        return a->prefix < b->prefix;
    }
    return PyUnicode_Compare(a->key, b->key) < 0; /* exact, ready strs: cannot fail */
}

static int item_cmp(const void *a, const void *b)
{
    return item_less(a, b) ? -1 : item_less(b, a);
}

static void sort_items(sort_item *v, size_t n)
{
    if (n > 24) {
        qsort(v, n, sizeof *v, item_cmp);
        return;
    }
    for (size_t i = 1; i < n; i++) {
        sort_item x = v[i];
        size_t j = i;
        for (; j > 0 && item_less(&x, &v[j - 1]); j--) {
            v[j] = v[j - 1];
        }
        v[j] = x;
    }
}

static void pop_items(ser *s, size_t base)
{
    while (s->nitems > base) {
        sort_item it = s->items[--s->nitems];
        Py_DECREF(it.key);   /* may run finalizers; `s` is already consistent */
        Py_DECREF(it.value);
    }
}

/* Push the dict's entries, all strongly referenced, and sort them. Does not run Python. */
static int push_sorted(ser *s, PyObject *dict, Py_ssize_t n)
{
    size_t base = s->nitems, need;
    if (__builtin_add_overflow(base, (size_t)n, &need)) {
        PyErr_NoMemory();
        return -1;
    }
    if (need > s->capitems) {
        size_t cap = need < SIZE_MAX / 2 ? need * 2 : need;
        size_t bytes;
        sort_item *v = NULL;
        if (!__builtin_mul_overflow(cap, sizeof *v, &bytes)) {
            v = PyMem_Realloc(s->items, bytes);
        }
        if (v == NULL) {
            PyErr_NoMemory();
            return -1;
        }
        s->items = v;
        s->capitems = cap;
    }
    PyObject *key, *value;
    Py_ssize_t pos = 0;
    while (s->nitems < need && PyDict_Next(dict, &pos, &key, &value)) {
        if (BR_UNLIKELY(!PyUnicode_CheckExact(key))) {
            fail_key(s);
            return -1;
        }
#if PY_VERSION_HEX < 0x030C0000
        if (PyUnicode_READY(key) < 0) {
            return -1;
        }
#endif
        if (BR_UNLIKELY(!PyUnicode_IS_ASCII(key) && has_surrogate(key))) {
            fail(surrogate_msg);
            return -1;
        }
        s->items[s->nitems++] =
            (sort_item){key_prefix(key), Py_NewRef(key), Py_NewRef(value)};
    }
    sort_items(s->items + base, s->nitems - base);
    return 0;
}

/* BR_MAY_RUN_PYTHON. Works on a snapshot, so changes to the dict made meanwhile are not seen. */
BR_INLINE uint8_t *write_dict_sorted(ser *s, uint8_t *p, PyObject *dict, Py_ssize_t n,
                                     const int mode)
{
    const size_t base = s->nitems;
    uint8_t c = '{';
    int leaf;
    if (push_sorted(s, dict, n) < 0) {
        p = NULL;
    } else {
        const size_t end = s->nitems;
        for (size_t i = base; i < end; i++) {
            sort_item it = s->items[i]; /* re-read: nested dicts can move the array */
            p = write_pair(s, p, it.key, it.value, c, mode, &leaf);
            if (BR_UNLIKELY(p == NULL)) {
                break;
            }
            c = ',';
        }
    }
    if (p != NULL) {
        pop_items(s, base);
    } /* else br_dumps() drops everything, with the exception saved */
    return p;
}

/* BR_MAY_RUN_PYTHON. Not empty. */
BR_INLINE uint8_t *write_dict(ser *s, uint8_t *p, PyObject *dict, uint8_t pre, const int mode)
{
    const Py_ssize_t n = PyDict_GET_SIZE(dict);
    if (BR_UNLIKELY(enter(s, dict) < 0)) {
        return NULL;
    }
    if (pre != 0) {
        p = put_char(s, p, pre);
        if (BR_UNLIKELY(p == NULL)) goto done;
    }
    if (BR_UNLIKELY(s->opts & BR_OPT_SORT_KEYS)) {
        p = write_dict_sorted(s, p, dict, n, mode);
        if (p == NULL) goto done;
    } else {
        /* At most n entries: spares the final PyDict_Next call, and bounds the loop if a
         * `default` keeps replacing entries. */
        PyObject *key, *value;
        Py_ssize_t pos = 0;
        uint8_t c = '{';
        for (Py_ssize_t left = n; left > 0 && PyDict_Next(dict, &pos, &key, &value); left--) {
            int leaf = 1;
            p = write_pair(s, p, key, value, c, mode, &leaf);
            if (BR_UNLIKELY(p == NULL)) goto done;
            c = ',';
            if (!leaf && BR_UNLIKELY(PyDict_GET_SIZE(dict) != n)) {
                p = fail_mutated();
                goto done;
            }
        }
    }
    p = write_close(s, p, '}', mode);
done:
    leave(s, dict);
    return p;
}

/* Instantiations: one real function per container kind and mode. */
static BR_NOINLINE uint8_t *write_list_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_list(s, p, o, pre, COMPACT); }
static BR_NOINLINE uint8_t *write_list_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_list(s, p, o, pre, PRETTY); }
static BR_NOINLINE uint8_t *write_dict_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_dict(s, p, o, pre, COMPACT); }
static BR_NOINLINE uint8_t *write_dict_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_dict(s, p, o, pre, PRETTY); }
static BR_NOINLINE uint8_t *write_tuple_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_tuple(s, p, o, pre, COMPACT); }
static BR_NOINLINE uint8_t *write_tuple_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_tuple(s, p, o, pre, PRETTY); }

/* ---- everything else --------------------------------------------------- */

static uint8_t *write_raw(ser *s, uint8_t *p, const char *data, Py_ssize_t n, uint8_t pre)
{
    size_t need;
    if (__builtin_add_overflow((size_t)n, 1, &need)) {
        PyErr_NoMemory();
        return NULL;
    }
    BR_RESERVE(&s->w, p, need);
    p = br_put_prefix(p, pre);
    memcpy(p, data, (size_t)n);
    p += n;
    BR_COMMIT(&s->w, p);
    return p;
}

static BR_NOINLINE uint8_t *write_fragment(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{
    PyObject *c = ((br_Fragment *)o)->contents; /* read-only member, alive as long as o */
    if (c != NULL && PyBytes_CheckExact(c)) {
        return write_raw(s, p, PyBytes_AS_STRING(c), PyBytes_GET_SIZE(c), pre);
    }
    if (c != NULL && PyUnicode_CheckExact(c)) {
        if (PyUnicode_IS_COMPACT_ASCII(c)) {
            return write_raw(s, p, (const char *)PyUnicode_1BYTE_DATA(c),
                             PyUnicode_GET_LENGTH(c), pre);
        }
        PyObject *b = PyUnicode_AsUTF8String(c);
        if (b == NULL) {
            if (!PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) {
                return NULL;
            }
            PyErr_Clear();
            return fail(surrogate_msg);
        }
        p = write_raw(s, p, PyBytes_AS_STRING(b), PyBytes_GET_SIZE(b), pre);
        Py_DECREF(b);
        return p;
    }
    return fail("braced.Fragment's content is not of type bytes or str");
}

/* Nesting and re-entrant `default` callbacks are bounded by what is left of this thread's stack. Before
 * 3.14 Py_EnterRecursiveCall() counts calls, whatever the size of the stack; since then it looks at the
 * stack pointer but leaves less room than one nested dumps() can need (~60 KiB). */
#define BR_STACK_RESERVE_MIN ((size_t)128 << 10)
#define BR_STACK_RESERVE_MAX ((size_t)1 << 20)

static BR_COLD void find_stack_end(ser *s)
{
    uintptr_t low = 0;
    size_t size = 0, unusable = 0;
#if defined(_WIN32)
    ULONG_PTR bottom, top;
    ULONG guarantee = 0; /* asks for the current one; it and three guard pages cannot be used */
    GetCurrentThreadStackLimits(&bottom, &top);
    SetThreadStackGuarantee(&guarantee);
    low = bottom;
    size = top - bottom;
    unusable = guarantee + 3 * 4096;
#elif defined(__APPLE__)
    pthread_t me = pthread_self();
    size = pthread_get_stacksize_np(me);
    low = (uintptr_t)pthread_get_stackaddr_np(me) - size; /* stackaddr is the highest address */
#elif defined(__linux__)
    pthread_attr_t attr;
    void *addr;
    if (pthread_getattr_np(pthread_self(), &attr) == 0) {
        if (pthread_attr_getstack(&attr, &addr, &size) == 0) {
            low = (uintptr_t)addr;
        }
        pthread_attr_destroy(&attr);
    }
#ifndef __GLIBC__
    /* musl gives the part of the main thread's stack that was used so far. It may grow to the
     * resource limit, and the kernel keeps at least 128 MiB of address space free for that. */
    struct rlimit lim;
    if (low != 0 && syscall(SYS_gettid) == getpid() && getrlimit(RLIMIT_STACK, &lim) == 0) {
        size_t may = lim.rlim_cur < ((rlim_t)128 << 20) ? (size_t)lim.rlim_cur : (size_t)128 << 20;
        size_t more = may > size ? may - size : 0;
        more = more > low - 1 ? low - 1 : more; /* 0 means something else */
        low -= more;
        size += more;
    }
#endif
#endif
    if (low == 0) {
        s->stack_end = UINTPTR_MAX;
        return;
    }
    size_t reserve = size / 8;
    reserve = reserve < BR_STACK_RESERVE_MIN ? BR_STACK_RESERVE_MIN : reserve;
    reserve = reserve > BR_STACK_RESERVE_MAX ? BR_STACK_RESERVE_MAX : reserve;
    s->stack_end = low;
    s->stack_reserve = reserve + unusable;
}

static int stack_exhausted(ser *s)
{
    if (BR_UNLIKELY(s->stack_end == 0)) {
        find_stack_end(s);
    }
    uintptr_t here = (uintptr_t)__builtin_frame_address(0);
    /* On a stack other than the thread's own nothing is known. */
    if (BR_UNLIKELY(here >= s->stack_end && here - s->stack_end < s->stack_reserve)) {
        PyErr_SetString(PyExc_RecursionError, "maximum recursion depth exceeded in braced.dumps");
        return 1;
    }
    return 0;
}

/* BR_MAY_RUN_PYTHON. Holds `o` until it has been reported or replaced by default's result. */
static BR_COLD uint8_t *write_default(ser *s, uint8_t *p, PyObject *o, uint8_t pre, int mode)
{
    if (s->default_ == NULL) {
        return fail_type(o);
    }
    if (s->default_calls == BR_MAX_DEFAULT_CALLS) {
        return fail("default serializer exceeds recursion limit");
    }
    if (Py_EnterRecursiveCall(" in braced.dumps default")) {
        return fail_type(o);
    }
    if (stack_exhausted(s)) {
        Py_LeaveRecursiveCall();
        return fail_type(o);
    }
    s->default_calls++;
    Py_INCREF(o);
    PyObject *r = PyObject_CallOneArg(s->default_, o);
    if (r == NULL) {
        p = fail_type(o);
    } else {
        int leaf;
        p = write_value(s, p, r, pre, mode, &leaf);
        Py_DECREF(r);
    }
    Py_DECREF(o);
    s->default_calls--;
    Py_LeaveRecursiveCall();
    return p;
}

/* Types other than the exact str/int/bool/None/float/list/dict handled on the hot path.
 *
 * Only tuples and Fragment are written here. Dates, UUIDs, enums, dataclasses and subclasses go
 * to `default` like unknown types: the Rust `dumps` is the one that supports them.
 * Handlers that can run Python take their own reference to `o`. BR_MAY_RUN_PYTHON. */
BR_INLINE uint8_t *write_other(ser *s, uint8_t *p, PyObject *o, uint8_t pre, const int mode)
{
    PyTypeObject *t = Py_TYPE(o);
    if (t == &PyTuple_Type) {
        if (PyTuple_GET_SIZE(o) == 0) {
            return put_empty(s, p, pre, "[]");
        }
        return mode == COMPACT ? write_tuple_c(s, p, o, pre) : write_tuple_p(s, p, o, pre);
    }
    if (t == &br_Fragment_Type) {
        return write_fragment(s, p, o, pre);
    }
    return write_default(s, p, o, pre, mode);
}

static BR_NOINLINE uint8_t *write_other_c(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_other(s, p, o, pre, COMPACT); }
static BR_NOINLINE uint8_t *write_other_p(ser *s, uint8_t *p, PyObject *o, uint8_t pre)
{ return write_other(s, p, o, pre, PRETTY); }

/* ---- entry point ------------------------------------------------------- */

static PyObject *str_default, *str_option; /* interned */

int br_dumps_init(void)
{
    /* Not again: other threads may be using them. */
    if (str_default == NULL) {
        str_default = PyUnicode_InternFromString("default");
    }
    if (str_default != NULL && str_option == NULL) {
        str_option = PyUnicode_InternFromString("option");
    }
    return str_option == NULL ? -1 : 0;
}

void br_dumps_forget(void)
{
    str_default = str_option = NULL;
}

static int keyword_is(PyObject *name, PyObject *interned, const char *text)
{
    return name == interned || PyUnicode_CompareWithASCIIString(name, text) == 0;
}

/* Cold half of argument handling. Returns 0, or -1 with an exception set. */
static BR_COLD int parse_kwnames(PyObject *const *args, Py_ssize_t nargs, PyObject *kwnames,
                                 PyObject **dflt, PyObject **option)
{
    const Py_ssize_t nkw = PyTuple_GET_SIZE(kwnames);
    for (Py_ssize_t i = 0; i < nkw; i++) {
        PyObject *name = PyTuple_GET_ITEM(kwnames, i);
        if (keyword_is(name, str_option, "option")) {
            if (nargs >= 3) {
                fail("dumps() got multiple values for argument: 'option'");
                return -1;
            }
            *option = args[nargs + i];
        } else if (keyword_is(name, str_default, "default")) {
            if (nargs >= 2) {
                fail("dumps() got multiple values for argument: 'default'");
                return -1;
            }
            *dflt = args[nargs + i];
        } else {
            fail("dumps() got an unexpected keyword argument");
            return -1;
        }
    }
    return 0;
}

static int parse_option(PyObject *option, unsigned *opts)
{
    if (option == NULL || option == Py_None) {
        return 0;
    }
    if (PyLong_CheckExact(option)) {
        int overflow;
        long v = PyLong_AsLongAndOverflow(option, &overflow);
        if (overflow == 0 && v >= 0 && (v & ~(long)BR_OPT_ALL) == 0) {
            *opts = (unsigned)v;
            return 0;
        }
    }
    fail("Invalid opts");
    return -1;
}

PyObject *br_dumps(PyObject *module, PyObject *const *args, Py_ssize_t nargs, PyObject *kwnames)
{
    PyObject *dflt = NULL, *option = NULL, *result = NULL;
    ser s;

    if (BR_UNLIKELY(nargs == 0)) {
        fail("dumps() missing 1 required positional argument: 'obj'");
        return NULL;
    }
    if (BR_UNLIKELY(nargs > 3)) {
        fail("dumps() takes at most 3 positional arguments");
        return NULL;
    }
    if (nargs >= 2) {
        dflt = args[1];
    }
    if (nargs == 3) {
        option = args[2];
    }
    if (kwnames != NULL && parse_kwnames(args, nargs, kwnames, &dflt, &option) < 0) {
        return NULL;
    }
    s.opts = 0;
    if (option != NULL && parse_option(option, &s.opts) < 0) {
        return NULL;
    }
    s.default_ = dflt == Py_None ? NULL : dflt;
    s.depth = 0;
    s.default_calls = 0;
    s.stack_end = 0;
    s.stack_reserve = 0;
    s.items = NULL;
    s.nitems = s.capitems = 0;

    Py_XINCREF(s.default_);

    uint8_t *p = br_writer_init(&s.w);
    int leaf;
    if (BR_LIKELY(!(s.opts & BR_OPT_INDENT_2))) {
        p = write_value(&s, p, args[0], 0, COMPACT, &leaf);
    } else {
        p = write_value(&s, p, args[0], 0, PRETTY, &leaf);
    }
    if (p != NULL && BR_UNLIKELY(s.opts & BR_OPT_APPEND_NEWLINE)) {
        p = put_char(&s, p, '\n');
    }
    if (BR_LIKELY(p != NULL)) {
        result = br_writer_finish(&s.w, p);
    } else {
        br_writer_abort(&s.w);
        if (s.nitems != 0) {
#if PY_VERSION_HEX >= 0x030C0000
            PyObject *exc = PyErr_GetRaisedException();
            pop_items(&s, 0);
            PyErr_SetRaisedException(exc);
#else
            PyObject *t, *v, *tb;
            PyErr_Fetch(&t, &v, &tb);
            pop_items(&s, 0);
            PyErr_Restore(t, v, tb);
#endif
        }
    }
    PyMem_Free(s.items);
    Py_XDECREF(s.default_);
    return result;
}
