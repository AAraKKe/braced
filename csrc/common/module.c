/* braced: module definition, exceptions, option constants, Fragment. */
#include "braced.h"

#if PY_VERSION_HEX < 0x030C0000 /* these names became part of Python.h in 3.12 */
#include <structmember.h>
#define Py_T_OBJECT_EX T_OBJECT_EX
#define Py_READONLY READONLY
#endif
#if defined(_MSC_VER) && defined(__x86_64__)
#include <intrin.h>
#endif

PyObject *br_JSONEncodeError = NULL;
PyObject *br_JSONDecodeError = NULL;

/* ---- Fragment ---------------------------------------------------------- */

static PyObject *fragment_new(PyTypeObject *type, PyObject *args, PyObject *kwds)
{
    if ((kwds != NULL && PyDict_GET_SIZE(kwds) != 0) || PyTuple_GET_SIZE(args) != 1) {
        PyErr_SetString(PyExc_TypeError, "Fragment.__new__() takes exactly 1 positional argument");
        return NULL;
    }
    br_Fragment *self = (br_Fragment *)type->tp_alloc(type, 0);
    if (self == NULL) {
        return NULL;
    }
    self->contents = Py_NewRef(PyTuple_GET_ITEM(args, 0));
    return (PyObject *)self;
}

static void fragment_dealloc(br_Fragment *self)
{
    Py_CLEAR(self->contents);
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyMemberDef fragment_members[] = {
    {"contents", Py_T_OBJECT_EX, offsetof(br_Fragment, contents), Py_READONLY, NULL},
    {NULL, 0, 0, 0, NULL},
};

PyTypeObject br_Fragment_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "braced.Fragment",
    .tp_basicsize = sizeof(br_Fragment),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_new = fragment_new,
    .tp_dealloc = (destructor)fragment_dealloc,
    .tp_members = fragment_members,
};

/* ---- end of the interpreter --------------------------------------------- */

static void exit_capsule_destroyed(PyObject *capsule)
{
    void (*fn)(void) = (void (*)(void))PyCapsule_GetPointer(capsule, PyCapsule_GetName(capsule));
    if (fn != NULL) {
        fn();
    }
}

int br_at_interpreter_exit(const char *name, void (*fn)(void))
{
    /* Clearing this dict is one of the last steps of finalization. */
    PyObject *dict = PyInterpreterState_GetDict(PyInterpreterState_Main());
    if (dict == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    PyObject *key = PyUnicode_FromString(name);
    if (key == NULL) {
        return -1;
    }
    int r = PyDict_Contains(dict, key); /* a repeated import must not replace the capsule */
    if (r == 0) {
        PyObject *capsule = PyCapsule_New((void *)fn, name, NULL);
        r = -1;
        if (capsule != NULL) {
            r = PyDict_SetItem(dict, key, capsule);
            if (r == 0) {
                r = PyCapsule_SetDestructor(capsule, exit_capsule_destroyed);
            }
            Py_DECREF(capsule);
        }
    }
    Py_DECREF(key);
    return r < 0 ? -1 : 0;
}

static PyTypeObject pristine_fragment_type; /* as it was before PyType_Ready */
static enum { NEVER_USED, IN_USE, RELEASED } state = NEVER_USED;

static void release_module(void)
{
    PyObject *encode = br_JSONEncodeError, *decode = br_JSONDecodeError;
    /* Their base classes, which live longer, for calls from late finalizers (borrowed). */
    br_JSONEncodeError = PyExc_TypeError;
    br_JSONDecodeError = PyExc_ValueError;
    state = RELEASED;
    Py_XDECREF(encode);
    Py_XDECREF(decode);
}

/* ---- module ------------------------------------------------------------ */

/* BRACED_NO_DUMPS: the build that ships, which has only the Rust `dumps`. */
static PyMethodDef methods[] = {
#ifndef BRACED_NO_DUMPS
    {"dumps", (PyCFunction)(void (*)(void))br_dumps, METH_FASTCALL | METH_KEYWORDS,
     "dumps(obj, /, default=None, option=None)\n--\n\nReturn obj as JSON, encoded as UTF-8 bytes."},
#endif
    {"loads", (PyCFunction)br_loads, METH_O,
     "loads(obj, /)\n--\n\nParse a JSON document given as bytes, bytearray, memoryview or str."},
    {NULL, NULL, 0, NULL},
};

static int add_opt(PyObject *m, const char *name, unsigned value)
{
    return PyModule_AddIntConstant(m, name, (long)value);
}

/* A 32-bit system can be older than SSE2, which setup.py has the compiler use: not before the check. */
#if defined(__i386__) && defined(__clang__)
#define BR_ANY_CPU __attribute__((noinline, target("no-sse"))) /* it ignores all if it sees fpmath= */
#elif defined(__i386__)
#define BR_ANY_CPU __attribute__((noinline, target("no-sse,fpmath=387")))
#else
#define BR_ANY_CPU
#endif
#if defined(__x86_64__) || defined(__i386__)
/* Whether the CPU has what the Rust module is compiled for, see rust/build.py. */
#ifdef __i386__
#define BR_CPU_NEEDS "SSSE3 and SSE4.1"
#else
#define BR_CPU_NEEDS "SSE4.2 and POPCNT (x86-64-v2)"
#endif
static BR_ANY_CPU int cpu_is_supported(void)
{
#ifdef _MSC_VER
    int r[4]; /* EAX, EBX, ECX, EDX */
    __cpuid(r, 0);
    if (r[0] < 1) {
        return 0;
    }
    __cpuid(r, 1);
    const unsigned ecx = (unsigned)r[2];
    return (ecx >> 20 & 1) && (ecx >> 23 & 1);
#else
    __builtin_cpu_init();
#ifdef __i386__
    return __builtin_cpu_supports("sse2") && __builtin_cpu_supports("sse3") && __builtin_cpu_supports("ssse3")
           && __builtin_cpu_supports("sse4.1");
#else
    return __builtin_cpu_supports("sse4.2") && __builtin_cpu_supports("popcnt");
#endif
#endif
}
#endif

/* Called by create_module only. */
static __attribute__((noinline)) PyObject *make_module(void)
{
    PyObject *m = PyModule_New("braced._braced");
    if (m == NULL) {
        return NULL;
    }
    if (PyModule_AddStringConstant(m, "__version__", BRACED_VERSION) < 0) {
        goto fail;
    }
    if (state == NEVER_USED) {
        pristine_fragment_type = br_Fragment_Type;
    }
    else if (state == RELEASED) {
        /* What PyType_Ready stored in it belonged to an interpreter that is gone. */
        br_Fragment_Type = pristine_fragment_type;
        br_JSONEncodeError = br_JSONDecodeError = NULL;
    }
    state = IN_USE;
    if (br_at_interpreter_exit("braced.module", release_module) < 0) {
        goto fail;
    }

    /* JSONEncodeError(TypeError), JSONDecodeError(json.JSONDecodeError): same bases as orjson.
     * A second import gets the classes of the first: _dumps_rs and the code that imported the
     * module before still refer to them. */
    if (br_JSONEncodeError == NULL) {
        br_JSONEncodeError = PyErr_NewException("braced.JSONEncodeError", PyExc_TypeError, NULL);
    }
    if (br_JSONEncodeError == NULL ||
        PyModule_AddObjectRef(m, "JSONEncodeError", br_JSONEncodeError) < 0) {
        goto fail;
    }
    PyObject *json = PyImport_ImportModule("json");
    if (json == NULL) {
        goto fail;
    }
    PyObject *base = PyObject_GetAttrString(json, "JSONDecodeError");
    Py_DECREF(json);
    if (base == NULL) {
        goto fail;
    }
    if (br_JSONDecodeError == NULL) {
        br_JSONDecodeError = PyErr_NewException("braced.JSONDecodeError", base, NULL);
    }
    Py_DECREF(base);
    if (br_JSONDecodeError == NULL ||
        PyModule_AddObjectRef(m, "JSONDecodeError", br_JSONDecodeError) < 0) {
        goto fail;
    }

    if (PyType_Ready(&br_Fragment_Type) < 0 ||
        PyModule_AddObjectRef(m, "Fragment", (PyObject *)&br_Fragment_Type) < 0) {
        goto fail;
    }

    if (add_opt(m, "OPT_APPEND_NEWLINE", BR_OPT_APPEND_NEWLINE) < 0 ||
        add_opt(m, "OPT_CACHE_UTF8", BR_OPT_CACHE_UTF8) < 0 ||
        add_opt(m, "OPT_INDENT_2", BR_OPT_INDENT_2) < 0 ||
        add_opt(m, "OPT_NAIVE_UTC", BR_OPT_NAIVE_UTC) < 0 ||
        add_opt(m, "OPT_NON_STR_KEYS", BR_OPT_NON_STR_KEYS) < 0 ||
        add_opt(m, "OPT_OMIT_MICROSECONDS", BR_OPT_OMIT_MICROSECONDS) < 0 ||
        add_opt(m, "OPT_PASSTHROUGH_DATACLASS", BR_OPT_PASSTHROUGH_DATACLASS) < 0 ||
        add_opt(m, "OPT_PASSTHROUGH_DATETIME", BR_OPT_PASSTHROUGH_DATETIME) < 0 ||
        add_opt(m, "OPT_PASSTHROUGH_SUBCLASS", BR_OPT_PASSTHROUGH_SUBCLASS) < 0 ||
        add_opt(m, "OPT_SERIALIZE_DATACLASS", BR_OPT_SERIALIZE_DATACLASS) < 0 ||
        add_opt(m, "OPT_SERIALIZE_NUMPY", BR_OPT_SERIALIZE_NUMPY) < 0 ||
        add_opt(m, "OPT_SERIALIZE_UUID", BR_OPT_SERIALIZE_UUID) < 0 ||
        add_opt(m, "OPT_SORT_KEYS", BR_OPT_SORT_KEYS) < 0 ||
        add_opt(m, "OPT_STRICT_INTEGER", BR_OPT_STRICT_INTEGER) < 0 ||
        add_opt(m, "OPT_UTC_Z", BR_OPT_UTC_Z) < 0) {
        goto fail;
    }

#ifndef BRACED_NO_DUMPS
    if (br_dumps_init(m) < 0) {
        goto fail;
    }
#endif
    if (br_loads_init(m) < 0) {
        goto fail;
    }
    return m;

fail:
    Py_DECREF(m);
    return NULL;
}

/* The only way to get a module object, called in the interpreter that does the import. Does
 * everything, so that there never is a module that is not completely set up.
 *
 * Other interpreters than the main one are refused. The caches and classes of this module are
 * shared by the whole process, and an interpreter that runs a method of json.JSONDecodeError,
 * the base of ours, leaves pointers to its own objects in the bytecode: our exception must not
 * be raised in a second interpreter. This cannot be checked in PyInit__braced: for a
 * module that is created there (single-phase initialization), CPython copies the module dict
 * into later interpreters without calling anything, and since 3.13 it calls PyInit in the main
 * interpreter whoever imports. */
static BR_ANY_CPU PyObject *create_module(PyObject *spec, PyModuleDef *def)
{
    if (PyInterpreterState_Get() != PyInterpreterState_Main()) {
        PyErr_SetString(PyExc_ImportError, "braced does not support subinterpreters");
        return NULL;
    }
#if defined(__x86_64__) || defined(__i386__)
    /* Here, because the Rust module is imported after this one. */
    if (!cpu_is_supported()) {
        PyErr_SetString(PyExc_ImportError, "braced needs a CPU with " BR_CPU_NEEDS);
        return NULL;
    }
#endif
    return make_module();
}

static PyModuleDef_Slot slots[] = {
    {Py_mod_create, (void *)create_module},
#if PY_VERSION_HEX >= 0x030C0000
    /* Isolated interpreters are then refused by CPython itself, before create_module. */
    {Py_mod_multiple_interpreters, Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED},
#endif
    {0, NULL},
};

static struct PyModuleDef moduledef = {
    PyModuleDef_HEAD_INIT,
    .m_name = "braced._braced",
    .m_doc = "braced native core",
    .m_size = 0,
    .m_methods = methods,
    .m_slots = slots,
};

BR_ANY_CPU PyMODINIT_FUNC PyInit__braced(void)
{
    return PyModuleDef_Init(&moduledef);
}
