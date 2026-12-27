/* braced loads: the only file that depends on CPython-internal struct layouts (see
 * fastobj.h for when it is used). All layouts come from the headers of the CPython this is
 * compiled for. The one exception is br_list_array. */
#define Py_BUILD_CORE_MODULE 1
#include "fastobj.h"
#include <stdlib.h>

#if BR_FAST_DICT || BR_FAST_GC
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wextra"
#pragma GCC diagnostic ignored "-Wshadow"
#if defined(_MSC_VER) && PY_VERSION_HEX < 0x030D0000 /* inline functions that nothing here calls */
#pragma GCC diagnostic ignored "-Wpointer-sign"
#pragma GCC diagnostic ignored "-Wincompatible-pointer-types"
#endif
#if BR_FAST_DICT
#include "internal/pycore_dict.h"
#endif
#if BR_FAST_GC
#include "internal/pycore_gc.h"
#include "internal/pycore_interp.h"
#endif
#pragma GCC diagnostic pop
#endif

#ifdef Py_GIL_DISABLED
br_flag br_careful_lists = 0;

/* PyList_New(n) of these releases of CPython, if there is no memory for the items, releases the new list before the
 * pointer to them is set: list_dealloc() follows what was in that memory before. So only an empty list is asked for here,
 * which has nothing to allocate after the list itself. What makes it longer attaches the memory for the items only once
 * it is there: first one None, and then n times that.
 *
 * The items take the place of the None when nothing can fail any more. None is immortal, so there are no references to
 * release.
 *
 * Other threads must not find the list before it is complete, see the top of parser.c. They can look whenever something
 * is allocated, so the collector does not know the list until the end. */
PyObject *br_list_new_careful(PyObject *const *v, Py_ssize_t n)
{
    PyObject *l = PyList_New(0);
    if (BR_UNLIKELY(l == NULL)) {
        return NULL;
    }
    PyObject_GC_UnTrack(l);
    PyObject *same = NULL;
    BR_TEST_STOP();
    if (BR_LIKELY(PyList_Append(l, Py_None) == 0)) {
        BR_TEST_STOP();
        same = PySequence_InPlaceRepeat(l, n);
    }
    if (BR_UNLIKELY(same == NULL)) {
        Py_DECREF(l);
        return NULL;
    }
    Py_DECREF(same); /* l once more */
    for (Py_ssize_t i = 0; i < n; i++) {
        PyList_SET_ITEM(l, i, v[i]);
    }
    PyObject_GC_Track(l);
    return l;
}

/* 3.14.11 and 3.15.3 are the first without the mistake. */
static int lists_need_care(void)
{
    return Py_Version < 0x030E0BF0 || (Py_Version >= 0x030F0000 && Py_Version < 0x030F03F0);
}
#endif

/* The self-tests below have the same order: first compare what the headers say with
 * objects that CPython made, reading only, and never follow a pointer from a field that the
 * comparisons so far do not vouch for. Only then build something. A CPython whose structs
 * differ from the headers must make a test fail, not crash. */

/* ---- lists ---------------------------------------------------------------- */

#if BR_FAST_LIST
br_flag br_fast_list = 0;

#ifdef Py_GIL_DISABLED
/* What the items of a list are part of: _PyListArray in CPython's Objects/listobject.c, which no header has. */
typedef struct {
    Py_ssize_t allocated;
    PyObject *ob_item[];
} br_list_array;

static PyObject **items_new(Py_ssize_t n)
{
    BR_TEST_STOP();
    br_list_array *a = PyMem_Malloc(sizeof(br_list_array) + (size_t)n * sizeof(PyObject *));
    if (BR_UNLIKELY(a == NULL)) {
        return NULL;
    }
    a->allocated = n;
    return a->ob_item;
}

/* items has been made by CPython. Without the number that this expects in front of it, it would be the start of a block of
 * mimalloc, the allocator that these builds always have. What is in front of one belongs to mimalloc or to another block
 * and can be read, too. */
static int items_as_expected(PyObject **items, Py_ssize_t allocated)
{
    const char *const a = (const char *)items - offsetof(br_list_array, ob_item);
    return ((const br_list_array *)(const void *)a)->allocated == allocated;
}
#else
static PyObject **items_new(Py_ssize_t n)
{
    return PyMem_Malloc((size_t)n * sizeof(PyObject *));
}

static int items_as_expected(PyObject **items, Py_ssize_t allocated)
{
    return 1;
}
#endif

#ifdef Py_GIL_DISABLED
static void items_free(PyObject **items)
{
    PyMem_Free((char *)items - offsetof(br_list_array, ob_item));
}

PyObject *br_list_new(PyObject *const *v, Py_ssize_t n)
{
    PyObject **items = items_new(n);
    if (BR_UNLIKELY(items == NULL)) {
        return PyErr_NoMemory();
    }
    memcpy(items, v, (size_t)n * sizeof(PyObject *));
    PyObject *l = PyList_New(0);
    if (BR_UNLIKELY(l == NULL)) {
        items_free(items);
        return NULL;
    }
    /* From here on nothing may be called, see parser.c. */
    PyListObject *o = (PyListObject *)l;
    o->ob_item = items;
    o->allocated = n;
    Py_SET_SIZE(o, n);
    return l;
}
#else
int br_list_fill(PyObject *l, PyObject *const *v, Py_ssize_t n)
{
    PyListObject *o = (PyListObject *)l;
    PyObject **items = items_new(n);
    if (BR_UNLIKELY(items == NULL)) {
        PyErr_NoMemory();
        return -1;
    }
    memcpy(items, v, (size_t)n * sizeof(PyObject *));
    o->ob_item = items;
    o->allocated = n;
    Py_SET_SIZE(o, n);
    return 0;
}

static PyObject *br_list_new(PyObject *const *v, Py_ssize_t n)
{
    PyObject *l = PyList_New(0);
    if (l != NULL && br_list_fill(l, v, n) < 0) {
        Py_CLEAR(l);
    }
    return l;
}
#endif

/* Appending over-allocates: size and capacity cannot be confused, and the struct has just one other field. Reads only,
 * and calls nothing that could wait. */
static int list_as_expected(PyObject *l, PyObject *const *v, Py_ssize_t n)
{
    const PyListObject *r = (const PyListObject *)l;
    int ok;
    BR_TEST_STOP();
    BR_BEGIN_SECTION(l);
    ok = Py_SIZE(l) == n && r->allocated > n && r->allocated <= 64 && r->ob_item != NULL &&
         memcmp(r->ob_item, v, (size_t)n * sizeof(PyObject *)) == 0 && items_as_expected(r->ob_item, r->allocated);
    BR_END_SECTION();
    return ok;
}

static int test_list(void)
{
    int ok = 0;
    PyObject *v[9] = {NULL};
    PyObject *a = NULL, *ref = PyList_New(0), *big = NULL;
    const PyListObject *r = (const PyListObject *)ref;
    if (ref == NULL || PyList_Type.tp_basicsize != (Py_ssize_t)sizeof(PyListObject) ||
        r->ob_item != NULL || r->allocated != 0) {
        goto done;
    }
    for (int i = 0; i < 9; i++) {
        if ((v[i] = PyLong_FromLong(100000 + i)) == NULL || PyList_Append(ref, v[i]) < 0) {
            goto done;
        }
    }
    if (PyList_Size(ref) != 9 || !list_as_expected(ref, v, 9) || (a = br_list_new(v, 9)) == NULL) {
        goto done;
    }
    memset(v, 0, sizeof(v)); /* now owned by a */
    if (PyObject_RichCompareBool(a, ref, Py_EQ) != 1 ||
        PyList_Append(a, Py_None) < 0 || PyList_Append(ref, Py_None) < 0 ||
        PyList_SetSlice(a, 1, 4, NULL) < 0 || PyList_SetSlice(ref, 1, 4, NULL) < 0 ||
        PyObject_RichCompareBool(a, ref, Py_EQ) != 1 || PyList_GET_SIZE(a) != 7) {
        goto done;
    }
    big = PySequence_Concat(a, ref);
    ok = big != NULL && PyList_GET_SIZE(big) == 14 && PyList_SetSlice(a, 0, 7, NULL) == 0;
done:
    PyErr_Clear(); /* first: releasing an object can run code */
    for (int i = 0; i < 9; i++) {
        Py_XDECREF(v[i]);
    }
    Py_XDECREF(a);
    Py_XDECREF(ref);
    Py_XDECREF(big);
    return ok;
}
#endif

/* ---- dicts ---------------------------------------------------------------- */

#if BR_FAST_DICT
br_flag br_fast_dict = 0;

/* Who owns the memory of a key table. */
#if PY_VERSION_HEX >= 0x030D0000
#define KEYS_MALLOC PyMem_Malloc
#define KEYS_FREE PyMem_Free
#else
#define KEYS_MALLOC PyObject_Malloc
#define KEYS_FREE PyObject_Free
#endif

/* Dicts of up to SPLIT_MAX keys share the key table of the template and only allocate
 * their values ("split" dicts, what instance __dict__s are). Larger ones, and all of them
 * before 3.13, where the layout of the values is private to dictobject.c, get a copy of
 * the key table, which includes the finished hash index.
 *
 * Without the GIL all of them get a copy. A table that several dicts share has to be counted with atomic operations and
 * locked on its own there, and it may only be freed when no thread can still be reading it through any of them. A table
 * with one owner needs none of that. */
#if PY_VERSION_HEX >= 0x030D0000 && !defined(Py_GIL_DISABLED)
#define SPLIT_MAX SHARED_KEYS_MAX_SIZE
#else
#define SPLIT_MAX 0
#endif

static void keys_release(PyDictKeysObject *k)
{
    if (--k->dk_refcnt == 0) {
        PyDictUnicodeEntry *e = DK_UNICODE_ENTRIES(k);
        for (Py_ssize_t i = 0; i < k->dk_nentries; i++) {
            Py_DECREF(e[i].me_key);
        }
        KEYS_FREE(k);
    }
}

/* The number of entries in a table with room for 2^log2 indices, which are bytes. */
static Py_ssize_t entries_of(int log2)
{
    return ((Py_ssize_t)1 << log2) * 2 / 3;
}

/* Copies the key table of o to c, which has `size` bytes, without the slots after its last entry, that have never been used.
 * But only if it is the one that CPython makes for n inserted str keys: the smallest with room for them, 2^log2 indices.
 * Allocates nothing and releases nothing, because of the section around it. */
static int keys_copied(PyDictKeysObject *c, size_t size, PyObject *o, PyObject *const *names, Py_ssize_t n, int log2)
{
    const PyDictObject *d = (const PyDictObject *)o;
    PyDictKeysObject *k = d->ma_keys;
    if (d->ma_values != NULL || d->ma_used != n || k->dk_kind != DICT_KEYS_UNICODE || k->dk_log2_size != log2 ||
        k->dk_log2_index_bytes != log2 || k->dk_nentries != n || k->dk_usable + n != entries_of(log2)) {
        return 0;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        if (DK_UNICODE_ENTRIES(k)[i].me_key != names[i]) {
            return 0;
        }
    }
    memcpy(c, k, size);
    return 1;
}

void br_template_make(br_template *t, PyObject *o, PyObject *const *names, Py_ssize_t n)
{
    BR_CHECK(t->keys == NULL);
    if (n < 1 || n > BR_TMPL_MAX) {
        return;
    }
    int log2 = 3;
    while (entries_of(log2) < n) {
        log2++;
    }
    const Py_ssize_t entries = entries_of(log2);
    const size_t size = sizeof(PyDictKeysObject) + ((size_t)1 << log2) + (size_t)entries * sizeof(PyDictUnicodeEntry);
    const size_t in_use = size - (size_t)(entries - n) * sizeof(PyDictUnicodeEntry);
    /* First, because an allocation can wait, and then the section would not protect the dict. */
    BR_TEST_STOP();
    PyDictKeysObject *c = KEYS_MALLOC(size);
    if (c == NULL) {
        return;
    }
    /* br_shape_fill_slow gives other threads time to find the dict. */
    int copied;
    BR_BEGIN_SECTION(o);
    copied = keys_copied(c, in_use, o, names, n, log2);
    BR_END_SECTION();
    if (!copied) {
        KEYS_FREE(c);
        return;
    }
    /* Do not leave the other slots undefined, because the whole table is copied for each dict. */
    memset((char *)c + in_use, 0, size - in_use);
    c->dk_refcnt = 1;
    c->dk_version = 0;
#ifdef Py_GIL_DISABLED
    c->dk_mutex = (PyMutex){0};
#endif
    PyDictUnicodeEntry *e = DK_UNICODE_ENTRIES(c);
    for (Py_ssize_t i = 0; i < n; i++) {
        Py_INCREF(e[i].me_key); /* it is in names, too, so it is still there */
        e[i].me_value = NULL;
    }
    t->size = (uint32_t)size;
#if SPLIT_MAX > 0
    if (n <= SPLIT_MAX) {
        c->dk_kind = DICT_KEYS_SPLIT;
        c->dk_usable = 0; /* full: no dict may ever add a key to the shared table */
        t->size = (uint32_t)(offsetof(PyDictValues, values) + (size_t)n * sizeof(PyObject *) +
                             (((size_t)n + 7) & ~(size_t)7));
    }
#endif
    t->n = (uint32_t)n;
    t->keys = c;
}

void br_template_clear(br_template *t)
{
    if (t->keys != NULL) {
        keys_release(t->keys);
        t->keys = NULL;
    }
}

/* A key table for one dict, with the values v[0..t->n) and references to the keys, or NULL with MemoryError set. */
BR_INLINE PyDictKeysObject *keys_new(const br_template *t, PyObject *const *v)
{
    const size_t n = t->n;
    BR_TEST_STOP();
    PyDictKeysObject *k = KEYS_MALLOC(t->size);
    if (BR_UNLIKELY(k == NULL)) {
        PyErr_NoMemory();
        return NULL;
    }
    memcpy(k, t->keys, t->size);
    k->dk_refcnt = 1;
    PyDictUnicodeEntry *e = DK_UNICODE_ENTRIES(k);
    for (size_t i = 0; i < n; i++) {
        Py_INCREF(e[i].me_key);
        e[i].me_value = v[i];
    }
    return k;
}

#ifdef Py_GIL_DISABLED
PyObject *br_dict_new(const br_template *t, PyObject *const *v)
{
    PyDictKeysObject *k = keys_new(t, v);
    if (BR_UNLIKELY(k == NULL)) {
        return NULL;
    }
    PyObject *o = PyDict_New();
    if (BR_UNLIKELY(o == NULL)) {
        keys_release(k); /* the values stay with the caller */
        return NULL;
    }
    /* From here on nothing may be called, see parser.c. The table that is replaced is the one of all empty dicts. */
    PyDictObject *d = (PyDictObject *)o;
    d->ma_keys = k;
    d->ma_used = (Py_ssize_t)t->n;
    return o;
}
#else
int br_dict_fill(PyObject *o, const br_template *t, PyObject *const *v)
{
    PyDictObject *d = (PyDictObject *)o;
    const size_t n = t->n;
#if PY_VERSION_HEX >= 0x030C0000
    BR_CHECK(d->ma_used == 0); /* before, a collection may have run code that put something in */
#endif
    BR_CHECK(d->ma_values == NULL); /* only the dict of an instance gets these */
#if SPLIT_MAX > 0
    if (BR_LIKELY(n <= SPLIT_MAX)) {
        static const uint8_t order[32] = {
            0,  1,  2,  3,  4,  5,  6,  7,  8,  9,  10, 11, 12, 13, 14, 15,
            16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
        };
        PyDictKeysObject *k = t->keys;
        PyDictValues *vals = PyMem_Malloc(t->size);
        if (BR_UNLIKELY(vals == NULL)) {
            PyErr_NoMemory();
            return -1;
        }
        vals->capacity = (uint8_t)n;
        vals->size = (uint8_t)n;
        vals->embedded = 0;
        vals->valid = 0;
        for (size_t i = 0; i < n; i++) {
            vals->values[i] = v[i];
        }
        /* The insertion order follows the values, padded to a multiple of 8 bytes. */
        uint8_t *ord = (uint8_t *)&vals->values[n];
        for (size_t i = 0; i < n; i += 8) {
            memcpy(ord + i, order + i, 8);
        }
        k->dk_refcnt++;
        d->ma_values = vals;
        d->ma_keys = k;
        d->ma_used = (Py_ssize_t)n;
        return 0;
    }
#endif
    PyDictKeysObject *k = keys_new(t, v);
    if (BR_UNLIKELY(k == NULL)) {
        return -1;
    }
#if PY_VERSION_HEX < 0x030C0000
    /* The shared table of empty dicts, which is immortal since 3.12; or a table that others made for
     * this dict, which this never frees, as br_list_fill in the header says. */
    d->ma_keys->dk_refcnt--;
#endif
    d->ma_keys = k;
    d->ma_used = (Py_ssize_t)n;
    return 0;
}

static PyObject *br_dict_new(const br_template *t, PyObject *const *v)
{
    PyObject *d = PyDict_New();
    if (d != NULL && br_dict_fill(d, t, v) < 0) {
        Py_CLEAR(d);
    }
    return d;
}
#endif

/* The part of dict_as_expected inside of the section: calls nothing that could wait. size is what CPython says, and
 * `empty` the table of an empty dict. */
static int table_as_expected(PyObject *o, PyObject *const *k, PyObject *const *v, Py_ssize_t n, Py_ssize_t size,
                             const PyDictKeysObject *empty)
{
    const PyDictObject *d = (const PyDictObject *)o;
    if (d->ma_used != n || d->ma_values != NULL || d->ma_keys == NULL || d->ma_keys == empty) {
        return 0;
    }
    PyDictKeysObject *const t = d->ma_keys;
    if (t->dk_refcnt != 1 || t->dk_kind != DICT_KEYS_UNICODE || t->dk_log2_size > 8 ||
        t->dk_log2_index_bytes != t->dk_log2_size || t->dk_nentries != n) {
        return 0; /* tables this small have one-byte indices */
    }
    const Py_ssize_t entries = entries_of(t->dk_log2_size);
    if (t->dk_usable + n != entries ||
        size != (Py_ssize_t)(sizeof(PyDictObject) + sizeof(PyDictKeysObject) + ((size_t)1 << t->dk_log2_index_bytes) +
                             (size_t)entries * sizeof(PyDictUnicodeEntry))) {
        return 0;
    }
    const PyDictUnicodeEntry *e = DK_UNICODE_ENTRIES(t);
    for (Py_ssize_t i = 0; i < n; i++) {
        if (e[i].me_key != k[i] || e[i].me_value != v[i]) {
            return 0;
        }
    }
    return 1;
}

/* The key table of a dict that was made empty. NULL if it does not look like one, or another thread has filled it. */
static const PyDictKeysObject *empty_table(PyObject *o)
{
    const PyDictObject *d = (const PyDictObject *)o;
    const PyDictKeysObject *t;
    BR_BEGIN_SECTION(o);
    t = d->ma_used == 0 && d->ma_values == NULL ? d->ma_keys : NULL;
    BR_END_SECTION();
    return t;
}

/* Does the key table of d, which CPython just filled with the n items k[i]: v[i], look like
 * the headers say? Reads only. */
static int dict_as_expected(PyObject *o, PyObject *const *k, PyObject *const *v, Py_ssize_t n)
{
    PyObject *e1 = NULL, *e2 = NULL, *size = NULL;
    int ok = 0;
    if (PyDict_Type.tp_basicsize != (Py_ssize_t)sizeof(PyDictObject) ||
        (size = PyObject_CallMethod(o, "__sizeof__", NULL)) == NULL ||
        (e1 = PyDict_New()) == NULL || (e2 = PyDict_New()) == NULL) {
        goto done;
    }
#ifdef Py_GIL_DISABLED
    if (!PyObject_GC_IsTracked(e1)) {
        goto done; /* br_dict_new relies on it */
    }
#endif
    /* All empty dicts share one key table; that tells ma_keys from the other fields. */
    const PyDictKeysObject *const empty = empty_table(e1);
    if (empty == NULL || empty != empty_table(e2)) {
        goto done;
    }
    const Py_ssize_t bytes = PyLong_AsSsize_t(size);
    BR_TEST_STOP();
    BR_BEGIN_SECTION(o);
    ok = table_as_expected(o, k, v, n, bytes, empty);
    BR_END_SECTION();
done:
    PyErr_Clear(); /* first: releasing an object can run code */
    Py_XDECREF(e1);
    Py_XDECREF(e2);
    Py_XDECREF(size);
    return ok;
}

#if SPLIT_MAX > 0
/* The same for the values of split dicts: CPython makes one for the attributes of an
 * instance, and a separate one when that dict is copied. Reads only. */
static int split_as_expected(void)
{
    enum { N = 3 };
    int ok = 0;
    PyObject *v[N] = {NULL}, *copy = NULL, *d = NULL, *obj = NULL;
    PyObject *type = NULL, *name = NULL, *bases = NULL, *dict = NULL;
    /* One by one: a format like "s(){}" goes on with the next object after one could not be made. */
    if ((name = PyUnicode_FromString("probe")) == NULL || (bases = PyTuple_New(0)) == NULL ||
        (dict = PyDict_New()) == NULL ||
        (type = PyObject_CallFunctionObjArgs((PyObject *)&PyType_Type, name, bases, dict, NULL)) == NULL ||
        (obj = PyObject_CallNoArgs(type)) == NULL) {
        goto done;
    }
    for (int i = 0; i < N; i++) {
        const char attribute[2] = {(char)('a' + i), 0};
        if ((v[i] = PyLong_FromLong(100000 + i)) == NULL || PyObject_SetAttrString(obj, attribute, v[i]) < 0) {
            goto done;
        }
    }
    if ((d = PyObject_GetAttrString(obj, "__dict__")) == NULL || !PyDict_CheckExact(d) ||
        (copy = PyDict_Copy(d)) == NULL) {
        goto done;
    }
    const PyDictValues *a = ((PyDictObject *)d)->ma_values, *b = ((PyDictObject *)copy)->ma_values;
    if (a == NULL || b == NULL || a == b || ((PyDictObject *)copy)->ma_used != N ||
        ((PyDictObject *)d)->ma_keys != ((PyDictObject *)copy)->ma_keys ||
        ((PyDictObject *)d)->ma_keys->dk_kind != DICT_KEYS_SPLIT || a->embedded != 1 ||
        a->valid != 1 || b->embedded != 0 || a->size != N || b->size != N ||
        a->capacity != b->capacity || b->capacity < N || b->capacity > SPLIT_MAX ||
        memcmp(a->values, v, sizeof(v)) != 0 || memcmp(b->values, v, sizeof(v)) != 0) {
        goto done;
    }
    const uint8_t *order = (const uint8_t *)&b->values[b->capacity];
    ok = order[0] == 0 && order[1] == 1 && order[2] == 2;
done:
    PyErr_Clear(); /* first: releasing an object can run code */
    Py_XDECREF(copy);
    Py_XDECREF(d);
    Py_XDECREF(obj);
    Py_XDECREF(type);
    Py_XDECREF(name);
    Py_XDECREF(bases);
    Py_XDECREF(dict);
    for (int i = 0; i < N; i++) {
        Py_XDECREF(v[i]);
    }
    return ok;
}
#endif

/* Copies the first `most` keys and values of d, without references, so they are only good for a comparison. Returns
 * how many there are. */
static int items_of(PyObject *d, PyObject **k, PyObject **v, int most)
{
    int n = 0;
    BR_TEST_STOP();
    BR_BEGIN_SECTION(d);
    PyObject *key, *value;
    for (Py_ssize_t pos = 0; PyDict_Next(d, &pos, &key, &value); n++) {
        if (n < most) {
            k[n] = key;
            v[n] = value;
        }
    }
    BR_END_SECTION();
    return n;
}

/* One dict of n keys built from a template against the same dict built by CPython. With
 * build == 0, only look at the latter. */
static int test_dict_n(int n, int build)
{
    int ok = 0;
    PyObject *k[BR_TMPL_MAX] = {NULL}, *v[BR_TMPL_MAX] = {NULL};
    PyObject *ref = NULL, *d = NULL, *copy = NULL;
    br_template t = {NULL, 0, 0};
    if ((ref = PyDict_New()) == NULL) {
        goto done;
    }
    for (int i = 0; i < n; i++) {
        if ((k[i] = PyUnicode_FromFormat("probe %d", i * 7)) == NULL ||
            (v[i] = PyLong_FromLong(100000 + i)) == NULL || PyDict_SetItem(ref, k[i], v[i]) < 0) {
            goto done;
        }
    }
    if (!dict_as_expected(ref, k, v, n)) {
        goto done;
    }
    if (!build) {
        ok = 1;
        goto done;
    }
    br_template_make(&t, ref, k, n);
    if (t.keys == NULL || (d = br_dict_new(&t, v)) == NULL) {
        goto done;
    }
    memset(v, 0, sizeof(v)); /* now owned by d */
    if (PyDict_GET_SIZE(d) != n || PyObject_RichCompareBool(d, ref, Py_EQ) != 1 ||
        (copy = PyDict_Copy(d)) == NULL || PyObject_RichCompareBool(copy, ref, Py_EQ) != 1) {
        goto done;
    }
#if SPLIT_MAX > 0
    if (n <= SPLIT_MAX) {
        /* CPython copies a split dict into values of its own making: same header, same
         * values, same order bytes. */
        const PyDictValues *a = ((PyDictObject *)d)->ma_values;
        const PyDictValues *b = ((PyDictObject *)copy)->ma_values;
        if (b == NULL || a == b || a->capacity != b->capacity || a->size != b->size ||
            b->embedded != 0 ||
            memcmp(a->values, b->values, (size_t)n * (sizeof(PyObject *) + 1)) != 0) {
            goto done;
        }
    }
#endif
    {
        PyObject *dk[BR_TMPL_MAX], *dv[BR_TMPL_MAX];
        if (items_of(d, dk, dv, n) != n) {
            goto done;
        }
        for (int i = 0; i < n; i++) {
            if (dk[i] != k[i] || dv[i] != PyDict_GetItemWithError(ref, k[i]) ||
                dv[i] != PyDict_GetItemWithError(d, k[i])) {
                goto done;
            }
        }
    }
    /* Writes, deletions and foreign keys must leave the template and the copy alone. */
    if (PyDict_SetItem(d, k[n - 1], Py_None) < 0 || PyDict_DelItem(d, k[0]) < 0 ||
        PyDict_SetItem(d, k[0], Py_None) < 0 || PyDict_SetItem(d, Py_None, Py_None) < 0 ||
        PyDict_GET_SIZE(d) != n + 1 || PyObject_RichCompareBool(copy, ref, Py_EQ) != 1) {
        goto done;
    }
    ok = 1;
done:
    PyErr_Clear(); /* first: releasing an object can run code */
    Py_XDECREF(d);
    Py_XDECREF(copy);
    Py_XDECREF(ref);
    if (t.keys != NULL) {
        ok &= ((PyDictKeysObject *)t.keys)->dk_refcnt == 1; /* nobody else refers to it now */
        br_template_clear(&t);
    }
    for (int i = 0; i < n; i++) {
        Py_XDECREF(k[i]);
        Py_XDECREF(v[i]);
    }
    return ok;
}

static int test_dict(void)
{
    static const uint8_t sizes[] = {1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 16, 21, 22, 30, 31, 42, 43, 85};
    for (size_t i = 0; i < sizeof(sizes); i++) {
        if (!test_dict_n(sizes[i], 0)) {
            return 0;
        }
    }
#if SPLIT_MAX > 0
    if (!split_as_expected()) {
        return 0;
    }
#endif
    for (size_t i = 0; i < sizeof(sizes); i++) {
        if (!test_dict_n(sizes[i], 1)) {
            return 0;
        }
    }
    return 1;
}
#endif

/* ---- garbage collector ---------------------------------------------------- */

#if BR_FAST_GC
int br_fast_gc = 0;

/* Appended to the young generation when a parse starts, so that exactly the containers of
 * that parse follow it, and taken out again when the parse ends. Never visible to users. */
static PyObject *marker = NULL;
static int bracketed = 0;

static PyGC_Head *head_of(PyObject *o)
{
    return (PyGC_Head *)o - 1;
}

/* Move everything after the marker from the young generation to the end of generation 1. */
static void splice(struct _gc_runtime_state *g)
{
    PyGC_Head *const young = &g->generations[0].head;
    PyGC_Head *const old = &g->generations[1].head;
    PyGC_Head *const m = head_of(marker);
    PyGC_Head *const first = _PyGCHead_NEXT(m);
    if (first == young) {
        return;
    }
    PyGC_Head *const last = _PyGCHead_PREV(young);
    PyGC_Head *const tail = _PyGCHead_PREV(old);
    _PyGCHead_SET_NEXT(m, young);
    _PyGCHead_SET_PREV(young, m);
    _PyGCHead_SET_NEXT(tail, first);
    _PyGCHead_SET_PREV(first, tail);
    _PyGCHead_SET_NEXT(last, old);
    _PyGCHead_SET_PREV(old, last);
}

void br_gc_begin(void)
{
    if (BR_LIKELY(!bracketed)) {
        PyObject_GC_Track(marker);
        bracketed = 1;
    }
}

void br_gc_end(int success)
{
    if (BR_UNLIKELY(!bracketed)) {
        return;
    }
    struct _gc_runtime_state *g = &PyInterpreterState_Get()->gc;
    /* Only when a young collection is already due, the condition CPython itself uses. */
    if (success && g->enabled && !g->collecting && g->generations[0].threshold != 0 &&
        g->generations[0].count > g->generations[0].threshold) {
        splice(g);
    }
    PyObject_GC_UnTrack(marker);
    bracketed = 0;
}

static int noted = -1; /* what note_collecting saw */

static PyObject *note_collecting(PyObject *self, PyObject *args)
{
    noted = PyInterpreterState_Get()->gc.collecting;
    Py_RETURN_NONE;
}

/* Call f, with a tuple of arguments or NULL for none. Leaves no exception, so that others can be called next. */
static int succeeds(PyObject *f, PyObject *args)
{
    PyObject *r = args != NULL ? PyObject_Call(f, args, NULL) : PyObject_CallNoArgs(f);
    if (r == NULL) {
        PyErr_Clear();
        return 0;
    }
    Py_DECREF(r);
    return 1;
}

/* Not Py_BuildValue, which goes on with the next object after one could not be made. */
static PyObject *tuple_of_three(long a, long b, long c)
{
    const long values[3] = {a, b, c};
    PyObject *t = PyTuple_New(3);
    for (int i = 0; t != NULL && i < 3; i++) {
        PyObject *v = PyLong_FromLong(values[i]);
        if (v == NULL) {
            Py_CLEAR(t);
        } else {
            PyTuple_SET_ITEM(t, i, v);
        }
    }
    return t;
}

/* Every field that br_gc_begin, br_gc_end and splice use, against what the gc module says,
 * with a change of each value made by the gc module. Reads only. */
static int gc_as_expected(PyObject *gc)
{
    static PyMethodDef note = {"note", note_collecting, METH_VARARGS, NULL};
    struct _gc_runtime_state *const g = &PyInterpreterState_Get()->gc;
    int ok = 0, t0, t1, t2, c0, c1, c2;
    /* Everything needed to restore the settings is there before the first change. */
    PyObject *set = NULL, *enable = NULL, *disable = NULL, *on = NULL, *old = NULL, *new = NULL, *get = NULL;
    PyObject *count = NULL, *big[3] = {NULL}, *func = NULL, *callbacks = NULL, *r = NULL;
    if ((set = PyObject_GetAttrString(gc, "set_threshold")) == NULL ||
        (enable = PyObject_GetAttrString(gc, "enable")) == NULL ||
        (disable = PyObject_GetAttrString(gc, "disable")) == NULL ||
        (on = PyObject_CallMethod(gc, "isenabled", NULL)) == NULL ||
        (old = PyObject_CallMethod(gc, "get_threshold", NULL)) == NULL ||
        (new = tuple_of_three(50021, 50023, 50027)) == NULL ||
        (get = PyObject_GetAttrString(gc, "get_count")) == NULL || !PyArg_ParseTuple(old, "iii", &t0, &t1, &t2)) {
        goto done;
    }

    /* The young list: the marker was just appended to it. No pointer is followed. */
    PyGC_Head *const young = &g->generations[0].head, *const m = head_of(marker);
    PyObject_GC_Track(marker);
    ok = _PyGCHead_PREV(young) == m && _PyGCHead_NEXT(m) == young;
    PyObject_GC_UnTrack(marker);

    /* Each call is made even if one before failed, because the last ones restore the settings. */
    ok = ok && g->generations[0].threshold == t0 && g->generations[1].threshold == t1;
    ok = succeeds(set, new) && ok && g->generations[0].threshold == 50021 && g->generations[1].threshold == 50023;
    ok = succeeds(set, old) && ok && g->generations[0].threshold == t0 && g->generations[1].threshold == t1;

    ok = ok && g->enabled == (on == Py_True);
    ok = succeeds(disable, NULL) && ok && g->enabled == 0;
    ok = succeeds(enable, NULL) && ok && g->enabled == 1;
    if (on != Py_True) {
        ok = succeeds(disable, NULL) && ok && g->enabled == 0;
    }
    if (!ok) {
        goto done;
    }

    /* New containers are counted; tuples this long never come from a free list. */
    ok = 0;
    const int before = g->generations[0].count, before1 = g->generations[1].count;
    if ((count = PyObject_CallNoArgs(get)) == NULL || !PyArg_ParseTuple(count, "iii", &c0, &c1, &c2) ||
        c0 != before || c1 != before1) {
        goto done;
    }
    const int start = g->generations[0].count;
    for (int i = 0; i < 3; i++) {
        if ((big[i] = PyTuple_New(100)) == NULL) {
            goto done;
        }
    }
    if (g->generations[0].count != start + 3) {
        goto done;
    }

    /* The only way to see `collecting` set is from inside a collection. */
    noted = -1;
    if (g->collecting != 0 || (func = PyCFunction_New(&note, NULL)) == NULL ||
        (callbacks = PyObject_GetAttrString(gc, "callbacks")) == NULL || !PyList_Check(callbacks) ||
        PyList_Append(callbacks, func) < 0) {
        goto done;
    }
    if ((r = PyObject_CallMethod(gc, "collect", "i", 0)) == NULL) {
        PyErr_Clear();
    }
    for (Py_ssize_t i = PyList_Size(callbacks); i-- > 0;) {
        if (PyList_GetItem(callbacks, i) == func) {
            /* Fails only if the list cannot shrink for lack of memory. The function then
             * stays, which is harmless. */
            if (PyList_SetSlice(callbacks, i, i + 1, NULL) < 0) {
                PyErr_Clear();
            }
            break;
        }
    }
    ok = r != NULL && noted == 1 && g->collecting == 0;
done:
    PyErr_Clear(); /* first: releasing an object can run code */
    Py_XDECREF(set);
    Py_XDECREF(enable);
    Py_XDECREF(disable);
    Py_XDECREF(on);
    Py_XDECREF(old);
    Py_XDECREF(new);
    Py_XDECREF(get);
    Py_XDECREF(count);
    for (int i = 0; i < 3; i++) {
        Py_XDECREF(big[i]);
    }
    Py_XDECREF(func);
    Py_XDECREF(callbacks);
    Py_XDECREF(r);
    return ok;
}

static int test_gc(void)
{
    int ok = 0;
    PyObject *a = NULL, *objects = NULL, *gc = PyImport_ImportModule("gc");
    if (gc == NULL || (a = PyList_New(0)) == NULL || !gc_as_expected(gc)) {
        goto done;
    }
    /* Two objects tracked one after the other must be neighbours at the end of the young
     * list, and both lists must be closed rings. */
    struct _gc_runtime_state *g = &PyInterpreterState_Get()->gc;
    PyGC_Head *const young = &g->generations[0].head, *const old = &g->generations[1].head;
    PyObject_GC_UnTrack(a);
    br_gc_begin();
    PyObject_GC_Track(a);
    if (_PyGCHead_NEXT(head_of(marker)) != head_of(a) ||
        _PyGCHead_PREV(head_of(a)) != head_of(marker) || _PyGCHead_NEXT(head_of(a)) != young ||
        _PyGCHead_PREV(young) != head_of(a) || _PyGCHead_PREV(_PyGCHead_NEXT(old)) != old ||
        _PyGCHead_NEXT(_PyGCHead_PREV(old)) != old) {
        br_gc_end(0);
        goto done;
    }
    /* Move one and ask the gc module where it is. */
    splice(g);
    ok = _PyGCHead_NEXT(head_of(marker)) == young && _PyGCHead_PREV(young) == head_of(marker) &&
         _PyGCHead_PREV(old) == head_of(a) && _PyGCHead_NEXT(head_of(a)) == old;
    br_gc_end(0);
    objects = ok ? PyObject_CallMethod(gc, "get_objects", "i", 1) : NULL;
    ok = 0;
    if (objects != NULL && PyList_Check(objects)) {
        for (Py_ssize_t i = PyList_Size(objects); i-- > 0 && !ok;) {
            ok = PyList_GetItem(objects, i) == a;
        }
    }
done:
    PyErr_Clear(); /* first: releasing an object can run code */
    Py_XDECREF(gc);
    Py_XDECREF(a);
    Py_XDECREF(objects);
    return ok;
}
#endif

/* ---- start-up --------------------------------------------------------------- */

#define OFF_BUILD "build switch"          /* BRACED_NO_FAST_OBJECTS */
#define OFF_KILLED "kill switch"          /* BRACED_SAFE_OBJECTS */
#define OFF_UNSUPPORTED "unsupported version" /* this Python cannot have the feature */
#define OFF_UNTESTED "untested version"   /* not in BR_TESTED_RELEASES */
#define OFF_FAILED "self-test failed"

#ifdef BRACED_NO_FAST_OBJECTS
#define OFF_NOT_COMPILED OFF_BUILD
#else
#define OFF_NOT_COMPILED OFF_UNSUPPORTED
#endif

#if BR_KNOWN_LAYOUTS
static int env_set(const char *name)
{
    const char *value = getenv(name);
    return value != NULL && value[0] != '\0' && strcmp(value, "0") != 0;
}

/* The version this runs on, which need not be the one it was compiled for. */
static unsigned long running_version(void)
{
#if defined(BR_TEST_RUNNING_VERSION)
    return BR_TEST_RUNNING_VERSION;
#else
    return Py_Version;
#endif
}

static int tested(unsigned long version)
{
    static const struct {
        unsigned long first, last;
    } ranges[] = {BR_TESTED_RELEASES};
    for (size_t i = 0; i < sizeof(ranges) / sizeof(ranges[0]); i++) {
        if (version >= ranges[i].first && version <= ranges[i].last) {
            return 1;
        }
    }
    return 0;
}

static int is_final(unsigned long version)
{
    return (version & 0xf0) == 0xf0;
}

/* Why no feature may be used here, or NULL. */
static const char *refused(void)
{
    const unsigned long v = running_version();
    if (env_set("BRACED_SAFE_OBJECTS")) {
        return OFF_KILLED;
    }
    if (v >> 16 != (unsigned long)PY_VERSION_HEX >> 16) {
        return OFF_UNSUPPORTED; /* another minor version */
    }
    if (!is_final(v) || !is_final(PY_VERSION_HEX) ||
        ((!tested(v) || !tested(PY_VERSION_HEX)) && !env_set("BRACED_UNTESTED_OBJECTS"))) {
        return OFF_UNTESTED;
    }
    return NULL;
}
#endif

int br_built_with_tested_release(void)
{
#if BR_KNOWN_LAYOUTS
    return is_final(PY_VERSION_HEX) && tested(PY_VERSION_HEX);
#else
    return -1;
#endif
}

int br_layouts_allowed(void)
{
#if BR_KNOWN_LAYOUTS && !defined(Py_GIL_DISABLED)
    return refused() == NULL && PySys_GetObject("gettotalrefcount") == NULL;
#else
    return 0;
#endif
}

#if BR_FAST_LIST || BR_FAST_DICT || BR_FAST_GC
/* Why a feature may not be used, or its test failed, or NULL. */
static const char *judge(int (*test)(void))
{
    const char *const no = refused();
    return no != NULL ? no : test() ? NULL : OFF_FAILED;
}
#endif

#ifdef Py_GIL_DISABLED
/* What the first import has found, for each feature: `passed`, a reason, or NULL before it. If several threads import at
 * the same time, each can run the tests, and the first one to finish decides. Later ones look at no object and at no
 * environment variable. */
enum { LIST, DICT, FEATURES };
static const char *judgements[FEATURES]; /* only with atomic operations */

#if BR_FAST_LIST || BR_FAST_DICT
static const char passed[] = "on";

static const char *judge_once(int feature, int (*test)(void))
{
    const char *known = __atomic_load_n(&judgements[feature], __ATOMIC_ACQUIRE);
    if (known == NULL) {
        const char *const why = judge(test), *const mine = why != NULL ? why : passed;
        if (__atomic_compare_exchange_n(&judgements[feature], &known, mine, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            known = mine;
        }
    }
    return known == passed ? NULL : known;
}
#endif
#else
#define judge_once(feature, test) judge(test)
#endif

void br_fastobj_release(void)
{
#if BR_FAST_GC
    Py_XDECREF(marker);
#endif
    br_fastobj_forget();
}

void br_fastobj_forget(void)
{
#ifdef Py_GIL_DISABLED
    for (int i = 0; i < FEATURES; i++) {
        __atomic_store_n(&judgements[i], NULL, __ATOMIC_RELAXED);
    }
#endif
#if BR_FAST_LIST
    br_fast_list = 0;
#endif
#if BR_FAST_DICT
    br_fast_dict = 0;
#endif
#if BR_FAST_GC
    br_fast_gc = 0;
    bracketed = 0;
    marker = NULL;
#endif
}

int br_fastobj_init(PyObject **on, PyObject **off)
{
    struct {
        const char *name, *why; /* why == NULL: active */
    } f[] = {{"list", OFF_NOT_COMPILED}, {"dict", OFF_NOT_COMPILED}, {"gc", OFF_NOT_COMPILED}};
    enum { N = sizeof(f) / sizeof(f[0]) };
#ifdef Py_GIL_DISABLED
    br_careful_lists = lists_need_care(); /* stays, also at the end */
#endif
#if BR_FAST_LIST
    f[0].why = judge_once(LIST, test_list);
    br_fast_list = f[0].why == NULL;
#endif
#if BR_FAST_DICT
    f[1].why = judge_once(DICT, test_dict);
    br_fast_dict = f[1].why == NULL;
#endif
#if BR_FAST_GC
    if (marker == NULL) {
        marker = PyList_New(0);
        if (marker == NULL) {
            return -1;
        }
        PyObject_GC_UnTrack(marker);
    }
    f[2].why = refused();
    if (f[2].why == NULL && running_version() >> 16 == 0x030E && running_version() < 0x030E0500) {
        f[2].why = OFF_UNSUPPORTED; /* running on the incremental collector */
    }
    else if (f[2].why == NULL) {
        f[2].why = judge(test_gc);
    }
    br_fast_gc = f[2].why == NULL;
#endif

    PyObject *names = PyList_New(0), *reasons = names == NULL ? NULL : PyDict_New();
    int r = reasons == NULL ? -1 : 0;
    for (int i = 0; r == 0 && i < N; i++) {
        PyObject *s = PyUnicode_FromString(f[i].why == NULL ? f[i].name : f[i].why);
        r = s == NULL             ? -1
            : f[i].why == NULL    ? PyList_Append(names, s)
                                  : PyDict_SetItemString(reasons, f[i].name, s);
        Py_XDECREF(s);
    }
    if (r == 0) {
        *on = PyList_AsTuple(names);
        *off = *on == NULL ? NULL : PyDictProxy_New(reasons);
        r = *off == NULL ? -1 : 0;
    }
    Py_XDECREF(names);
    Py_XDECREF(reasons);
    return r;
}
