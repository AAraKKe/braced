/* Embeds CPython and runs several Py_Initialize / Py_FinalizeEx cycles in one process, each
 * of which imports braced, fills its caches and uses the entries (test_loads_reinit.py).
 *
 *   reinit CYCLES [sub,without,full]
 *
 * "sub": in every cycle a subinterpreter tries to import it before and after the main
 * interpreter does, and must be refused.
 * "without": no braced, for comparison; "full": dumps and Fragment are in the build.
 * Prints for every cycle how many memory blocks were in use before and after Py_FinalizeEx,
 * counted from the end of Py_Initialize. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#include <process.h>
#else
#include <unistd.h>
#endif

static void on_signal(int sig)
{
    _exit(sig); /* no crash dialog on macOS and Windows */
}

/* ---- blocks that are still allocated -------------------------------------- */

static PyMemAllocatorEx next[2];
static long blocks = 0;

static void *count_malloc(void *ctx, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    void *p = a->malloc(a->ctx, n);
    blocks += p != NULL;
    return p;
}

static void *count_calloc(void *ctx, size_t k, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    void *p = a->calloc(a->ctx, k, n);
    blocks += p != NULL;
    return p;
}

static void *count_realloc(void *ctx, void *old, size_t n)
{
    PyMemAllocatorEx *a = ctx;
    void *p = a->realloc(a->ctx, old, n);
    blocks += p != NULL && old == NULL;
    return p;
}

static void count_free(void *ctx, void *p)
{
    PyMemAllocatorEx *a = ctx;
    blocks -= p != NULL;
    a->free(a->ctx, p);
}

static void count_blocks(void)
{
    static const PyMemAllocatorDomain domains[2] = {PYMEM_DOMAIN_MEM, PYMEM_DOMAIN_OBJ};
    for (int i = 0; i < 2; i++) {
        PyMemAllocatorEx a;
        PyMem_GetAllocator(domains[i], &a);
        if (a.malloc != count_malloc) { /* some versions reset the allocators at start-up */
            next[i] = a;
            a = (PyMemAllocatorEx){&next[i], count_malloc, count_calloc, count_realloc, count_free};
            PyMem_SetAllocator(domains[i], &a);
        }
    }
}

/* ---- calls after the caches are gone --------------------------------------- */

static PyObject *late_loads = NULL;
static int late_calls = 0;

static void late(PyObject *capsule)
{
    for (int i = 0; i < 3; i++) {
        PyObject *r = PyObject_CallFunction(
            late_loads, "y", "[{\"a\": 1, \"late key\": \"late value\"}, {\"a\": 70000, \"b\": [1.5, null]}]");
        if (r == NULL || !PyList_Check(r) || PyList_Size(r) != 2 ||
            PyDict_Size(PyList_GetItem(r, 0)) != 2) {
            fprintf(stderr, "late call failed\n");
            _exit(90);
        }
        Py_DECREF(r);
        if (PyObject_CallFunction(late_loads, "y", "[1,") != NULL ||
            !PyErr_ExceptionMatches(PyExc_ValueError)) {
            fprintf(stderr, "late error is wrong\n");
            _exit(91);
        }
        PyErr_Clear();
        late_calls++;
    }
    Py_CLEAR(late_loads);
}

static int register_late(void)
{
    PyObject *m = PyImport_ImportModule("braced");
    PyObject *c = PyCapsule_New(&late_calls, NULL, late);
    late_loads = m == NULL ? NULL : PyObject_GetAttrString(m, "loads");
    /* Cleared in insertion order, so after the entries that braced made at import. */
    int r = c == NULL || late_loads == NULL
        ? -1
        : PyDict_SetItemString(PyInterpreterState_GetDict(PyInterpreterState_Get()), "late", c);
    Py_XDECREF(m);
    Py_XDECREF(c);
    return r;
}

/* ---- one cycle --------------------------------------------------------------- */

static const char script[] =
    "import json\n"
    "import braced\n"
    "fast = braced._braced.fast_objects\n"
    "def check(v):\n"
    "    s = json.dumps(v)\n"
    "    for _ in range(4): assert braced.loads(s) == v, s[:200]\n"
    "check([{'alpha': 1, 'beta': 2, 'n': [i, i * 1000, -i]} for i in range(3000)])\n"
    "for j in range(40):\n"
    "    check([{f'k_{cycle}_{j}_{i}': f'v_{cycle}_{j}_{i}', 'same': 1} for i in range(80)])\n"
    "check([{f'big{n}_{i}': i for i in range(n)} for n in (5, 31, 85, 90)] * 3)\n"
    "check([[i] for i in range(3000)])\n"
    "for bad in ('[1', '{\"a\" 1}', '[01]'):\n"
    "    try: braced.loads(bad)\n"
    "    except braced.JSONDecodeError as e: assert isinstance(e, ValueError)\n"
    "    else: raise SystemExit(1)\n"
    "if hasattr(braced, 'Fragment') and hasattr(braced, 'dumps') and full:\n"
    "    assert braced.dumps({'a': braced.Fragment(b'[1]')}) == b'{\"a\":[1]}'\n"
    "    assert isinstance(braced.Fragment(b'1'), braced.Fragment)\n"
    "    try: braced.dumps({1, 2})\n"
    "    except braced.JSONEncodeError as e: assert isinstance(e, TypeError)\n"
    "class Cycle:\n"
    "    def __init__(self, loads): self.me, self.loads = self, loads\n"
    "    def __del__(self): assert self.loads('[{\"alpha\":1,\"beta\":2}]') == [{'alpha': 1, 'beta': 2}]\n"
    "keep = Cycle(braced.loads)\n";

static int run(int cycle, int full, int without)
{
    if (without) {
        return PyRun_SimpleString("import json; json.loads(json.dumps([1]))");
    }
    char line[64];
    snprintf(line, sizeof(line), "cycle, full = %d, %d\n", cycle, full);
    return PyRun_SimpleString(line) != 0 || PyRun_SimpleString(script) != 0;
}

/* A new legacy subinterpreter must not get the module. Without the GIL, CPython refuses it before the module can. */
#ifdef Py_GIL_DISABLED
#define REFUSAL "module braced._braced does not support loading in subinterpreters"
#else
#define REFUSAL "braced does not support subinterpreters"
#endif
static int refused_in_subinterpreter(void)
{
    PyThreadState *main_state = PyThreadState_Get();
    PyThreadState *other = Py_NewInterpreter();
    if (other == NULL) {
        return 0;
    }
    int r = PyRun_SimpleString(
        "for _ in range(2):\n"
        "    try: import braced\n"
        "    except ImportError as e: assert str(e) == '" REFUSAL "', e\n"
        "    else: raise AssertionError('not refused')\n"
        "import json; assert json.loads('[1]') == [1]\n");
    Py_EndInterpreter(other);
    PyThreadState_Swap(main_state);
    return r == 0;
}

int main(int argc, char **argv)
{
    static const int signals[] = {SIGSEGV, SIGABRT, SIGILL, SIGFPE,
#ifndef _WIN32
                                  SIGBUS, SIGTRAP
#endif
    };
    for (size_t i = 0; i < sizeof(signals) / sizeof(signals[0]); i++) {
        signal(signals[i], on_signal);
    }
    const int cycles = argc > 1 ? atoi(argv[1]) : 3;
    const int sub = argc > 2 && strstr(argv[2], "sub") != NULL;
    const int full = argc > 2 && strstr(argv[2], "full") != NULL;
    const int without = argc > 2 && strstr(argv[2], "without") != NULL;
    for (int i = 0; i < cycles; i++) {
        Py_Initialize();
        /* Start-up allocations are not counted, but freeing them is, so only the difference
         * between two runs of the same number of cycles means something. */
        blocks = 0;
        count_blocks();
        if (sub && !refused_in_subinterpreter()) {
            return 93;
        }
        if (run(i, full, without) != 0 || (!without && register_late() < 0)) {
            return 94;
        }
        if (sub && !refused_in_subinterpreter()) {
            return 97;
        }
        const long before = blocks;
        if (Py_FinalizeEx() != 0) {
            return 95;
        }
        if (!without && late_calls != 3 * (i + 1)) {
            fprintf(stderr, "late calls: %d\n", late_calls);
            return 96;
        }
        printf("%ld %ld\n", before, blocks);
        fflush(stdout);
    }
    return 0;
}
