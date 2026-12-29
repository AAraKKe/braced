/* braced loads: the parser. One pass from bytes to Python objects, no DOM.
 *
 * Iterative: open containers live in `frames` (fixed size, one for each level) and
 * their finished children on a value stack of owned references, so a container is
 * built in one step at its closing bracket, when its size is known.
 *
 * Objects start in "shape mode" if that is available: only their values are stacked and the
 * keys are implied by a position in a trie of key sequences (shape.h). Leaving shape mode
 * restores the key, value, key, value, ... layout described here.
 *
 * Every reference on the value stack is owned; on failure all of them are released in
 * one place. Nothing here runs Python code since CPython 3.12: the only objects created
 * or destroyed are exact str, int, float, bool, None, list and dict. (Before, allocating a
 * container may start a garbage collection, hence finalizers, and so may every
 * allocation that fails, because the exception is an object, too. Such code can also put
 * keys with an __eq__ of their own into a dict that is not finished. That is harmless because
 * br_loads holds the input, and all state is per call, except what is in state.h: the caches and the spare
 * value stack. The caches are consistent whenever something is allocated, and after a
 * failure nothing relies on their being as they were before it. The spare stack belongs to
 * one call at a time.)
 *
 * Without the GIL a parse has the br_state for itself, and only the containers can be seen by
 * others: gc.get_objects(), called by another thread, returns them as soon as they exist. For
 * that CPython stops all threads, each at a place where it waits for something or runs bytecode.
 * So a container that is filled without its lock is created last, when the memory for what is in
 * it is there and has its contents (br_list_new, br_dict_new): after that only its fields are set.
 * An allocation in between could wait, because a program can replace the allocators of CPython.
 * Where that is not possible, gc.get_objects() does not find it before (br_list_new_careful).
 * That is also why none is created early. */
#include "parser.h"

#define STACK_INLINE 512
/* RESERVE doubles the stack once, so it can reserve at most what the stack already has. The most it is
 * asked for is the keys of a template and two more. */
_Static_assert(BR_TMPL_MAX + 2 <= STACK_INLINE, "a reservation can be larger than the value stack");
/* So many times a row of small ints, or one of constants, may turn out to be short before the parser stops looking
 * for them. */
#define ROW_CREDIT 32

typedef struct {
    size_t base;     /* value stack index of the first child */
    PyObject *obj;   /* the container itself if created early (owned), see early_object */
    uint32_t *hint;  /* where the size of this container is predicted and recorded */
    uint32_t sized;  /* the size obj was created for */
    uint32_t indent; /* length of the last whitespace run before a child */
    enum { IN_LIST, IN_DICT, IN_NOTHING } kind; /* IN_NOTHING: not a container, but the document */
    br_shape *shape; /* shape state of the enclosing container, see br_parse */
    br_shape *context; /* the node of the key that this container belongs to, or the root: its `sub` predicts the first key */
} frame;

enum { C_BAD = 0, C_STRING, C_NUMBER, C_DICT, C_LIST, C_TRUE, C_FALSE, C_NULL };

static const uint8_t value_class[256] = {
    ['"'] = C_STRING, ['-'] = C_NUMBER, ['0'] = C_NUMBER, ['1'] = C_NUMBER,
    ['2'] = C_NUMBER, ['3'] = C_NUMBER, ['4'] = C_NUMBER, ['5'] = C_NUMBER,
    ['6'] = C_NUMBER, ['7'] = C_NUMBER, ['8'] = C_NUMBER, ['9'] = C_NUMBER,
    ['{'] = C_DICT,   ['['] = C_LIST,   ['t'] = C_TRUE,   ['f'] = C_FALSE,
    ['n'] = C_NULL,
};

/* ---- container construction --------------------------------------------- */

/* Exported private functions, each behind the versions it was checked against, with the
 * public API as the fallback. No struct layouts are assumed here; what needs them is in
 * fastobj.c.
 *   _PyDict_NewPresized(n)           a dict with room for n items
 *   _PyDict_SetItem_Take2(d, k, v)   PyDict_SetItem that consumes k and v, even on error */
#if PY_VERSION_HEX < 0x03100000
#define DICT_NEW(n) ((n) > 5 ? _PyDict_NewPresized(n) : PyDict_New())
#else
#define DICT_NEW(n) PyDict_New()
#endif

#if PY_VERSION_HEX >= 0x030E0000 && PY_VERSION_HEX < 0x03100000
PyAPI_FUNC(int) _PyDict_SetItem_Take2(PyDictObject *, PyObject *, PyObject *);
#define DICT_SET_STEAL(d, k, v) _PyDict_SetItem_Take2((PyDictObject *)(d), (k), (v))
#else
BR_INLINE int DICT_SET_STEAL(PyObject *d, PyObject *k, PyObject *v)
{
    int r = PyDict_SetItem(d, k, v);
    Py_DECREF(k);
    Py_DECREF(v);
    return r;
}
#endif

/* Containers are built at their closing bracket, when their size is known, but a
 * container that holds other containers is *created* before its first one. The garbage
 * collector walks objects in creation order, and a child it meets before its parent looks
 * unreachable at first and has to be moved to another list and back (measured: parents
 * first saves 5-8% of loads on container-heavy documents). A list is created empty and
 * filled at the end. A dict wants its final table size up front, which is predicted from
 * the last dict seen under the same key; a wrong prediction only means the early dict is
 * dropped and an exact one is created.
 *
 * Without the GIL containers are not created early. Other threads could change them before they
 * are filled, see the top of this file, and the collector of these builds has no such order. */
#ifdef Py_GIL_DISABLED
#define EARLY 0
#else
#define EARLY 1
#endif

/* Two dict sizes with equal classes get the same table from DICT_NEW. */
BR_INLINE int dict_class(size_t n)
{
    return n <= 5 ? 0 : 64 - __builtin_clzll((uint64_t)((n * 3 + 1) / 2 - 1));
}

#define EARLY_DICT_MAX 85 /* largest predicted dict (4 KiB table) */
#define EARLY_LIST_APPEND 8 /* from here on one bulk copy beats appending */

#if EARLY
static BR_NOINLINE int early_object(frame *f, int shaped)
{
    if (shaped) {
        /* Needs no size, but before CPython 3.14 a dict is only tracked once something puts
         * a container into it, which br_dict_fill does not do. */
        f->sized = 0;
        f->obj = PyDict_New();
        if (f->obj != NULL && !PyObject_GC_IsTracked(f->obj)) {
            PyObject_GC_Track(f->obj);
        }
    }
    else if (f->kind == IN_DICT) {
        const uint32_t n = *f->hint;
        f->sized = n <= EARLY_DICT_MAX ? n : 0;
        f->obj = DICT_NEW((Py_ssize_t)f->sized);
    }
    else {
        f->obj = PyList_New(0);
    }
    return f->obj == NULL ? -1 : 0;
}
#endif

/* Build the dict of frame f from kv[0..2n) = key, value, key, value, ... consuming
 * every reference, whether it succeeds or not. */
BR_INLINE PyObject *build_dict(frame *f, PyObject **kv, Py_ssize_t n)
{
    PyObject *d = f->obj;
    Py_ssize_t i = 0;
    f->obj = NULL;
    if (d != NULL && BR_UNLIKELY(dict_class(f->sized) != dict_class((size_t)n))) {
        Py_CLEAR(d);
    }
    if (d == NULL) {
        d = DICT_NEW(n);
    }
    *f->hint = n <= EARLY_DICT_MAX ? (uint32_t)n : 0;
    if (BR_LIKELY(d != NULL)) {
        for (; i < n; i++) {
            if (BR_UNLIKELY(DICT_SET_STEAL(d, kv[2 * i], kv[2 * i + 1]) < 0)) {
                i++;
                Py_CLEAR(d);
                break;
            }
        }
    }
    for (; BR_UNLIKELY(i < n); i++) {
        Py_DECREF(kv[2 * i]);
        Py_DECREF(kv[2 * i + 1]);
    }
    return d;
}

/* The same for an object in shape mode: the keys are those of nd, v[0..n) are the values.
 * Consumes the references on success only. */
BR_INLINE PyObject *build_shaped(frame *f, br_shape *nd, PyObject **v)
{
#ifdef Py_GIL_DISABLED
    if (BR_LIKELY(nd->tmpl.keys != NULL)) {
        return br_dict_new(&nd->tmpl, v);
    }
#endif
    PyObject *d = f->obj;
    f->obj = NULL;
    if (d == NULL) {
        d = PyDict_New();
        if (BR_UNLIKELY(d == NULL)) {
            return NULL;
        }
    }
#ifdef Py_GIL_DISABLED
    const int r = br_shape_fill_slow(d, nd, v);
#else
    const int r = BR_LIKELY(nd->tmpl.keys != NULL) ? br_dict_fill(d, &nd->tmpl, v)
                                                   : br_shape_fill_slow(d, nd, v);
#endif
    if (BR_UNLIKELY(r < 0)) {
        Py_CLEAR(d);
    }
    return d;
}

/* Leave shape mode: turn the values base[0..nd->depth) into key, value pairs. */
static BR_NOINLINE void unshape(const br_shape *nd, PyObject **base)
{
    for (; nd->depth != 0; nd = nd->parent) {
        const size_t i = nd->depth - 1;
        base[2 * i + 1] = base[i]; /* i <= 2i: later values have moved already */
        base[2 * i] = Py_NewRef(nd->e.key);
    }
}

/* New list of v[0..n), consuming the references on success only. */
BR_INLINE PyObject *new_list(PyObject **v, Py_ssize_t n)
{
#ifdef Py_GIL_DISABLED
    if (br_fast_list) {
        return br_list_new(v, n);
    }
    if (BR_UNLIKELY(br_careful_lists)) {
        return br_list_new_careful(v, n);
    }
    PyObject *l = PyList_New(n);
#else
    const int fast = br_fast_list; /* once: code that runs in PyList_New can import the module again */
    PyObject *l = PyList_New(fast ? 0 : n);
    if (fast) {
        if (BR_LIKELY(l != NULL) && BR_UNLIKELY(br_list_fill(l, v, n) < 0)) {
            Py_CLEAR(l);
        }
        return l;
    }
#endif
    if (BR_UNLIKELY(l == NULL)) {
        return NULL;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        PyList_SET_ITEM(l, i, v[i]);
    }
    return l;
}

#if EARLY
/* Finish a list whose object was created early. Same contract as new_list. */
static BR_NOINLINE PyObject *finish_early_list(frame *f, PyObject **v, Py_ssize_t n)
{
    PyObject *l = f->obj;
    f->obj = NULL;
    if (br_fast_list) {
        if (BR_UNLIKELY(br_list_fill(l, v, n) < 0)) {
            Py_CLEAR(l);
        }
        return l;
    }
    if (n <= EARLY_LIST_APPEND) {
        for (Py_ssize_t i = 0; i < n; i++) {
            if (BR_UNLIKELY(PyList_Append(l, v[i]) < 0)) {
                Py_DECREF(l);
                return NULL;
            }
        }
        for (Py_ssize_t i = 0; i < n; i++) {
            Py_DECREF(v[i]);
        }
        return l;
    }
    /* Move the items over through the public API (allocates l exactly). */
    PyObject *t = new_list(v, n);
    if (t == NULL) {
        Py_DECREF(l);
        return NULL;
    }
    if (PyList_SetSlice(l, 0, 0, t) < 0) {
        Py_DECREF(l);
        PyErr_Clear(); /* out of memory for the copy; t is already a correct result */
        return t;
    }
    Py_DECREF(t);
    return l;
}
#else
#define finish_early_list(f, v, n) NULL /* f->obj is always NULL */
#endif

/* ---- strings ------------------------------------------------------------ */

/* String value; s is just after the opening quote, 16 readable bytes required. */
BR_INLINE PyObject *parse_string(br_ctx *c, br_cache *cache, const uint8_t *s, const uint8_t **pp)
{
    BR_CHECK(c->lim - s >= 16);
    size_t n = br_plain16(s);
    if (BR_LIKELY(n < 16)) {
        if (BR_LIKELY(s[n] == '"')) {
            *pp = s + n + 1;
            return n != 0 ? br_val_get(cache, s, n) : PyUnicode_New(0, 0);
        }
    }
    else {
        const uint8_t *q = br_skip_run(s + 16, c->lim);
        if (BR_LIKELY(q < c->lim && *q == '"')) {
            *pp = q + 1;
            return br_str_ascii(s, (size_t)(q - s));
        }
        n = (size_t)(q - s);
    }
    PyObject *u = br_string_slow(c, s, s + n, NULL);
    *pp = c->p;
    return u;
}

/* A plain ASCII key of n bytes, without the cache. */
static BR_NOINLINE PyObject *key_uncached(const uint8_t *s, size_t n)
{
    PyObject *k = br_str_ascii(s, n);
    if (BR_UNLIKELY(k != NULL && PyObject_Hash(k) == -1)) { /* fills the hash cache */
        Py_CLEAR(k);
    }
    return k;
}

/* Key not found by prediction. on_stack: values on the stack that belong to this object, a key and
 * a value for each entry. An object with more keys than the cache has slots does not use it: each
 * key would drive out another that is as unlikely to come again. */
static BR_NOINLINE PyObject *parse_key(br_ctx *c, br_cache *cache, const uint8_t *s, br_key_entry **pe, ptrdiff_t on_stack)
{
    BR_CHECK(c->lim - s >= BR_KEY_MAX + 16);
    const uint8_t *q = br_skip_plain(s, s + BR_KEY_MAX + 1);
    br_key_entry *prev = *pe;
    if (BR_LIKELY(*q == '"' && q - s <= BR_KEY_MAX)) {
        c->p = q + 1;
        if (BR_UNLIKELY(on_stack >= 2 * BR_KEY_SLOTS && q != s)) {
            return key_uncached(s, (size_t)(q - s));
        }
        PyObject *k = br_key_get(cache, s, (size_t)(q - s), pe);
        prev->next = (uint32_t)(*pe - cache->keys);
        return k;
    }
    /* Long, non-ASCII or escaped. */
    Py_ssize_t n;
    PyObject *k = br_string_slow(c, s, br_skip_run(q, c->lim), &n);
    if (BR_UNLIKELY(k == NULL)) {
        return NULL;
    }
    if (n >= 0 && n <= BR_KEY_MAX) {
        /* Cacheable by its raw bytes (the prediction will then skip the decoding). */
        br_key_entry *e = &cache->keys[br_key_slot(cache->seed, s, (size_t)n)];
        prev->next = (uint32_t)(e - cache->keys);
        *pe = e;
        return br_key_insert(e, s, (size_t)n, k);
    }
    if (PyObject_Hash(k) == -1) { /* fills the hash cache */
        Py_DECREF(k);
        return NULL;
    }
    return k;
}

/* ---- errors ------------------------------------------------------------- */

/* A literal or value did not match at p. A proper prefix of a literal cut off by the
 * end of input is an "unexpected end", anything else is reported at p. */
static BR_COLD void fail_value(br_ctx *c, const uint8_t *p)
{
    static const char *const lit[] = {"true", "false", "null"};
    for (int i = 0; i < 3; i++) {
        size_t n = (size_t)(c->end - p);
        if (n < strlen(lit[i]) && memcmp(p, lit[i], n) == 0) {
            br_fail(c, BR_E_EOF, c->end);
            return;
        }
    }
    br_fail(c, *p == 't' ? BR_E_LITERAL_TRUE : *p == 'f' ? BR_E_LITERAL_FALSE :
               *p == 'n' ? BR_E_LITERAL_NULL :
               *p == '.' || *p == '+' ? BR_E_DIGIT_SIGN : BR_E_VALUE, p);
}

/* ---- parser ------------------------------------------------------------- */

typedef struct { const uint8_t *p; PyObject **sp; } br_row;

/* Rows of ints from 0 to 999 in a list: from the ',' at p on, stacks each one that another ',' follows, and returns
 * where it stopped, at a ','. The general loop needs four times as many instructions for such a short token, most of
 * them to find out what it is. Not part of br_parse, where the compiler has no registers left for it.
 *
 * Whether a space follows the commas is found out once: compilers add the result of such a test to the pointer,
 * and then every int waits until the bytes of the one before are loaded. */
static BR_NOINLINE br_row small_ints(PyObject *const *ints, const uint8_t *p, const uint8_t *lim, PyObject **sp,
                                     PyObject **sp_end)
{
    BR_OPAQUE(ints); /* stays in a register: as a constant, GCC would put it together again for every int */
    const int space = lim - p >= BR_MARGIN && p[1] == ' ';
    while (sp != sp_end && lim - p >= BR_MARGIN) { /* reads at most 6 bytes */
        if (space && p[1] != ' ') break;
        const uint8_t *s = p + 1 + space;
        unsigned w = (unsigned)*s - '0', d;
        if (w > 9) break;
        s++;
        if ((d = (unsigned)*s - '0') <= 9) {
            if (w == 0) break; /* an error, which the general loop reports */
            w = w * 10 + d;
            s++;
            if ((d = (unsigned)*s - '0') <= 9) {
                w = w * 10 + d;
                s++;
            }
        }
        if (*s != ',') break;
        *sp++ = Py_NewRef(ints[w]);
        p = s;
    }
    return (br_row){p, sp};
}

/* The same for rows of true, false and null. Which of them comes next is often unpredictable, so nothing here
 * branches on it. */
static BR_NOINLINE br_row constants(const uint8_t *p, const uint8_t *lim, PyObject **sp, PyObject **sp_end)
{
    /* By bits 1 to 3 of the first byte: 2 for 't', 3 for 'f', 7 for 'n'. The word of every index begins with a byte
     * of another index, unless that word belongs there, so no other text is equal to it, not even four zero bytes:
     * 't' has 2, not 0, 1, 4, 5 or 6, and the 'a' of "alse", which is compared with what follows an 'f', has 0. */
#define TRUE_ {'t', 'r', 'u', 'e'}
    static const uint8_t words[8][4] = {TRUE_, TRUE_, TRUE_, {'a', 'l', 's', 'e'}, TRUE_, TRUE_, TRUE_, {'n', 'u', 'l', 'l'}};
#undef TRUE_
    PyObject *const objects[8] = {[2] = Py_True, [3] = Py_False, [7] = Py_None};
    const int space = lim - p >= BR_MARGIN && p[1] == ' ';
    while (sp != sp_end && lim - p >= BR_MARGIN) { /* reads at most 8 bytes */
        if (space && p[1] != ' ') break;
        const uint8_t *s = p + 1 + space;
        const unsigned i = *s >> 1 & 7;
        s += *s == 'f';
        if (br_load32(s) != br_load32(words[i]) || s[4] != ',') break;
        BR_CHECK(objects[i] != NULL);
        *sp++ = Py_NewRef(objects[i]);
        p = s + 4;
    }
    return (br_row){p, sp};
}

/* Copies s[0..n), n < BR_MARGIN, to d[0..2 * BR_MARGIN) and fills the rest with zeros. */
#if BR_SSE && defined(_WIN32)
/* Without memcpy and memset of the C library. Every document below BR_MARGIN bytes comes here, and on Windows with x86-64 the
 * calls made its time depend on where the linker puts them: up to 6 % for a small document. On Linux and Intel Macs small
 * documents gained 4 to 7 % with this, but other documents lost 1 to 5 %, because it changes how br_parse is compiled. */
_Static_assert(2 * BR_MARGIN % 64 == 0, "copy_tail writes zeros in steps of 64 bytes");
static BR_NOINLINE __attribute__((aligned(64))) void copy_tail(uint8_t *d, const uint8_t *s, size_t n)
{
    for (size_t i = 0; i < 2 * BR_MARGIN; i += 64) {
        uint8_t *to = d + i;
        BR_OPAQUE(to); /* or the compiler can make one call of the loop */
        memset(to, 0, 64);
    }
    if (n >= 16) {
        const uint8_t *const last = s + n - 16;
        uint8_t *const d_last = d + n - 16;
        for (; s < last; s += 16, d += 16) {
            BR_OPAQUE(d); /* the same for memcpy */
            memcpy(d, s, 16);
        }
        memcpy(d_last, last, 16);
        return;
    }
    if (n & 8) {
        memcpy(d, s, 8);
        s += 8;
        d += 8;
    }
    if (n & 4) {
        memcpy(d, s, 4);
        s += 4;
        d += 4;
    }
    if (n & 2) {
        memcpy(d, s, 2);
        s += 2;
        d += 2;
    }
    if (n & 1) {
        *d = *s;
    }
}
#else
/* All others, also 32-bit x86. A macro, because GCC compiles br_parse in another way with an inline function. */
#define copy_tail(d, s, n) do {                                                        \
        memcpy(d, s, n);                                                               \
        memset(d + n, 0, 2 * BR_MARGIN - n);                                           \
    } while (0)
#endif

/* After every change of `top` in br_parse. Clang for Windows on Arm otherwise keeps the distance to `frames` in a register
 * and computes the address from it again for every item, and then `sp` has no register: 11 instructions more for each
 * number of a list. */
#if defined(_WIN32) && defined(__aarch64__)
#define TOP_CHANGED() BR_OPAQUE(top)
#else
#define TOP_CHANGED() ((void)0)
#endif

/* Aligned, or an unrelated change of the code before it can make it slower. */
__attribute__((aligned(64))) PyObject *br_parse(br_state *state, const uint8_t *begin, size_t len, int credit,
                                               br_err *err, size_t *errpos)
{
    br_ctx ctx;
    br_ctx *const c = &ctx;
    frame frames[BR_LOADS_MAX_DEPTH + 1]; /* the first one is for the document */
    PyObject *stack_inline[STACK_INLINE];
    /* Holds the last < BR_MARGIN bytes of input followed by zeros; see reader.h. */
    uint8_t tail[2 * BR_MARGIN];
    const uint8_t *tail_src = NULL; /* input address tail[0] was copied from */

    PyObject **stack = stack_inline;
    PyObject **sp = stack;
    PyObject **sp_end = stack + STACK_INLINE;
    /* The innermost open container. This function has more variables than processors have registers, and p and nd must
     * each have one, or every key waits for memory. So what is seldom needed is in c or a frame. */
    frame *top = frames;
    PyObject *v = NULL;
    int small_int; /* set by PARSE_NUMBER */
    const uint8_t *p = begin;
    const uint8_t *lim = begin + len;
    br_key_entry *ke = &BR_PART(state, cache)->keys[BR_KEY_SLOTS];
    /* Where the innermost open object is in the shape trie; NULL = not in shape mode. New
     * objects start in shape mode while credit >= 0. */
    br_shape *nd = NULL;

    TOP_CHANGED();
    top->kind = IN_NOTHING;
    top->obj = Py_None; /* no container has to be created for it, and it is not released */
    c->begin = begin;
    c->stack_inline = stack_inline;

    c->end = c->lim = lim;
    c->p = c->errp = begin;
    c->err = BR_E_NONE;
    c->int_credit = BR_INT_CREDIT;
    c->row_credit = c->constant_credit = ROW_CREDIT;
    c->scratch = c->scratch_stack;
    c->scratch_cap = sizeof(c->scratch_stack);
    c->scratch_heap = NULL;

    /* Guarantee BR_MARGIN readable bytes at p, moving to the tail buffer if needed. */
#define ENSURE() do {                                                                  \
        if (BR_UNLIKELY((size_t)(lim - p) < BR_MARGIN)) {                              \
            const size_t rest = (size_t)(lim - p);                                     \
            BR_CHECK(tail_src == NULL);                                                \
            copy_tail(tail, p, rest);                                                  \
            tail_src = p;                                                              \
            p = tail;                                                                  \
            c->end = tail + rest;                                                      \
            c->lim = lim = tail + sizeof(tail);                                        \
        }                                                                              \
    } while (0)

#define FAIL(code, at) do { br_fail(c, (code), (at)); goto fail; } while (0)

    /* Skip whitespace at p; afterwards BR_MARGIN bytes are readable again. */
#define SKIP_WS() do {                                                                 \
        if (*p <= ' ') {                                                               \
            p = br_skip_ws(p, lim);                                                    \
            ENSURE();                                                                  \
        }                                                                              \
    } while (0)

    /* The same before a child of the innermost container. In indented documents these runs
     * repeat, so guess the last length and only check it: on a hit the next token no
     * longer depends on the scan and can start executing in parallel with it. */
#define SKIP_INDENT() do {                                                             \
        if (*p <= ' ') {                                                               \
            frame *const f = top;                                                      \
            const uint8_t *const q = br_skip_ws(p, lim);                               \
            size_t guess = f->indent;                                                  \
            if (BR_LIKELY((size_t)(q - p) == guess)) {                                 \
                BR_OPAQUE(guess); /* or the compiler would use q */                    \
                p += guess;                                                            \
            }                                                                          \
            else {                                                                     \
                f->indent = (uint32_t)(q - p);                                         \
                p = q;                                                                 \
            }                                                                          \
            ENSURE();                                                                  \
        }                                                                              \
    } while (0)

    /* Room for n more references; on failure releases obj (or NULL), which is not stacked yet. */
#define RESERVE(n, obj) do {                                                                \
        if (BR_UNLIKELY(sp_end - sp < (n))) {                                          \
            const size_t used = (size_t)(sp - stack);                                  \
            const size_t cap = (size_t)(sp_end - stack);                               \
            PyObject **ns;                                                             \
            if (cap > PY_SSIZE_T_MAX / (2 * sizeof(PyObject *))) {                     \
                PyErr_NoMemory();                                                      \
                Py_XDECREF(obj);                                                       \
                goto fail;                                                             \
            }                                                                          \
            ns = BR_STACK_REALLOC(BR_PART(state, stacks),                              \
                                  stack == c->stack_inline ? NULL : stack,             \
                                  2 * cap * sizeof(PyObject *));                       \
            if (ns == NULL) {                                                          \
                PyErr_NoMemory();                                                      \
                Py_XDECREF(obj);                                                       \
                goto fail;                                                             \
            }                                                                          \
            if (stack == c->stack_inline) {                                            \
                memcpy(ns, stack, used * sizeof(PyObject *));                          \
            }                                                                          \
            stack = ns;                                                                \
            sp = stack + used;                                                         \
            sp_end = stack + 2 * cap;                                                  \
        }                                                                              \
    } while (0)

    /* Parse a value at p. Scalars end up in v with p after them; containers jump.
     * Needs 60 readable bytes: 1 + 16 for a string probe, 56 for a number. The sign
     * shares a class with the digits because it is unpredictable in numeric data. */
#define PARSE_STRING() do {                                                            \
        v = parse_string(c, BR_PART(state, cache), p + 1, &p);                         \
        if (BR_UNLIKELY(v == NULL)) goto fail;                                         \
    } while (0)
#define PARSE_NUMBER() do {                                                            \
        v = br_number(c, BR_PART(state, ints), p, &p, &small_int);                     \
        if (BR_UNLIKELY(v == NULL)) goto fail;                                         \
    } while (0)
#define PARSE_OTHER(cls)                                                               \
    switch (cls) {                                                                     \
    case C_DICT: p++; goto open_dict;                                                  \
    case C_LIST: p++; goto open_list;                                                  \
    case C_TRUE:                                                                       \
        if (BR_UNLIKELY(memcmp(p, "true", 4) != 0)) goto bad_value;                    \
        p += 4; v = Py_NewRef(Py_True); break;                                         \
    case C_FALSE:                                                                      \
        if (BR_UNLIKELY(memcmp(p + 1, "alse", 4) != 0)) goto bad_value;                \
        p += 5; v = Py_NewRef(Py_False); break;                                        \
    case C_NULL:                                                                       \
        if (BR_UNLIKELY(memcmp(p, "null", 4) != 0)) goto bad_value;                    \
        p += 4; v = Py_NewRef(Py_None); break;                                         \
    default: goto bad_value;                                                           \
    }

    /* v is in a list, with a ',' after it: reads the row that it may begin. */
#define ROW(call, credit) do {                                                         \
        *sp++ = v;                                                                     \
        const br_row r = call;                                                         \
        (credit) -= r.sp - sp < 4;                                                     \
        p = r.p;                                                                       \
        sp = r.sp;                                                                     \
        ENSURE();                                                                      \
        goto list_comma;                                                               \
    } while (0)

#define OPEN_FRAME(what) do {                                                          \
        frame *const f = top + 1;                                                      \
        f->base = (size_t)(sp - stack);                                                \
        f->obj = NULL;                                                                 \
        f->hint = &ke->size_hint;                                                      \
        f->indent = 0;                                                                 \
        f->kind = (what);                                                              \
        f->shape = nd;                                                                 \
        f->context = top->kind == IN_LIST ? top->context : nd != NULL ? nd             \
                                   : br_shape_root(BR_PART(state, shapes));            \
        top = f;                                                                       \
        TOP_CHANGED();                                                                 \
    } while (0)

#define CLOSE_FRAME() do {                                                             \
        nd = top->shape;                                                               \
        top--;                                                                         \
        TOP_CHANGED();                                                                 \
    } while (0)

    /* About to create a container: its parent has to exist first. nd != NULL only says
     * something about the parent if that is an object. */
#if EARLY
#define EARLY_PARENT() do {                                                            \
        if (top->obj == NULL &&                                                        \
            BR_UNLIKELY(early_object(top, top->kind == IN_DICT && nd != NULL) < 0)) {  \
            goto fail;                                                                 \
        }                                                                              \
    } while (0)
#else
#define EARLY_PARENT() ((void)0)
#endif

    ENSURE();
    SKIP_WS();
    if (BR_UNLIKELY(p == c->end)) {
        *err = BR_E_EMPTY;
        *errpos = 0;
        return NULL;
    }
    {
        const uint8_t cls = value_class[*p];
        if (cls == C_STRING) PARSE_STRING();
        else if (cls == C_NUMBER) PARSE_NUMBER();
        else PARSE_OTHER(cls);
    }
    goto done_root;

open_list:
    ENSURE();
    SKIP_WS();
    if (BR_UNLIKELY(top == frames + BR_LOADS_MAX_DEPTH)) {
        goto too_deep;
    }
    EARLY_PARENT();
    BR_TEST_STOP();
    if (*p == ']') {
        p++;
        v = PyList_New(0);
        if (BR_UNLIKELY(v == NULL)) goto fail;
        goto value_done;
    }
    OPEN_FRAME(IN_LIST);

    /* [number, number] (coordinates, ranges) without going through the value stack. */
    if (value_class[*p] == C_NUMBER) {
        PARSE_NUMBER();
        if (BR_LIKELY(lim - p >= 64) && *p == ',') {
            const uint8_t *q = p + 1;
            q += *q == ' ';
            if (value_class[*q] == C_NUMBER) {
                RESERVE(2, v);
                *sp++ = v;
                p = q;
                PARSE_NUMBER();
                if (BR_LIKELY(p < lim) && *p == ']') {
                    *sp++ = v;
                    PyObject *l = new_list(sp - 2, 2);
                    if (BR_UNLIKELY(l == NULL)) goto fail;
                    p++;
                    sp -= 2;
                    top--; /* the shape state has not changed */
                    TOP_CHANGED();
                    v = l;
                    goto value_done;
                }
            }
        }
        goto list_value_done;
    }

list_item: /* p at the first byte of an element, BR_MARGIN readable */
    {
        const uint8_t cls = value_class[*p];
        if (cls == C_NUMBER) {
            PARSE_NUMBER();
            if (small_int && c->row_credit > 0 && *p == ',' && BR_LIKELY(sp != sp_end)) {
                ROW(small_ints(BR_PART(state, ints)->small, p, lim, sp, sp_end), c->row_credit);
            }
        }
        else if (cls == C_STRING) PARSE_STRING();
        else {
            PARSE_OTHER(cls);
            if (c->constant_credit > 0 && *p == ',' && BR_LIKELY(sp != sp_end)) {
                ROW(constants(p, lim, sp, sp_end), c->constant_credit);
            }
        }
    }
list_value_done:
    RESERVE(1, v);
    *sp++ = v;
    ENSURE();
    if (BR_LIKELY(*p == ',')) {
    list_comma:
        p++;
        SKIP_INDENT();
        if (BR_UNLIKELY(*p == ']')) {
            FAIL(BR_E_TRAILING_COMMA, p);
        }
        goto list_item;
    }
    if (*p != ']') {
        SKIP_WS();
        if (*p == ',') goto list_comma;
        if (BR_UNLIKELY(*p != ']')) FAIL(BR_E_ARR_SEP, p);
    }
    p++;
    {
        frame *const f = top;
        PyObject **base = stack + f->base;
        v = f->obj == NULL ? new_list(base, sp - base) : finish_early_list(f, base, sp - base);
        if (BR_UNLIKELY(v == NULL)) goto fail;
        sp = base;
        CLOSE_FRAME();
    }
    goto value_done;

open_dict:
    ENSURE();
    SKIP_WS();
    if (BR_UNLIKELY(top == frames + BR_LOADS_MAX_DEPTH)) {
        goto too_deep;
    }
    EARLY_PARENT();
    BR_TEST_STOP();
    if (*p == '}') {
        p++;
        v = PyDict_New();
        if (BR_UNLIKELY(v == NULL)) goto fail;
        goto value_done;
    }
    OPEN_FRAME(IN_DICT);
    nd = credit >= 0 ? br_shape_root(BR_PART(state, shapes)) : NULL;

dict_key: /* p at the first byte of a key, BR_MARGIN readable */
    if (BR_UNLIKELY(*p != '"')) {
        FAIL(BR_E_KEY, p);
    }
    p++;
    if (nd != NULL) {
        br_shape **const hint = nd->depth == 0 ? &top->context->sub : &nd->next;
        br_shape *next = *hint;
        if (BR_LIKELY(next != NULL && br_key_matches(&next->e, p))) {
            p += next->e.len + 1; /* leaves >= 62 of the BR_MARGIN bytes readable */
            RESERVE(1, NULL);
            nd = next;
        }
        else {
            PyObject *k = parse_key(c, BR_PART(state, cache), p, &ke, 0);
            if (BR_UNLIKELY(k == NULL)) goto fail;
            p = c->p;
            ENSURE();
            next = br_shape_step(BR_PART(state, shapes), BR_PART(state, cache)->seed, nd, k, ke, &credit);
            if (BR_LIKELY(next != NULL)) {
                Py_DECREF(k); /* the node has its own reference */
                *hint = next;
                RESERVE(1, NULL);
            }
            else {
                RESERVE((ptrdiff_t)nd->depth + 2, k);
                unshape(nd, stack + top->base);
                sp += nd->depth;
                *sp++ = k;
            }
            nd = next;
        }
    }
    else {
        PyObject *k;
        br_key_entry *pred = &BR_PART(state, cache)->keys[ke->next];
        if (BR_LIKELY(br_key_matches(pred, p))) {
            ke = pred;
            k = Py_NewRef(pred->key);
            p += pred->len + 1; /* leaves >= 62 of the BR_MARGIN bytes readable */
        }
        else {
            k = parse_key(c, BR_PART(state, cache), p, &ke, sp - (stack + top->base));
            if (BR_UNLIKELY(k == NULL)) goto fail;
            p = c->p;
            ENSURE();
        }
        RESERVE(2, k);
        *sp++ = k;
    }
    if (BR_UNLIKELY(*p != ':')) {
        SKIP_WS();
        if (BR_UNLIKELY(*p != ':')) FAIL(BR_E_COLON, p);
    }
    p++;
    if (p[0] == ' ' && p[1] > ' ') {
        p++;
    }
    else {
        SKIP_WS();
    }
    {
        const uint8_t cls = value_class[*p];
        if (cls == C_STRING) PARSE_STRING();
        else if (cls == C_NUMBER) PARSE_NUMBER();
        else PARSE_OTHER(cls);
    }
dict_value_done:
    *sp++ = v; /* room was reserved with the key */
    ENSURE();
    if (BR_LIKELY(*p == ',')) {
    dict_comma:
        p++;
        SKIP_INDENT();
        if (BR_UNLIKELY(*p == '}')) {
            FAIL(BR_E_TRAILING_COMMA, p);
        }
        goto dict_key;
    }
    if (*p != '}') {
        SKIP_WS();
        if (*p == ',') goto dict_comma;
        if (BR_UNLIKELY(*p != '}')) FAIL(BR_E_OBJ_SEP, p);
    }
    p++;
    {
        frame *const f = top;
        PyObject **base = stack + f->base;
        if (nd != NULL) {
            BR_CHECK((size_t)(sp - base) == nd->depth);
            if (nd->tmpl.keys != NULL) {
                br_shape_earn(BR_PART(state, shapes), nd->depth);
                credit += credit < BR_SHAPE_CREDIT ? (int)nd->depth : 0;
            }
            v = build_shaped(f, nd, base);
            if (BR_UNLIKELY(v == NULL)) goto fail;
            sp = base;
        }
        else {
            const Py_ssize_t n = (sp - base) / 2;
            sp = base;
            v = build_dict(f, base, n);
            if (BR_UNLIKELY(v == NULL)) goto fail;
        }
        CLOSE_FRAME();
    }

value_done: /* v is a finished container; hand it to its parent */
    if (top->kind == IN_DICT) {
        goto dict_value_done;
    }
    if (top->kind == IN_LIST) {
        goto list_value_done;
    }

done_root:
    ENSURE();
    SKIP_WS();
    if (BR_UNLIKELY(p != c->end)) {
        *sp++ = v; /* the stack is empty here */
        FAIL(BR_E_TRAILING, p);
    }
    if (stack != c->stack_inline) {
        BR_STACK_FREE(BR_PART(state, stacks), stack);
    }
    PyMem_Free(c->scratch_heap);
    return v;

bad_value:
    fail_value(c, p);
    goto fail;

too_deep:
    /* orjson reports the position after the bracket. */
    FAIL(BR_E_DEPTH, p);

fail: /* every owned reference is on the value stack or in a frame */
    for (; top->kind != IN_NOTHING; top--) {
        Py_XDECREF(top->obj);
    }
    while (sp != stack) {
        sp--;
        Py_DECREF(*sp);
    }
    if (stack != c->stack_inline) {
        BR_STACK_FREE(BR_PART(state, stacks), stack);
    }
    PyMem_Free(c->scratch_heap);
    *err = c->err;
    if (c->err != BR_E_NONE) {
        /* Errors are reported relative to the buffer in use when they happen. */
        size_t at = tail_src != NULL ? (size_t)(tail_src - c->begin) + (size_t)(c->errp - tail)
                                     : (size_t)(c->errp - c->begin);
        if (c->err == BR_E_TRAILING_COMMA) { /* point at the comma, like orjson */
            while (c->begin[at] != ',') {
                at--;
            }
        }
        *errpos = at;
    }
    return NULL;
}
