/* Makes allocations fail: wraps all three CPython allocator domains and fails the k-th allocation
 * (alone, or with every later one). Loaded with ctypes.PyDLL by tests/security/test_dumps_oom.py
 * and test_loads_oom.py.
 *
 * With FAIL_MALLOC it wraps malloc, calloc and realloc of the whole process instead, for the thread
 * that makes the call. That reaches what does not use CPython's allocators: Rust, and the C library
 * itself. Not for Windows. It has to be preloaded, and PYTHONMALLOC=malloc sends CPython there, too. */
#define PY_SSIZE_T_CLEAN
#define _GNU_SOURCE
#include <Python.h>
#ifdef FAIL_MALLOC
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>

static pthread_t caller; /* while countdown >= 0 */
#else

static PyMemAllocatorEx orig[3];
static const PyMemAllocatorDomain domains[3] = {PYMEM_DOMAIN_RAW, PYMEM_DOMAIN_MEM,
                                                PYMEM_DOMAIN_OBJ};
#endif
static long countdown = -1; /* < 0: disarmed; 0: failing */
static int single;
static long failures;
static size_t failed_size; /* of the first request that failed */

static int fail_now(size_t n)
{
    if (countdown < 0) return 0;
#ifdef FAIL_MALLOC
    if (!pthread_equal(caller, pthread_self())) return 0;
#endif
    if (countdown > 0) {
        countdown--;
        return 0;
    }
    if (failures++ == 0) failed_size = n;
    if (single) countdown = -1;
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
#else
static void *h_malloc(void *ctx, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    return fail_now(n) ? NULL : a->malloc(a->ctx, n);
}
static void *h_calloc(void *ctx, size_t k, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    return fail_now(k * n) ? NULL : a->calloc(a->ctx, k, n);
}
static void *h_realloc(void *ctx, void *p, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    return fail_now(n) ? NULL : a->realloc(a->ctx, p, n);
}
static void h_free(void *ctx, void *p)
{
    PyMemAllocatorEx *a = ctx;
    a->free(a->ctx, p);
}
#endif

/* Call f(*args, **kwargs) with the k-th allocation failing (one failure if once, else all from
 * there on). Returns (result or None, exception or None, number of failures). */
Py_EXPORTED_SYMBOL PyObject *oom_call(PyObject *f, PyObject *args, PyObject *kwargs, long k, int once)
{
#ifdef FAIL_MALLOC
    caller = pthread_self();
#else
    for (int i = 0; i < 3; i++) {
        PyMemAllocatorEx h = {&orig[i], h_malloc, h_calloc, h_realloc, h_free};
        PyMem_GetAllocator(domains[i], &orig[i]);
        PyMem_SetAllocator(domains[i], &h);
    }
#endif
    failures = 0;
    failed_size = 0;
    single = once;
    countdown = k;
    PyObject *r = PyObject_Call(f, args, kwargs);
    countdown = -1;
#ifndef FAIL_MALLOC
    for (int i = 0; i < 3; i++) {
        PyMem_SetAllocator(domains[i], &orig[i]);
    }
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

/* The size of the first request that failed in the last oom_call, 0 if none did. */
Py_EXPORTED_SYMBOL size_t oom_failed_size(void)
{
    return failed_size;
}
