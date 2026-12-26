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
int br_dumps_init(PyObject *module);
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
