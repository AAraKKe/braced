/* Makes allocations fail: wraps all three CPython allocator domains and fails the k-th allocation
 * (alone, or with every later one). Loaded with ctypes.PyDLL by tests/security/test_dumps_oom.py
 * and test_loads_oom.py. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>

static PyMemAllocatorEx orig[3];
static const PyMemAllocatorDomain domains[3] = {PYMEM_DOMAIN_RAW, PYMEM_DOMAIN_MEM,
                                                PYMEM_DOMAIN_OBJ};
static long countdown = -1; /* < 0: disarmed; 0: failing */
static int single;
static long failures;

static int fail_now(void)
{
    if (countdown < 0) return 0;
    if (countdown > 0) {
        countdown--;
        return 0;
    }
    failures++;
    if (single) countdown = -1;
    return 1;
}
static void *h_malloc(void *ctx, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    return fail_now() ? NULL : a->malloc(a->ctx, n);
}
static void *h_calloc(void *ctx, size_t k, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    return fail_now() ? NULL : a->calloc(a->ctx, k, n);
}
static void *h_realloc(void *ctx, void *p, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    return fail_now() ? NULL : a->realloc(a->ctx, p, n);
}
static void h_free(void *ctx, void *p)
{
    PyMemAllocatorEx *a = ctx;
    a->free(a->ctx, p);
}

/* Call f(*args, **kwargs) with the k-th allocation failing (one failure if once, else all from
 * there on). Returns (result or None, exception or None, number of failures). */
Py_EXPORTED_SYMBOL PyObject *oom_call(PyObject *f, PyObject *args, PyObject *kwargs, long k, int once)
{
    for (int i = 0; i < 3; i++) {
        PyMemAllocatorEx h = {&orig[i], h_malloc, h_calloc, h_realloc, h_free};
        PyMem_GetAllocator(domains[i], &orig[i]);
        PyMem_SetAllocator(domains[i], &h);
    }
    failures = 0;
    single = once;
    countdown = k;
    PyObject *r = PyObject_Call(f, args, kwargs);
    countdown = -1;
    for (int i = 0; i < 3; i++) {
        PyMem_SetAllocator(domains[i], &orig[i]);
    }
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
