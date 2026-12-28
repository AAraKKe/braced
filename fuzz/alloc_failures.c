/* Makes allocations fail: wraps all three CPython allocator domains and fails the k-th allocation
 * (alone, or with every later one). Loaded with ctypes.PyDLL by tests/security/test_dumps_oom.py
 * and test_loads_oom.py.
 *
 * With FAIL_MALLOC it wraps malloc, calloc and realloc of the whole process instead, for the thread
 * that makes the call. That reaches what does not use CPython's allocators: Rust, and the C library
 * itself. Not for Windows. It has to be preloaded, and PYTHONMALLOC=malloc sends CPython there, too. Free-threaded Python
 * has no such setting, its objects always come from its own allocator: there, both ways are used together. */
#define PY_SSIZE_T_CLEAN
#define _GNU_SOURCE
#include <Python.h>
#ifdef FAIL_MALLOC
#include <dlfcn.h>
#include <errno.h>
#endif

#if !defined(FAIL_MALLOC) || defined(Py_GIL_DISABLED)
#define DOMAINS
#ifdef FAIL_MALLOC
enum { FIRST = 1 }; /* the raw domain is malloc */
#else
enum { FIRST = 0 };
#endif
static int installed;
static PyMemAllocatorEx orig[3];
static const PyMemAllocatorDomain domains[3] = {PYMEM_DOMAIN_RAW, PYMEM_DOMAIN_MEM,
                                                PYMEM_DOMAIN_OBJ};
#endif
#if defined(FAIL_MALLOC) || defined(Py_GIL_DISABLED)
#define ONE_THREAD
static unsigned long caller; /* while countdown >= 0 */
#endif
static long countdown = -1; /* < 0: disarmed; 0: failing */
static int single;
static int enable; /* the garbage collector when an allocation fails */
static long failures;
static size_t failed_size; /* of the first request that failed */
static long late; /* requests after the failure, with an exception set */
#ifndef FAIL_MALLOC
static int strict;
static int tolerant; /* in a call of tolerated() */
/* Of what was freed, CPython keeps some for the next request: up to 100 dicts, lists, floats, from 3.14 on also
 * integers, and tuples of each length. */
enum { KEPT = 120, LENGTHS = 6 };
static PyObject *kept[4 + LENGTHS][KEPT];
#endif
static size_t least; /* smaller requests are not counted and do not fail */

static int fail_now(size_t n)
{
    if (countdown < 0 || n < least) return 0;
#ifdef ONE_THREAD
    if (caller != PyThread_get_thread_ident()) return 0;
#endif
    if (countdown > 0) {
        countdown--;
        return 0;
    }
    if (failures++ == 0) failed_size = n;
    if (enable) PyGC_Enable();
    if (single) countdown = -1;
#ifndef FAIL_MALLOC
    if (strict == 1) {
        const int on = PyGC_Disable();
        for (int i = 0; i < KEPT; i++) {
            kept[0][i] = PyDict_New();
            kept[1][i] = PyList_New(0);
            kept[2][i] = PyFloat_FromDouble(0.5);
            kept[3][i] = PyLong_FromLong(100000);
            for (int n = 0; n < LENGTHS; n++) kept[4 + n][i] = PyTuple_New(1 + n);
        }
        if (on) PyGC_Enable();
        strict = 2;
    }
#endif
#ifdef FAIL_MALLOC
    errno = ENOMEM;
#endif
    return 1;
}

#if defined(FAIL_MALLOC) && defined(__APPLE__)
/* calls from this library are not diverted */
static void *f_malloc(size_t n) { return fail_now(n) ? NULL : malloc(n); }
static void *f_calloc(size_t k, size_t n) { return fail_now(k * n) ? NULL : calloc(k, n); }
static void *f_realloc(void *p, size_t n) { return fail_now(n) ? NULL : realloc(p, n); }
__attribute__((used, section("__DATA,__interpose"))) static const void *const instead[][2] = {
    {(const void *)f_malloc, (const void *)malloc},
    {(const void *)f_calloc, (const void *)calloc},
    {(const void *)f_realloc, (const void *)realloc},
};
#elif defined(FAIL_MALLOC)
#ifdef __GLIBC__
extern void *__libc_malloc(size_t), *__libc_calloc(size_t, size_t), *__libc_realloc(void *, size_t);
#define REAL(type, name) __libc_##name
#else
#define REAL(type, name) ((type)dlsym(RTLD_NEXT, #name))
#endif
Py_EXPORTED_SYMBOL void *malloc(size_t n)
{
    return fail_now(n) ? NULL : REAL(void *(*)(size_t), malloc)(n);
}
Py_EXPORTED_SYMBOL void *calloc(size_t k, size_t n)
{
    return fail_now(k * n) ? NULL : REAL(void *(*)(size_t, size_t), calloc)(k, n);
}
Py_EXPORTED_SYMBOL void *realloc(void *p, size_t n)
{
    return fail_now(n) ? NULL : REAL(void *(*)(void *, size_t), realloc)(p, n);
}
#ifndef __GLIBC__
/* musl's own refuses everything if only the others are replaced. posix_memalign calls it. */
Py_EXPORTED_SYMBOL void *aligned_alloc(size_t align, size_t n)
{
    return fail_now(n) ? NULL : REAL(void *(*)(size_t, size_t), aligned_alloc)(align, n);
}
#endif
#endif

#ifdef DOMAINS
static void requested(const PyMemAllocatorEx *a)
{
#ifndef FAIL_MALLOC
    /* The first domain is also used without the GIL. */
    if (strict == 2 && !tolerant && a != &orig[0] && PyErr_Occurred() != NULL) late++;
#else
    (void)a;
#endif
}
static void *h_malloc(void *ctx, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    requested(a);
    return fail_now(n) ? NULL : a->malloc(a->ctx, n);
}
static void *h_calloc(void *ctx, size_t k, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    requested(a);
    return fail_now(k * n) ? NULL : a->calloc(a->ctx, k, n);
}
static void *h_realloc(void *ctx, void *p, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    requested(a);
    return fail_now(n) ? NULL : a->realloc(a->ctx, p, n);
}
static void h_free(void *ctx, void *p)
{
    PyMemAllocatorEx *a = ctx;
    a->free(a->ctx, p);
}
#endif

#ifndef FAIL_MALLOC
static PyObject *tolerated(PyObject *f, PyObject *Py_UNUSED(none))
{
    if (strict == 2 && PyErr_Occurred() != NULL) late++;
    tolerant = 1;
    PyObject *r = PyObject_CallNoArgs(f);
    tolerant = 0;
    return r;
}

/* A function that calls f(), for STRICT below: what f itself requests after a failure is not counted, but a call of the
 * function after a failure is. */
Py_EXPORTED_SYMBOL PyObject *oom_tolerated(PyObject *f)
{
    static PyMethodDef def = {"tolerated", tolerated, METH_NOARGS, NULL};
    return PyCFunction_New(&def, f);
}

static PyObject *new_exception(PyObject *base, PyObject *Py_UNUSED(none))
{
    return PyErr_NewException("braced.Error", base, NULL);
}

/* A function that makes an exception class with this base. */
Py_EXPORTED_SYMBOL PyObject *oom_new_exception(PyObject *base)
{
    static PyMethodDef def = {"new_exception", new_exception, METH_NOARGS, NULL};
    return PyCFunction_New(&def, base);
}
#endif

#ifdef DOMAINS
static void install(void)
{
    if (installed) return;
    installed = 1;
    for (int i = FIRST; i < 3; i++) {
        PyMemAllocatorEx h = {&orig[i], h_malloc, h_calloc, h_realloc, h_free};
        PyMem_GetAllocator(domains[i], &orig[i]);
        PyMem_SetAllocator(domains[i], &h);
    }
}
#endif

/* Without the GIL, the allocators cannot be replaced while other threads use them. So they are replaced once and stay, and if
 * there will be threads this has to be called before. */
Py_EXPORTED_SYMBOL void oom_prepare(void)
{
#if defined(DOMAINS) && defined(Py_GIL_DISABLED)
    install();
#endif
}

/* Call f(*args, **kwargs) with the k-th allocation failing. `how` is a sum of ONCE, or else all from there on
 * fail, and one of these, for a collection that has become due while the garbage collector was off: COLLECT turns it
 * on right before the call, and COLLECT_THEN when the allocation fails, so that nothing starts it before.
 * STRICT, together with ONCE: oom_late() returns afterwards how many requests came while the exception was set. With one
 * set nothing may be called that can set another. Dicts, lists, numbers and short tuples are noticed,
 * too, because the freed ones that CPython has kept for the next request are taken away when the allocation fails.
 * Returns (result or None, exception or None, number of failures). */
enum { ONCE = 1, COLLECT = 2, COLLECT_THEN = 4, STRICT = 8 };
Py_EXPORTED_SYMBOL PyObject *oom_call(PyObject *f, PyObject *args, PyObject *kwargs, long k, int how)
{
#ifdef ONE_THREAD
    caller = PyThread_get_thread_ident();
#endif
#ifdef DOMAINS
    install();
#endif
    failures = late = 0;
#ifndef FAIL_MALLOC
    strict = (how & STRICT) != 0;
#endif
    failed_size = 0;
    single = (how & ONCE) != 0;
    if (how & COLLECT) PyGC_Enable();
    enable = (how & COLLECT_THEN) != 0;
    countdown = k;
    PyObject *r = PyObject_Call(f, args, kwargs);
    countdown = -1;
    enable = 0;
#ifndef FAIL_MALLOC
    strict = 0;
    for (int n = 0; n < 4 + LENGTHS; n++) {
        for (int i = 0; i < KEPT; i++) Py_CLEAR(kept[n][i]);
    }
#endif
#if defined(DOMAINS) && !defined(Py_GIL_DISABLED)
    for (int i = FIRST; i < 3; i++) {
        PyMem_SetAllocator(domains[i], &orig[i]);
    }
    installed = 0;
#endif
    PyObject *exc = NULL;
    if (r == NULL) {
        PyObject *t, *tb;
        PyErr_Fetch(&t, &exc, &tb);
        PyErr_NormalizeException(&t, &exc, &tb);
        Py_XDECREF(t);
        Py_XDECREF(tb);
    }
    PyObject *out = Py_BuildValue("(OOl)", r ? r : Py_None, exc ? exc : Py_None, failures);
    Py_XDECREF(r);
    Py_XDECREF(exc);
    return out;
}

/* From now on only requests of at least n bytes are counted and can fail, as when memory is short. */
Py_EXPORTED_SYMBOL void oom_least(size_t n)
{
    least = n;
}

/* The size of the first request that failed in the last oom_call, 0 if none did. */
Py_EXPORTED_SYMBOL size_t oom_failed_size(void)
{
    return failed_size;
}

/* See STRICT. */
Py_EXPORTED_SYMBOL long oom_late(void)
{
    return late;
}

/* Start again at 0, for sys.unraisablehook: CPython has then allocated to report an exception that it ignores. */
Py_EXPORTED_SYMBOL void oom_forget_late(void)
{
    late = 0;
}
