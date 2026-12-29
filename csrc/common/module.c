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
#ifdef Py_GIL_DISABLED
#ifdef _WIN32
__declspec(dllimport) int __stdcall SwitchToThread(void); /* not <windows.h>, see braced.h */
#define YIELD() SwitchToThread()
#else
#include <sched.h>
#define YIELD() sched_yield()
#endif
#endif

PyObject *br_JSONEncodeError = NULL;
PyObject *br_JSONDecodeError = NULL;

/* Without the GIL several threads can import the module at the same time, although not through an import statement: that
 * lets one thread do it while others wait. What the import changes for the whole process is done once, either by an atomic
 * operation (PUBLISH) or with the lock.
 *
 * The lock is only for calls that run no Python code, or a thread that has it could ask for it again. When Python is
 * ending, it can belong to a thread that is stopped for ever, but then there is no other one that it could protect from.
 *
 * It is not a PyMutex. CPython keeps a list of the threads that wait for one, and those that it stopped at the end stay
 * there. In the next interpreter it would pass the mutex on to one of them (mutex_unpark), and nobody would get it again. */
#ifdef Py_GIL_DISABLED
#define PUBLISH(at, new) __atomic_compare_exchange_n((at), &(PyObject *){NULL}, (new), 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)
static char importing = 0;
static int lock_import(void)
{
    while (__atomic_exchange_n(&importing, 1, __ATOMIC_ACQUIRE)) {
        if (Py_IsFinalizing()) {
            return 0;
        }
        Py_BEGIN_ALLOW_THREADS
        YIELD();
        Py_END_ALLOW_THREADS
    }
    return 1;
}
static void unlock_import(int locked)
{
    if (locked) {
        __atomic_store_n(&importing, 0, __ATOMIC_RELEASE);
    }
}
#else
#define PUBLISH(at, new) (*(at) == NULL ? (*(at) = (new), 1) : 0)
static int lock_import(void) { return 0; }
static void unlock_import(int locked) {}
#endif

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

#define FRAGMENT_TYPE {                           \
    PyVarObject_HEAD_INIT(NULL, 0)                \
    .tp_name = "braced.Fragment",                 \
    .tp_basicsize = sizeof(br_Fragment),          \
    .tp_flags = Py_TPFLAGS_DEFAULT,               \
    .tp_new = fragment_new,                       \
    .tp_dealloc = (destructor)fragment_dealloc,   \
    .tp_members = fragment_members,               \
}
PyTypeObject br_Fragment_Type = FRAGMENT_TYPE;
static const PyTypeObject pristine_fragment_type = FRAGMENT_TYPE; /* as it is before PyType_Ready */

/* ---- end of the interpreter --------------------------------------------- */

/* Set once, by SET and with lock_import. IS_SET needs no lock, so an import that finds all of them set takes none. */
#define IS_SET(flag) __atomic_load_n(&(flag), __ATOMIC_ACQUIRE)
#define SET(flag) __atomic_store_n(&(flag), 1, __ATOMIC_RELEASE)
static int registered = 0;   /* forget() will be called */
static int capsule_made = 0; /* release() will be called; not without `registered` */
static int fragment_ready = 0;
static int released = 0;     /* between release() and forget(); then there is only one thread */

/* Called by CPython when the interpreter is gone, and nothing can prevent that. If there still is an object that is
 * referred to here, it is a leak, but nothing of it is used in the next interpreter. */
static void forget(void)
{
    br_loads_forget();
#ifndef BRACED_NO_DUMPS
    br_dumps_forget();
#endif
    br_JSONEncodeError = br_JSONDecodeError = NULL;
    br_Fragment_Type = pristine_fragment_type;
    registered = capsule_made = fragment_ready = released = 0;
#ifdef Py_GIL_DISABLED
    importing = 0;
#endif
}

/* The destructor of the capsule in the dict of the interpreter. Clearing that dict is one of the last steps of
 * finalization, so this is the time to release objects. But gc.get_objects() can find the dict, always since 3.13,
 * before if an object in it is known to the collector, so Python code can take the capsule out at any time. Before
 * the end everything then stays as it is until forget(). */
static void release(PyObject *capsule)
{
    if (!Py_IsFinalizing()) {
        return;
    }
    /* A finalizer can have done it, too, even in the middle of a call of loads or of an import; br_loads_release allows
     * for that. */
    br_loads_release();
    if (!released) {
        PyObject *encode = br_JSONEncodeError, *decode = br_JSONDecodeError;
        /* Their base classes, which live longer, for calls from late finalizers (borrowed). */
        br_JSONEncodeError = PyExc_TypeError;
        br_JSONDecodeError = PyExc_ValueError;
        released = 1;
        Py_XDECREF(encode);
        Py_XDECREF(decode);
    }
}

/* Each of the two once for every interpreter, except that two threads can both make a capsule: the second one then takes the
 * place of the first in the dict, and release() does nothing, because Python is not ending. */
static int register_end(void)
{
    PyObject *dict = NULL;
    if (IS_SET(capsule_made)) {
        return 0;
    }
    const int locked = lock_import();
    if (!registered && Py_AtExit(forget) == 0) {
        SET(registered);
    }
    const int will_forget = registered, will_release = capsule_made;
    if (will_forget && !will_release) {
        dict = PyInterpreterState_GetDict(PyInterpreterState_Main());
    }
    unlock_import(locked);
    if (!will_forget) {
        PyErr_SetString(PyExc_ImportError, "braced cannot be imported: no room for another function of Py_AtExit");
        return -1;
    }
    if (will_release) {
        return 0;
    }
    if (dict == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    /* With an address, because a process can have loaded several copies of this library. */
    PyObject *key = PyUnicode_FromFormat("braced._braced %p", (void *)&registered);
    PyObject *capsule = key == NULL ? NULL : PyCapsule_New(&registered, NULL, release);
    const int r = capsule == NULL ? -1 : PyDict_SetItem(dict, key, capsule); /* can run Python code: other keys */
    Py_XDECREF(key);
    Py_XDECREF(capsule);
    if (r == 0) {
        const int again = lock_import();
        SET(capsule_made);
        unlock_import(again);
    }
    return r;
}

/* Not PyType_Ready alone: it changes the flags of the type before it takes a lock of its own. */
static int make_fragment_type(void)
{
    if (IS_SET(fragment_ready)) {
        return 0;
    }
    const int locked = lock_import();
    const int r = PyType_Ready(&br_Fragment_Type);
    if (r == 0) {
        SET(fragment_ready);
    }
    unlock_import(locked);
    return r;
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

/* Creates the class at *at, unless it is there. Other code can run in the meantime and import this module,
 * too; then its class stays. */
static int make_exception(PyObject **at, const char *name, PyObject *base)
{
    if (BR_PUBLISHED(at) == NULL) {
        PyObject *made = PyErr_NewException(name, base, NULL);
        if (made == NULL) {
            return -1;
        }
        if (!PUBLISH(at, made)) {
            Py_DECREF(made);
        }
    }
    return 0;
}

#ifdef Py_GIL_DISABLED
/* 3.14.0 changes the name of a type while other threads may read it, and `dumps` does so for its messages. */
static int release_is_supported(void)
{
    return Py_Version >= 0x030E01F0;
}
#endif

#define TOO_LATE "braced cannot be imported at the end of the interpreter"

/* A module with everything in it, for make_module. */
static PyObject *new_module(void)
{
    PyObject *m = PyModule_New("braced._braced");
    if (m == NULL) {
        return NULL;
    }
    if (PyModule_AddStringConstant(m, "__version__", BRACED_VERSION) < 0) {
        goto fail;
    }
    if (register_end() < 0) {
        goto fail;
    }

    /* JSONEncodeError(TypeError), JSONDecodeError(json.JSONDecodeError): same bases as orjson.
     * A second import gets the classes of the first: _dumps_rs and the code that imported the
     * module before still refer to them. */
    if (make_exception(&br_JSONEncodeError, "braced.JSONEncodeError", PyExc_TypeError) < 0 ||
        PyModule_AddObjectRef(m, "JSONEncodeError", BR_PUBLISHED(&br_JSONEncodeError)) < 0) {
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
    const int made = make_exception(&br_JSONDecodeError, "braced.JSONDecodeError", base);
    Py_DECREF(base);
    if (made < 0 ||
        PyModule_AddObjectRef(m, "JSONDecodeError", BR_PUBLISHED(&br_JSONDecodeError)) < 0) {
        goto fail;
    }

    if (make_fragment_type() < 0 ||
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
    const int locked = lock_import();
    const int r = br_dumps_init();
    unlock_import(locked);
    if (r < 0) {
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

/* Called by create_module only, once the processor is known to be a supported one. */
static __attribute__((noinline)) PyObject *make_module(void)
{
    if (released) {
        PyErr_SetString(PyExc_ImportError, TOO_LATE);
        return NULL;
    }
    br_loads_enter();
    PyObject *m = new_module();
    if (m != NULL && released) {
        Py_CLEAR(m);
        PyErr_SetString(PyExc_ImportError, TOO_LATE);
    }
    br_loads_leave();
    return m;
}

/* The only way to get a module object, called in the interpreter that does the import. Does
 * everything, so that there never is a module that is not completely set up.
 *
 * Much of it can run Python code, which can take the capsule of register_end out of its dict. If Python is ending, that
 * calls release(). So the import counts as a call, during which nothing that it uses is released, and `released` is
 * looked at again at its end. Then the module has the wrong classes, and nobody gets it.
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
#ifdef Py_GIL_DISABLED
    if (!release_is_supported()) {
        PyErr_SetString(PyExc_ImportError, "braced needs Python 3.14.1 or newer if that is a free-threaded build");
        return NULL;
    }
#endif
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
#if defined(Py_GIL_DISABLED) && defined(BRACED_NO_DUMPS) /* the C `dumps` needs the GIL: importing it switches that on */
    {Py_mod_gil, Py_MOD_GIL_NOT_USED},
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
    /* The first call writes to the definition, and marks it as done before all of that is there. The mark outlives the
     * interpreter, and so does `defined`. */
    static int defined = 0;
    const int locked = IS_SET(defined) ? 0 : lock_import();
    PyObject *def = PyModuleDef_Init(&moduledef);
    if (def != NULL) {
        SET(defined);
    }
    unlock_import(locked);
    return def;
}
