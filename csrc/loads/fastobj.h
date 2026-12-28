/* braced loads: direct construction of lists and dicts, and the hand-off of new
 * containers to the garbage collector ("fast objects").
 *
 * Everything that depends on CPython-internal struct layouts is in fastobj.c; this header
 * and all other files only see opaque handles. CPython keeps these layouts stable neither
 * between minor versions nor, strictly, between patch releases (3.14.5 changed one), so a
 * feature is used only if
 *
 *   1. it is compiled in: the minor version is on its whitelist (BR_FAST_* below);
 *   2. the patch releases this was built for and is running on are both in the range the
 *      test suite was run on (BR_TESTED_RELEASES);
 *   3. a self-test at import finds the layouts it expects in objects made by CPython, and
 *      only then builds some itself and compares.
 *
 * A feature that is off costs nothing but time: the parser then builds the same objects
 * through exported functions. The module attribute fast_objects names the active features,
 * fast_objects_off maps the others to the reason.
 *
 *   BRACED_SAFE_OBJECTS=1       (environment, at import) turns all of them off;
 *   BRACED_UNTESTED_OBJECTS=1   (environment, at import) drops condition 2 for final
 *                                releases of a whitelisted minor version, at your own risk;
 *   -DBRACED_NO_FAST_OBJECTS    compiles them out. */
#ifndef BRACED_FASTOBJ_H
#define BRACED_FASTOBJ_H

#include "reader.h"

#if defined(BRACED_NO_FAST_OBJECTS) || defined(Py_DEBUG) || \
    defined(Py_REF_DEBUG) || defined(Py_TRACE_REFS) || defined(Py_LIMITED_API) || \
    defined(PYPY_VERSION) || defined(GRAALVM_PYTHON)
#define BR_KNOWN_LAYOUTS 0
#else
#define BR_KNOWN_LAYOUTS 1 /* a kind of build that was tested; the conditions above say the rest */
#endif

/* The features of this file are for 64-bit systems. */
#if !BR_KNOWN_LAYOUTS || SIZEOF_VOID_P != 8
#define BR_WHITELIST(first, end) 0
#else
#define BR_WHITELIST(first, end) (PY_VERSION_HEX >= (first) && PY_VERSION_HEX < (end))
#endif

/* Oldest and newest final release of every minor version on which the fast paths may be used.
 * Before extending a range, compare the structs with tools/cpython_layouts.py and run the test
 * suite on the new release with the fast paths on (BRACED_UNTESTED_OBJECTS=1) and off;
 * docs/building.md has the steps. Wheels are built with whatever release the build images
 * have and turn everything off if that one is not in here, so this has to be kept up to date. */
#if defined(_WIN32) || defined(__APPLE__)
/* The last releases of two old versions that python.org has installers for. The wheels are built with them. */
#define BR_TESTED_INSTALLERS                     \
    {0x030B09F0, 0x030B09F0}, /* 3.11.9 */       \
    {0x030C0AF0, 0x030C0AF0}, /* 3.12.10 */
#else
#define BR_TESTED_INSTALLERS
#endif
/* Builds without the GIL have other structs, and are tested on their own. */
#define BR_TESTED_FREE_THREADED                                                        \
    {0x030E0BF0, 0x030E0BF0}, /* 3.14.11 */                                            \
    {0x030F03F0, 0x030F03F0}, /* 3.15.3 */
#if defined(Py_GIL_DISABLED) && !defined(BR_TESTED_RELEASES)
#define BR_TESTED_RELEASES BR_TESTED_FREE_THREADED
#endif
#ifndef BR_TESTED_RELEASES
#define BR_TESTED_RELEASES                                                             \
    BR_TESTED_INSTALLERS                                                               \
    {0x030B0FF0, 0x030B12F0}, /* 3.11.15 to 3.11.18 */                                 \
    {0x030C0DF0, 0x030C10F0}, /* 3.12.13 to 3.12.16 */                                 \
    {0x030D0EF0, 0x030D12F0}, /* 3.13.14 to 3.13.18 */                                 \
    {0x030E04F0, 0x030E0BF0}, /* 3.14.4 to 3.14.11 */                                  \
    {0x030F02F0, 0x030F03F0}, /* 3.15.2, 3.15.3 */
#endif

/* Lists: PyListObject is a public struct; 3.15 pre-releases were not tested. */
#if BR_WHITELIST(0x030B0000, 0x030F0000) || BR_WHITELIST(0x030F00F0, 0x03100000)
#define BR_FAST_LIST 1
#else
#define BR_FAST_LIST 0
#endif

/* Dicts: key tables with 16-byte str entries. */
#if (BR_WHITELIST(0x030B0000, 0x030F0000) || BR_WHITELIST(0x030F00F0, 0x03100000)) && \
    __has_include("internal/pycore_dict.h")
#define BR_FAST_DICT 1
#else
#define BR_FAST_DICT 0
#endif

/* GC hand-off: needs collections that never start inside a parse (3.12) and the
 * generational collector, which 3.14.0 to 3.14.4 replaced by an incremental one. Builds without the GIL
 * have another one, without lists of objects. */
#if !defined(Py_GIL_DISABLED) && \
    (BR_WHITELIST(0x030C0000, 0x030E0000) || BR_WHITELIST(0x030E0500, 0x030F0000) || \
     BR_WHITELIST(0x030F00F0, 0x03100000)) && \
    __has_include("internal/pycore_gc.h") && __has_include("internal/pycore_interp.h")
#define BR_FAST_GC 1
#else
#define BR_FAST_GC 0
#endif

/* ---- which features are on; written once, at import ----------------------- */

#ifdef Py_GIL_DISABLED
typedef _Atomic int br_flag; /* one thread can import the module while others parse */
#else
typedef int br_flag;
#endif
#if BR_FAST_LIST
extern br_flag br_fast_list;
#else
#define br_fast_list 0
#endif
#if BR_FAST_DICT
extern br_flag br_fast_dict;
#else
#define br_fast_dict 0
#endif
#if BR_FAST_GC
extern int br_fast_gc;
#else
#define br_fast_gc 0
#endif

/* Run the self-tests and switch on what passes. Without the GIL only the first import does: what it finds is valid until
 * the interpreter ends, because the tests look into objects that other threads can change and make fail. *on is a new
 * tuple with the names of the active features, *off a new read-only mapping of the other names to the reason. Returns 0,
 * or -1 with an exception set (out of memory only). */
int br_fastobj_init(PyObject **on, PyObject **off);
/* Whether the release this was built with is listed for this system: 1 or 0, or -1 if this kind of build never uses a
 * layout. A wheel built with another one has every feature off wherever it is installed; tools/test_installed.py fails
 * then. On 32-bit systems, too: there `dumps` alone reads one counter, see br_layouts_allowed. */
int br_built_with_tested_release(void);
/* Condition 2 and the environment, for the counter that `dumps` reads before 3.12 and tests itself. Also false on
 * another minor version than the one this was built for, if this runs on a debug build of Python, which wheels do
 * not tell from others since 3.8, and without the GIL: there `dumps` reads no counter, and an import after the first one
 * must not look at the environment. */
int br_layouts_allowed(void);
void br_fastobj_release(void); /* everything off, back to the initial state */
void br_fastobj_forget(void);  /* the same after the end of the interpreter */

/* ---- lists ---------------------------------------------------------------- */

#ifdef Py_GIL_DISABLED
/* A new list of v[0..n), n >= 1, or NULL with MemoryError set. Takes over the references on success. Other
 * threads can find the list as soon as it exists, see parser.c, but only when it is complete. */
#if BR_FAST_LIST
PyObject *br_list_new(PyObject *const *v, Py_ssize_t n);
#else
BR_INLINE PyObject *br_list_new(PyObject *const *v, Py_ssize_t n) { return NULL; }
#endif
/* The same without the feature, for the releases of CPython on which PyList_New(n) with n >= 1 must not simply be
 * called: it can crash if there is no memory. Written at import. */
extern br_flag br_careful_lists;
PyObject *br_list_new_careful(PyObject *const *v, Py_ssize_t n);
#else
/* Make l, an empty list from PyList_New(0), hold v[0..n), n >= 1. Takes over the
 * references on success (0); on failure returns -1 with MemoryError set.
 *
 * Before 3.12 code that the garbage collector calls can find l, or the dict of br_dict_fill, with
 * gc.get_objects() and put something into it first. That is then dropped without being released,
 * so that whoever is still using the old contents can go on. */
#if BR_FAST_LIST
int br_list_fill(PyObject *l, PyObject *const *v, Py_ssize_t n);
#else
BR_INLINE int br_list_fill(PyObject *l, PyObject *const *v, Py_ssize_t n) { return -1; }
#endif
#endif

/* ---- dicts ---------------------------------------------------------------- */

#define BR_TMPL_MAX 85 /* most keys of a dict built from a template (a 128-slot table) */

/* A prepared key table for dicts with one exact sequence of keys. */
typedef struct {
    void *keys;    /* owned; NULL = no template */
    uint32_t n;    /* number of keys */
    uint32_t size; /* bytes allocated per dict */
} br_template;

#if BR_FAST_DICT
/* Make a template from d, a dict that CPython just filled with the n distinct str keys k[i]. Leaves
 * t->keys NULL when that is not possible, which is not an error (no exception is set). That includes
 * a dict that has other keys, too, or another order or table: before 3.12 code that the garbage collector
 * calls can find and change it before it is filled, and without the GIL other threads can. */
void br_template_make(br_template *t, PyObject *d, PyObject *const *k, Py_ssize_t n);
void br_template_clear(br_template *t);
#endif
#ifdef Py_GIL_DISABLED
/* A new dict with the keys of t and the values v[0..t->n). Same contract as br_list_new. */
#if BR_FAST_DICT
PyObject *br_dict_new(const br_template *t, PyObject *const *v);
#else
BR_INLINE PyObject *br_dict_new(const br_template *t, PyObject *const *v) { return NULL; }
#endif
#else
/* Make d, an empty dict from PyDict_New(), hold the keys of t with the values v[0..t->n). Same
 * contract as br_list_fill. Does not start GC tracking. */
#if BR_FAST_DICT
int br_dict_fill(PyObject *d, const br_template *t, PyObject *const *v);
#else
BR_INLINE int br_dict_fill(PyObject *d, const br_template *t, PyObject *const *v) { return -1; }
#endif
#endif

/* ---- garbage collector ---------------------------------------------------- */

/* Bracket a parse. If the parse leaves the young generation over its threshold, a young
 * collection runs as soon as loads() returns; it would visit every new container, find all
 * of them alive and move them to generation 1. br_gc_end does that move itself, in O(1).
 * Nothing else changes: the same collections run at the same times, and the new objects
 * are in the generation they would be in anyway. */
#if BR_FAST_GC
void br_gc_begin(void);
void br_gc_end(int success);
#else
BR_INLINE void br_gc_begin(void) {}
BR_INLINE void br_gc_end(int success) {}
#endif

#endif
