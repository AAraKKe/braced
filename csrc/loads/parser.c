/* braced loads: the parser. One pass from bytes to Python objects, no DOM.
 *
 * Iterative: open containers live in `frames` (fixed, BR_LOADS_MAX_DEPTH entries) and
 * their finished children on a value stack of owned references, so a container is
 * built in one step at its closing bracket, when its size is known.
 *
 * Objects start in "shape mode" if that is available: only their values are stacked and the
 * keys are implied by a position in a trie of key sequences (shape.h). Leaving shape mode
 * restores the key, value, key, value, ... layout described here.
 *
 * Every reference on the value stack is owned; on failure all of them are released in
 * one place. Nothing here runs Python code: the only objects created or destroyed are
 * exact str, int, float, bool, None, list and dict. (On CPython < 3.12 allocating a
 * container may still start a garbage collection, hence finalizers; that is harmless
 * because all state is per call, except the caches, which are consistent between statements,
 * and the spare value stack, which belongs to one call at a time.) */
#include "parser.h"
#include "number.h"
#include "shape.h"

#define STACK_INLINE 512

typedef struct {
    size_t base;     /* value stack index of the first child */
    PyObject *obj;   /* the container itself if created early (owned), see early_object */
    uint32_t *hint;  /* where the size of this container is predicted and recorded */
    uint32_t sized;  /* the size obj was created for */
    uint32_t indent; /* length of the last whitespace run before a child */
    int is_dict;
    br_shape *shape; /* shape state of the enclosing container, see br_parse */
    br_shape *context;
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
 * dropped and an exact one is created. */

/* Two dict sizes with equal classes get the same table from DICT_NEW. */
BR_INLINE int dict_class(size_t n)
{
    return n <= 5 ? 0 : 64 - __builtin_clzll((uint64_t)((n * 3 + 1) / 2 - 1));
}

#define EARLY_DICT_MAX 85 /* largest predicted dict (4 KiB table) */
#define EARLY_LIST_APPEND 8 /* from here on one bulk copy beats appending */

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
    else if (f->is_dict) {
        const uint32_t n = *f->hint;
        f->sized = n <= EARLY_DICT_MAX ? n : 0;
        f->obj = DICT_NEW((Py_ssize_t)f->sized);
    }
    else {
        f->obj = PyList_New(0);
    }
    return f->obj == NULL ? -1 : 0;
}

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
    PyObject *d = f->obj;
    f->obj = NULL;
    if (d == NULL) {
        d = PyDict_New();
        if (BR_UNLIKELY(d == NULL)) {
            return NULL;
        }
    }
    const int r = BR_LIKELY(nd->tmpl.keys != NULL) ? br_dict_fill(d, &nd->tmpl, v)
                                                   : br_shape_fill_slow(d, nd, v);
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
    PyObject *l = PyList_New(br_fast_list ? 0 : n);
    if (br_fast_list) {
        if (BR_LIKELY(l != NULL) && BR_UNLIKELY(br_list_fill(l, v, n) < 0)) {
            Py_CLEAR(l);
        }
        return l;
    }
    if (BR_UNLIKELY(l == NULL)) {
        return NULL;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        PyList_SET_ITEM(l, i, v[i]);
    }
    return l;
}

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

/* ---- strings ------------------------------------------------------------ */

/* String value; s is just after the opening quote, 16 readable bytes required. */
BR_INLINE PyObject *parse_string(br_ctx *c, const uint8_t *s, const uint8_t **pp)
{
    BR_CHECK(c->lim - s >= 16);
    size_t n = br_plain16(s);
    if (BR_LIKELY(n < 16)) {
        if (BR_LIKELY(s[n] == '"')) {
            *pp = s + n + 1;
            return n != 0 ? br_val_get(s, n) : PyUnicode_New(0, 0);
        }
    }
    else {
        const uint8_t *q = br_skip_plain(s + 16, c->lim);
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

/* Key not found by prediction. */
static BR_NOINLINE PyObject *parse_key(br_ctx *c, const uint8_t *s, br_key_entry **pe)
{
    BR_CHECK(c->lim - s >= BR_KEY_MAX + 16);
    const uint8_t *q = br_skip_plain(s, s + BR_KEY_MAX + 1);
    br_key_entry *prev = *pe;
    if (BR_LIKELY(*q == '"' && q - s <= BR_KEY_MAX)) {
        c->p = q + 1;
        PyObject *k = br_key_get(s, (size_t)(q - s), pe);
        prev->next = (uint32_t)(*pe - br_keys);
        return k;
    }
    /* Long, non-ASCII or escaped. */
    Py_ssize_t n;
    PyObject *k = br_string_slow(c, s, br_skip_plain(q, c->lim), &n);
    if (BR_UNLIKELY(k == NULL)) {
        return NULL;
    }
    if (n >= 0 && n <= BR_KEY_MAX) {
        /* Cacheable by its raw bytes (the prediction will then skip the decoding). */
        br_key_entry *e = &br_keys[br_key_slot(s, (size_t)n)];
        prev->next = (uint32_t)(e - br_keys);
        *pe = e;
        return br_key_insert(e, s, (size_t)n, k);
    }
    if (PyObject_Hash(k) == -1) { /* fills the hash cache */
        Py_DECREF(k);
        return NULL;
    }
    return k;
}

/* ---- value stack -------------------------------------------------------- */

/* One value stack is kept for the next call. Otherwise each call with a long list gets its
 * stack from the system and gives it back, and pays for a page fault every 4 KiB; on Windows
 * that can take as long as the parsing. A call takes the spare stack for itself, so a call
 * inside another one, from a finalizer, finds none and allocates its own. */
#define SPARE_MAX (((size_t)1 << 20) / sizeof(PyObject *))
static PyObject **spare;
static size_t spare_cap; /* entries; 0 if there is none */

/* Entries of the stack that grow_stack returned last. */
static size_t grown_cap;

/* PyMem_Realloc for value stacks: at least n entries, and grown_cap says how many. The first stack of
 * a call, for which `stack` is NULL, is the spare one if that is large enough. Only the allocation is
 * here: with all of RESERVE in a function, the compiler makes other code of the whole parser, which was
 * 5 % slower for some documents on Windows with a Cobalt 200. */
static BR_NOINLINE PyObject **grow_stack(PyObject **stack, size_t n)
{
    if (stack == NULL && spare_cap >= n) {
        stack = spare;
        grown_cap = spare_cap;
        spare = NULL;
        spare_cap = 0;
        return stack;
    }
    stack = PyMem_Realloc(stack, n * sizeof(PyObject *));
    grown_cap = n;
    return stack;
}

/* Keeps the larger one of this stack and the spare one. */
static void drop_stack(PyObject **stack, size_t cap)
{
    if (cap <= SPARE_MAX && cap > spare_cap) {
        PyObject **old = spare;
        spare = stack;
        spare_cap = cap;
        stack = old;
    }
    PyMem_Free(stack);
}

void br_parser_release(void)
{
    PyMem_Free(spare);
    spare = NULL;
    spare_cap = 0;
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

/* Aligned, or an unrelated change of the code before it can make it slower. */
__attribute__((aligned(64))) PyObject *br_parse(const uint8_t *begin, size_t len, int credit, br_err *err, size_t *errpos)
{
    br_ctx ctx;
    br_ctx *const c = &ctx;
    frame frames[BR_LOADS_MAX_DEPTH];
    PyObject *stack_inline[STACK_INLINE];
    /* Holds the last < BR_MARGIN bytes of input followed by zeros; see reader.h. */
    uint8_t tail[2 * BR_MARGIN];
    const uint8_t *tail_src = NULL; /* input address tail[0] was copied from */

    PyObject **stack = stack_inline;
    PyObject **sp = stack;
    PyObject **sp_end = stack + STACK_INLINE;
    size_t depth = 0;
    PyObject *v = NULL;
    const uint8_t *p = begin;
    const uint8_t *lim = begin + len;
    br_key_entry *ke = &br_keys[BR_KEY_SLOTS];
    /* Where the innermost open object is in the shape trie; NULL = not in shape mode. New
     * objects start in shape mode while credit >= 0. */
    br_shape *nd = NULL;
    /* The node of the innermost key read: its `sub` predicts the first key of an object
     * that starts now. */
    br_shape *context = BR_SHAPE_ROOT;

    c->end = c->lim = lim;
    c->p = c->errp = begin;
    c->err = BR_E_NONE;
    c->int_credit = BR_INT_CREDIT;
    c->scratch = c->scratch_stack;
    c->scratch_cap = sizeof(c->scratch_stack);
    c->scratch_heap = NULL;

    /* Guarantee BR_MARGIN readable bytes at p, moving to the tail buffer if needed. */
#define ENSURE() do {                                                                  \
        if (BR_UNLIKELY((size_t)(lim - p) < BR_MARGIN)) {                              \
            const size_t rest = (size_t)(lim - p);                                     \
            BR_CHECK(tail_src == NULL);                                                \
            memcpy(tail, p, rest);                                                     \
            memset(tail + rest, 0, sizeof(tail) - rest);                               \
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
            frame *const f = &frames[depth - 1];                                       \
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
            ns = grow_stack(stack == stack_inline ? NULL : stack, 2 * cap);            \
            if (ns == NULL) {                                                          \
                PyErr_NoMemory();                                                      \
                Py_XDECREF(obj);                                                       \
                goto fail;                                                             \
            }                                                                          \
            if (stack == stack_inline) {                                               \
                memcpy(ns, stack_inline, used * sizeof(PyObject *));                   \
            }                                                                          \
            stack = ns;                                                                \
            sp = stack + used;                                                         \
            sp_end = stack + grown_cap;                                                \
        }                                                                              \
    } while (0)

    /* Parse a value at p. Scalars end up in v with p after them; containers jump.
     * Needs 60 readable bytes: 1 + 16 for a string probe, 56 for a number. The sign
     * shares a class with the digits because it is unpredictable in numeric data. */
#define PARSE_STRING() do {                                                            \
        v = parse_string(c, p + 1, &p);                                                \
        if (BR_UNLIKELY(v == NULL)) goto fail;                                         \
    } while (0)
#define PARSE_NUMBER() do {                                                            \
        v = br_number(c, p, &p);                                                       \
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

#define OPEN_FRAME(dict) do {                                                          \
        frame *const f = &frames[depth++];                                             \
        f->base = (size_t)(sp - stack);                                                \
        f->obj = NULL;                                                                 \
        f->hint = &ke->size_hint;                                                      \
        f->indent = 0;                                                                 \
        f->is_dict = (dict);                                                           \
        f->shape = nd;                                                                 \
        f->context = context;                                                          \
    } while (0)

#define CLOSE_FRAME() do {                                                             \
        depth--;                                                                       \
        nd = frames[depth].shape;                                                      \
        context = frames[depth].context;                                               \
    } while (0)

    /* About to create a container: its parent has to exist first. nd != NULL only says
     * something about the parent if that is an object. */
#define EARLY_PARENT() do {                                                            \
        if (depth != 0 && frames[depth - 1].obj == NULL &&                             \
            BR_UNLIKELY(early_object(&frames[depth - 1],                               \
                                     frames[depth - 1].is_dict && nd != NULL) < 0)) {  \
            goto fail;                                                                 \
        }                                                                              \
    } while (0)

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
    if (BR_UNLIKELY(depth == BR_LOADS_MAX_DEPTH)) {
        goto too_deep;
    }
    EARLY_PARENT();
    if (*p == ']') {
        p++;
        v = PyList_New(0);
        if (BR_UNLIKELY(v == NULL)) goto fail;
        goto value_done;
    }
    OPEN_FRAME(0);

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
                    depth--; /* the shape state has not changed */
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
        if (cls == C_NUMBER) PARSE_NUMBER();
        else if (cls == C_STRING) PARSE_STRING();
        else PARSE_OTHER(cls);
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
        PyObject **base = stack + frames[depth - 1].base;
        frame *const f = &frames[depth - 1];
        v = f->obj == NULL ? new_list(base, sp - base) : finish_early_list(f, base, sp - base);
        if (BR_UNLIKELY(v == NULL)) goto fail;
        sp = base;
        CLOSE_FRAME();
    }
    goto value_done;

open_dict:
    ENSURE();
    SKIP_WS();
    if (BR_UNLIKELY(depth == BR_LOADS_MAX_DEPTH)) {
        goto too_deep;
    }
    EARLY_PARENT();
    if (*p == '}') {
        p++;
        v = PyDict_New();
        if (BR_UNLIKELY(v == NULL)) goto fail;
        goto value_done;
    }
    OPEN_FRAME(1);
    nd = credit >= 0 ? BR_SHAPE_ROOT : NULL;

dict_key: /* p at the first byte of a key, BR_MARGIN readable */
    if (BR_UNLIKELY(*p != '"')) {
        FAIL(BR_E_KEY, p);
    }
    p++;
    if (nd != NULL) {
        br_shape **const hint = nd->depth == 0 ? &context->sub : &nd->next;
        br_shape *next = *hint;
        if (BR_LIKELY(next != NULL && br_key_matches(&next->e, p))) {
            p += next->e.len + 1; /* leaves >= 62 of the BR_MARGIN bytes readable */
            RESERVE(1, NULL);
            nd = next;
        }
        else {
            PyObject *k = parse_key(c, p, &ke);
            if (BR_UNLIKELY(k == NULL)) goto fail;
            p = c->p;
            ENSURE();
            next = br_shape_step(nd, k, ke, &credit);
            if (BR_LIKELY(next != NULL)) {
                Py_DECREF(k); /* the node has its own reference */
                *hint = next;
                RESERVE(1, NULL);
            }
            else {
                RESERVE((ptrdiff_t)nd->depth + 2, k);
                unshape(nd, stack + frames[depth - 1].base);
                sp += nd->depth;
                *sp++ = k;
            }
            nd = next;
        }
        context = nd != NULL ? nd : BR_SHAPE_ROOT;
    }
    else {
        PyObject *k;
        br_key_entry *pred = &br_keys[ke->next];
        if (BR_LIKELY(br_key_matches(pred, p))) {
            ke = pred;
            k = Py_NewRef(pred->key);
            p += pred->len + 1; /* leaves >= 62 of the BR_MARGIN bytes readable */
        }
        else {
            k = parse_key(c, p, &ke);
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
        frame *const f = &frames[depth - 1];
        PyObject **base = stack + f->base;
        if (nd != NULL) {
            BR_CHECK((size_t)(sp - base) == nd->depth);
            if (nd->tmpl.keys != NULL) {
                br_shape_earn(nd->depth);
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
    if (depth != 0) {
        if (frames[depth - 1].is_dict) {
            goto dict_value_done;
        }
        goto list_value_done;
    }

done_root:
    ENSURE();
    SKIP_WS();
    if (BR_UNLIKELY(p != c->end)) {
        *sp++ = v; /* the stack is empty here */
        FAIL(BR_E_TRAILING, p);
    }
    if (stack != stack_inline) {
        drop_stack(stack, (size_t)(sp_end - stack));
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
    while (depth != 0) {
        depth--;
        Py_XDECREF(frames[depth].obj);
    }
    while (sp != stack) {
        sp--;
        Py_DECREF(*sp);
    }
    if (stack != stack_inline) {
        drop_stack(stack, (size_t)(sp_end - stack));
    }
    PyMem_Free(c->scratch_heap);
    *err = c->err;
    if (c->err != BR_E_NONE) {
        /* Errors are reported relative to the buffer in use when they happen. */
        size_t at = tail_src != NULL ? (size_t)(tail_src - begin) + (size_t)(c->errp - tail)
                                     : (size_t)(c->errp - begin);
        if (c->err == BR_E_TRAILING_COMMA) { /* point at the comma, like orjson */
            while (begin[at] != ',') {
                at--;
            }
        }
        *errpos = at;
    }
    return NULL;
}
