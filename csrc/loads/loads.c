/* braced: loads() entry point: input acquisition, lifetime, error reporting. */
#include "parser.h"
#include "pool.h"

/* Mostly the texts of yyjson (MIT, see THIRD-PARTY-NOTICES.md), which programs written for orjson
 * may look for. */
static const char *const messages[] = {
    [BR_E_EMPTY] = "input data is empty",
    [BR_E_EOF] = "unexpected end of data",
    [BR_E_UTF8] = "str is not valid UTF-8: surrogates not allowed",
    [BR_E_VALUE] = "unexpected character, expected a JSON value",
    [BR_E_LITERAL_TRUE] = "invalid literal, expected 'true'",
    [BR_E_LITERAL_FALSE] = "invalid literal, expected 'false'",
    [BR_E_LITERAL_NULL] = "invalid literal, expected 'null'",
    [BR_E_KEY] = "unexpected character, expected a string key",
    [BR_E_COLON] = "unexpected character, expected ':' after key",
    [BR_E_ARR_SEP] = "unexpected character, expected ',' or ']'",
    [BR_E_OBJ_SEP] = "unexpected character, expected ',' or '}'",
    [BR_E_TRAILING_COMMA] = "trailing comma is not allowed",
    [BR_E_TRAILING] = "unexpected content after document",
    [BR_E_DEPTH] = "depth limit exceeded",
    [BR_E_CONTROL] = "unexpected control character in string",
    [BR_E_ESCAPE] = "invalid escaped sequence in string",
    [BR_E_ESCAPE_LOW] = "invalid escape in string",
    [BR_E_HIGH_SURROGATE] = "invalid high surrogate in string",
    [BR_E_LOW_SURROGATE] = "invalid low surrogate in string",
    [BR_E_NO_LOW_SURROGATE] = "no low surrogate in string",
    [BR_E_LEADING_ZERO] = "number with leading zero is not allowed",
    [BR_E_DIGIT_SIGN] = "no digit after sign",
    [BR_E_DIGIT_POINT] = "no digit after decimal point",
    [BR_E_DIGIT_EXP] = "no digit after exponent sign",
    [BR_E_INF] = "number is infinity when parsed as double",
};

#define MSG_TYPE "Input must be bytes, bytearray, memoryview, or str"
#define MSG_ZERO "Input is a zero-length, empty document"
#define MSG_BOM "UTF-8 byte order mark (BOM) is not supported"

/* Raise JSONDecodeError(msg, doc, pos). doc == NULL means "". Returns NULL. */
static BR_COLD PyObject *raise_decode(const char *msg, PyObject *doc, Py_ssize_t pos)
{
    PyObject *class = Py_NewRef(BR_PUBLISHED(&br_JSONDecodeError)); /* the call runs Python code */
    PyObject *exc = doc == NULL
        ? PyObject_CallFunction(class, "ssn", msg, "", pos)
        : PyObject_CallFunction(class, "sOn", msg, doc, pos);
    if (exc != NULL) {
        PyErr_SetObject(class, exc);
        Py_DECREF(exc);
    }
    Py_DECREF(class);
    return NULL;
}

/* Turn the pending exception into the __cause__ of a JSONDecodeError. MemoryError and
 * non-Exception errors (KeyboardInterrupt) propagate unchanged. */
static BR_COLD PyObject *raise_decode_from_pending(const char *msg)
{
    if (PyErr_ExceptionMatches(PyExc_MemoryError) || !PyErr_ExceptionMatches(PyExc_Exception)) {
        return NULL;
    }
    PyObject *type, *cause, *tb;
    PyErr_Fetch(&type, &cause, &tb);
    PyErr_NormalizeException(&type, &cause, &tb);
    Py_XDECREF(type);
    Py_XDECREF(tb);
    raise_decode(msg, NULL, 0);
    PyObject *value;
    PyErr_Fetch(&type, &value, &tb);
    PyErr_NormalizeException(&type, &value, &tb);
    if (value != NULL && cause != NULL && PyExceptionInstance_Check(value)) {
        PyException_SetCause(value, cause); /* steals cause */
    }
    else {
        Py_XDECREF(cause);
    }
    PyErr_Restore(type, value, tb);
    return NULL;
}

/* Build the error for a failed parse of buf. src is the input if it was a str. */
static BR_COLD PyObject *raise_parse_error(const uint8_t *buf, size_t len, PyObject *src,
                                           br_err err, size_t pos)
{
    /* Like orjson, invalid UTF-8 anywhere takes precedence over any syntax error. It is what "ignore" leaves out,
     * which works at any time, also while the interpreter ends, and makes no exception that nobody sees. */
    PyObject *doc = src != NULL ? Py_NewRef(src) : PyUnicode_DecodeUTF8((const char *)buf, (Py_ssize_t)len, "ignore");
    Py_ssize_t valid;
    if (doc == NULL || PyUnicode_AsUTF8AndSize(doc, &valid) == NULL) {
        Py_XDECREF(doc);
        return NULL;
    }
    if (valid != (Py_ssize_t)len) {
        Py_DECREF(doc);
        return raise_decode(messages[BR_E_UTF8], NULL, 0);
    }
    const char *msg = messages[err];
    if (len >= 3 && memcmp(buf, "\xef\xbb\xbf", 3) == 0) {
        msg = MSG_BOM;
        pos = 0;
    }
    Py_ssize_t chars = 0; /* position in characters, not bytes */
    for (size_t i = 0; i < pos; i++) {
        chars += (buf[i] & 0xc0) != 0x80;
    }
    raise_decode(msg, doc, chars);
    Py_DECREF(doc);
    return NULL;
}

/* Below this a document cannot hold enough containers for the hand-off to the garbage
 * collector to be worth its constant cost. */
#define GC_MIN_LEN 2048

#ifdef Py_GIL_DISABLED

/* Nobody has to wait with releasing: no Python code runs during a parse, when the end has come there are no other threads,
 * and an import does not use the pool. But an import can switch the fast objects on after they were released. */
void br_loads_enter(void) {}
void br_loads_leave(void)
{
    if (Py_IsFinalizing()) {
        br_loads_release();
    }
}

static int start(void)
{
    if (!Py_IsFinalizing()) {
        br_pool_open();
    }
    return 0;
}

void br_loads_release(void)
{
    br_pool_release();
    br_fastobj_release();
}

void br_loads_forget(void)
{
    br_pool_forget();
    br_fastobj_forget();
}

static PyObject *parse(const uint8_t *buf, size_t len, br_err *err, size_t *pos)
{
    br_state *const state = br_pool_take();
    if (BR_UNLIKELY(state == NULL)) {
        return NULL;
    }
    const int credit = br_shape_enter(&state->shapes);
    PyObject *result = br_parse(state, buf, len, credit, err, pos);
    br_shape_leave(&state->shapes);
    br_pool_give(state);
    return result;
}

#else

/* The only state, see state.h. */
br_cache br_the_cache;
br_ints br_the_ints;
br_shapes br_the_shapes;
br_stacks br_the_stacks;

static int live = 0;    /* between br_loads_init and the end of the interpreter: the state is set up and stays */
static int running = 0; /* parses and imports in progress: before 3.12 one can start a collection and with it another */

static void clear(void)
{
    memset(&br_the_cache, 0, sizeof(br_the_cache));
    memset(&br_the_ints, 0, sizeof(br_the_ints));
    memset(&br_the_shapes, 0, sizeof(br_the_shapes));
    memset(&br_the_stacks, 0, sizeof(br_the_stacks));
}

static int start(void)
{
    /* Whatever is created is released at the end even if this fails, see module.c. */
    if (br_state_init(NULL) < 0) {
        return -1;
    }
    /* An import can still be in progress when the end has come: then every call sets the caches up for itself. */
    live = !Py_IsFinalizing();
    return 0;
}

/* Let go of everything held in static variables and reset them all, or have the last parse or import in progress do it. */
void br_loads_release(void)
{
    live = 0;
    if (running != 0) {
        return;
    }
    br_state_release(NULL);
    clear(); /* nothing above can run code that would see what it has released */
    br_fastobj_release();
}

void br_loads_forget(void)
{
    clear();
    br_fastobj_forget();
    live = 0;
    running = 0; /* one can have been left in the middle, by a thread that CPython has stopped */
}

void br_loads_enter(void)
{
    running++;
}

void br_loads_leave(void)
{
    running--;
    if (BR_UNLIKELY(!live)) {
        br_loads_release();
    }
}

/* A finalizer that runs after the caches were released calls loads(): they are set up for
 * this one document, so that nothing outlives the interpreter. */
static BR_COLD PyObject *parse_late(const uint8_t *buf, size_t len, br_err *err, size_t *pos)
{
    return br_state_init(NULL) < 0 ? NULL : br_parse(NULL, buf, len, -1, err, pos);
}

static PyObject *parse(const uint8_t *buf, size_t len, br_err *err, size_t *pos)
{
    PyObject *result;
    br_loads_enter();
    if (BR_LIKELY(live)) {
        const int gc = br_fast_gc && len >= GC_MIN_LEN;
        const int credit = br_shape_enter(&br_the_shapes);
        if (gc) {
            br_gc_begin();
        }
        result = br_parse(NULL, buf, len, credit, err, pos);
        if (gc) {
            br_gc_end(result != NULL);
        }
        br_shape_leave(&br_the_shapes);
    }
    else {
        result = parse_late(buf, len, err, pos);
    }
    br_loads_leave();
    return result;
}

#endif

/* A str while the interpreter ends: without an exception of CPython for a lone surrogate. */
static BR_COLD PyObject *loads_late(PyObject *str)
{
    PyObject *bytes = PyUnicode_AsEncodedString(str, "utf-8", "surrogatepass");
    if (bytes == NULL) {
        return NULL;
    }
    PyObject *result = br_loads(NULL, bytes); /* in which a surrogate is an error */
    Py_DECREF(bytes);
    return result;
}

#ifdef BRACED_SANITIZE_THREADS
void AnnotateIgnoreReadsBegin(const char *file, int line); /* of ThreadSanitizer's runtime */
void AnnotateIgnoreReadsEnd(const char *file, int line);
#endif

/* Copy memory that has no lock: other threads may write to it meanwhile. ThreadSanitizer is told to leave
 * out these reads, and no others. */
BR_INLINE void copy_unlocked(uint8_t *out, const void *memory, size_t len)
{
#ifdef BRACED_SANITIZE_THREADS
    AnnotateIgnoreReadsBegin(__FILE__, __LINE__);
#endif
    memcpy(out, memory, len);
#ifdef BRACED_SANITIZE_THREADS
    AnnotateIgnoreReadsEnd(__FILE__, __LINE__);
#endif
}

/* The caller has a reference to obj, see br_loads. */
BR_INLINE PyObject *loads(PyObject *obj)
{
    const uint8_t *buf;
    Py_ssize_t len;
    PyObject *src = NULL;
    Py_buffer view;
    uint8_t *snapshot = NULL;

    if (PyBytes_CheckExact(obj)) {
        buf = (const uint8_t *)PyBytes_AS_STRING(obj);
        len = PyBytes_GET_SIZE(obj);
    }
    else if (PyUnicode_CheckExact(obj)) {
        if (!PyUnicode_IS_COMPACT_ASCII(obj) && BR_UNLIKELY(Py_IsFinalizing())) {
            return loads_late(obj);
        }
        buf = (const uint8_t *)PyUnicode_AsUTF8AndSize(obj, &len);
        if (buf == NULL) {
            if (PyErr_ExceptionMatches(PyExc_UnicodeEncodeError)) {
                PyErr_Clear();
                return raise_decode(messages[BR_E_UTF8], NULL, 0);
            }
            return NULL;
        }
        src = obj;
    }
    else if (!PyUnicode_Check(obj) && PyObject_CheckBuffer(obj)) {
        /* The export pins the memory: a released memoryview fails here, and a bytearray
         * cannot be resized until the release below. Its contents can still change under
         * us without the GIL (socket.recv_into in another thread, a shared mmap), so
         * parse a private copy: the decoder may then rely on bytes staying the same
         * between the scan that sizes a str and the pass that fills it.
         *
         * Without the GIL the contents can change while they are copied. A bytearray has a lock
         * for that. Other objects have none, and a copy of one is a mixture then; what follows
         * works with any bytes. */
        if (PyObject_GetBuffer(obj, &view, PyBUF_SIMPLE) < 0) {
            return raise_decode_from_pending(MSG_TYPE);
        }
        len = view.len;
        snapshot = PyMem_Malloc(len > 0 ? (size_t)len : 1);
        if (snapshot == NULL) {
            PyBuffer_Release(&view);
            return PyErr_NoMemory();
        }
        if (len > 0) {
#ifdef Py_GIL_DISABLED
            if (PyByteArray_Check(obj)) {
                BR_BEGIN_SECTION(obj);
                memcpy(snapshot, view.buf, (size_t)len);
                BR_END_SECTION();
            }
            else
#endif
            copy_unlocked(snapshot, view.buf, (size_t)len);
        }
        buf = snapshot;
    }
    else {
        return raise_decode(MSG_TYPE, NULL, 0);
    }

    br_err err = BR_E_NONE;
    size_t pos = 0;
    PyObject *result = NULL;
    if (BR_LIKELY(len > 0)) {
        result = parse(buf, (size_t)len, &err, &pos);
    }
    if (BR_UNLIKELY(result == NULL)) {
        if (len == 0) {
            raise_decode(MSG_ZERO, NULL, 0);
        }
        else if (err != BR_E_NONE) {
            raise_parse_error(buf, (size_t)len, src, err, pos);
        }
    }
    if (snapshot != NULL) {
        PyMem_Free(snapshot);
        PyBuffer_Release(&view);
    }
    return result;
}

PyObject *br_loads(PyObject *module, PyObject *obj)
{
    /* The reference of the caller is not enough. It can be a borrowed one, and Python code can drop
     * the last other one during the call: `__buffer__`, since 3.12, or before 3.12 what a collection calls, which the
     * parse can start. */
    Py_INCREF(obj);
    PyObject *result = loads(obj);
    Py_DECREF(obj);
    return result;
}

int br_loads_init(PyObject *module)
{
    if (start() < 0) {
        return -1;
    }
    /* Which parts of fastobj.h are active, and why the others are not. */
    PyObject *on = NULL, *off = NULL;
    int r = br_fastobj_init(&on, &off);
    if (r == 0) {
        r = PyModule_AddObjectRef(module, "fast_objects", on);
    }
    if (r == 0) {
        r = PyModule_AddObjectRef(module, "fast_objects_off", off);
    }
    if (r == 0) {
        r = PyModule_AddIntConstant(module, "built_with", PY_VERSION_HEX);
    }
    if (r == 0) {
        const int tested = br_built_with_tested_release();
        r = PyModule_AddObjectRef(module, "built_with_tested_release", tested < 0 ? Py_None : tested ? Py_True : Py_False);
    }
    if (r == 0) {
        r = PyModule_AddObjectRef(module, "layouts_allowed", br_layouts_allowed() ? Py_True : Py_False);
    }
    Py_XDECREF(on);
    Py_XDECREF(off);
    return r;
}
