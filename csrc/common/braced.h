/* braced: shared declarations. */
#ifndef BRACED_H
#define BRACED_H

#define PY_SSIZE_T_CLEAN
#include <Python.h>
#if PY_VERSION_HEX < 0x030B0000
#error "braced needs CPython 3.11 or newer"
#endif
#if defined(_MSC_VER) && !defined(__clang__)
#error "on Windows, braced is compiled with clang-cl, see docs/building.md"
#endif
#if defined(Py_GIL_DISABLED) && PY_VERSION_HEX < 0x030E0000
#error "of the free-threaded builds of Python, braced needs 3.14 or newer"
#endif
#if defined(Py_GIL_DISABLED) && SIZEOF_VOID_P != 8
#error "braced supports free-threaded builds of Python on 64-bit systems only"
#endif
#include <stdint.h>
#include <stddef.h>

/* BRACED_VERSION is defined by setup.py, from pyproject.toml. */

/* Option flags: the values are orjson's, so that callers can swap imports, and one more. */
#define BR_OPT_INDENT_2              (1u << 0)
#define BR_OPT_NAIVE_UTC             (1u << 1)
#define BR_OPT_NON_STR_KEYS          (1u << 2)
#define BR_OPT_OMIT_MICROSECONDS     (1u << 3)
#define BR_OPT_SERIALIZE_NUMPY       (1u << 4)
#define BR_OPT_SORT_KEYS             (1u << 5)
#define BR_OPT_STRICT_INTEGER        (1u << 6)
#define BR_OPT_UTC_Z                 (1u << 7)
#define BR_OPT_PASSTHROUGH_SUBCLASS  (1u << 8)
#define BR_OPT_PASSTHROUGH_DATETIME  (1u << 9)
#define BR_OPT_APPEND_NEWLINE        (1u << 10)
#define BR_OPT_PASSTHROUGH_DATACLASS (1u << 11)
#define BR_OPT_SERIALIZE_DATACLASS   0u /* deprecated no-op */
#define BR_OPT_SERIALIZE_UUID        0u /* deprecated no-op */
#define BR_OPT_CACHE_UTF8            (1u << 24) /* braced only: far from orjson's bits */
#define BR_OPT_ALL                   (((1u << 12) - 1) | BR_OPT_CACHE_UTF8)

/* Container nesting limits. dumps matches orjson; loads is iterative. */
#define BR_DUMPS_MAX_DEPTH 254
#define BR_LOADS_MAX_DEPTH 1024

#define BR_LIKELY(x)   __builtin_expect(!!(x), 1)
#define BR_UNLIKELY(x) __builtin_expect(!!(x), 0)

/* Between these two nobody else changes `object`, if everybody who does uses such a section, too, as CPython does. Only as
 * long as this thread waits for nothing in between: then CPython gives the lock to others for that time. So no call that can
 * wait, or allocates, or releases a reference. With the GIL they are empty. */
#ifdef Py_GIL_DISABLED
#define BR_BEGIN_SECTION(object) Py_BEGIN_CRITICAL_SECTION(object)
#define BR_END_SECTION() Py_END_CRITICAL_SECTION()
#else
#define BR_BEGIN_SECTION(object) {
#define BR_END_SECTION() }
#endif

/* For tests: other threads run here, at places where that is possible and hardly ever happens. The value of
 * BRACED_TEST_STOPS is for how many milliseconds; with 0 this thread goes on as soon as it may. */
#if defined(BRACED_TEST_STOPS) && defined(Py_GIL_DISABLED)
#ifdef _WIN32
/* Not <windows.h>, which has macros with names such as `small`. */
__declspec(dllimport) void __stdcall Sleep(unsigned long);
#define BR_SLEEP(ms) Sleep(ms)
#else
#include <unistd.h>
#define BR_SLEEP(ms) usleep((ms) * 1000)
#endif
#define BR_TEST_STOP()                    \
    do {                                  \
        Py_BEGIN_ALLOW_THREADS            \
        if (BRACED_TEST_STOPS > 0) {      \
            BR_SLEEP(BRACED_TEST_STOPS);  \
        }                                 \
        Py_END_ALLOW_THREADS              \
    } while (0)
#else
#define BR_TEST_STOP() ((void)0)
#endif

/* A pointer that one thread sets once while others may read it. */
#ifdef Py_GIL_DISABLED
#define BR_PUBLISHED(at) __atomic_load_n((at), __ATOMIC_ACQUIRE)
#else
#define BR_PUBLISHED(at) (*(at))
#endif

/* Module-level objects, created at the first import (module.c). */
extern PyObject *br_JSONEncodeError;
extern PyObject *br_JSONDecodeError;
extern PyTypeObject br_Fragment_Type;

/* Fragment: pre-serialized JSON to splice into dumps output. */
typedef struct {
    PyObject_HEAD
    PyObject *contents; /* bytes or str, owned */
} br_Fragment;

/* Entry points. */
PyObject *br_dumps(PyObject *module, PyObject *const *args, Py_ssize_t nargs, PyObject *kwnames);
PyObject *br_loads(PyObject *module, PyObject *obj);

/* One-time setup hooks for each half; return 0 on success, -1 with an exception set. */
int br_dumps_init(void); /* not by two threads at the same time */
void br_dumps_forget(void); /* like br_loads_forget */
int br_loads_init(PyObject *module);

/* Around everything that uses the static variables of loads while Python code can run: a parse, and the import. In between,
 * br_loads_release does not let go of them; the last br_loads_leave does then. */
void br_loads_enter(void);
void br_loads_leave(void);

#if PY_VERSION_HEX < 0x030D0000
#define Py_IsFinalizing _Py_IsFinalizing /* its name until then */
#endif

/* What module.c calls at the end. The main interpreter is being finalized, but Python code can still run, and references
 * can still be released. Let go of everything in static variables. Calls that follow work without them. */
void br_loads_release(void);
/* The interpreter is gone, with all objects: reset the static variables without looking at what they refer to, because a
 * host can call Py_Initialize() and import the module again. */
void br_loads_forget(void);

#endif
