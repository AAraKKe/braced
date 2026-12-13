/* braced output writer kernel: buffer ownership and growth. See writer.h. */
#include "writer.h"

#define BR_FIRST_HEAP 16384
#define BR_SECOND_HEAP 131072
#define BR_THIRD_HEAP 1048576
/* PyBytes_FromStringAndSize() adds its header; stay clear of its overflow check. */
#define BR_MAX_CAP ((size_t)PY_SSIZE_T_MAX - 4096)

static void set_region(br_writer *w, uint8_t *base, size_t cap, uint8_t *p)
{
    w->base = base;
    w->end = base + cap;
#if defined(BRACED_SANITIZE)
    w->lim = p;
    ASAN_POISON_MEMORY_REGION(p, (size_t)(w->end - p));
#else
    (void)p;
#endif
}

static void disarm(br_writer *w)
{
    ASAN_UNPOISON_MEMORY_REGION(w->base, (size_t)(w->end - w->base));
}

uint8_t *br_writer_init(br_writer *w)
{
    w->heap = NULL;
    set_region(w, w->inline_buf, BR_INLINE_BUF, w->inline_buf);
    return w->inline_buf;
}

BR_COLD uint8_t *br_writer_grow(br_writer *w, uint8_t *p, size_t n)
{
    size_t used = (size_t)(p - w->base);
    size_t cap = (size_t)(w->end - w->base);
    size_t need, want;
    if (__builtin_add_overflow(used, n, &need) || need > BR_MAX_CAP) {
        PyErr_NoMemory();
        return NULL;
    }
    want = cap < BR_MAX_CAP / 2 ? cap * 2 : BR_MAX_CAP;
    /* inline -> 16 KiB -> 128 KiB -> 1 MiB -> doubling. Copies dominate large string documents;
     * finish() gives the excess back. */
    size_t min = w->heap == NULL         ? BR_FIRST_HEAP
                 : cap < BR_SECOND_HEAP ? BR_SECOND_HEAP
                                        : BR_THIRD_HEAP;
    if (want < min) {
        want = min;
    }
    if (want < need) {
        want = need;
    }

    disarm(w);
    if (w->heap == NULL) {
        PyObject *b = PyBytes_FromStringAndSize(NULL, (Py_ssize_t)want);
        if (b == NULL) {
            return NULL; /* still on the inline buffer; abort() is safe */
        }
        memcpy(PyBytes_AS_STRING(b), w->base, used);
        w->heap = b;
    } else if (_PyBytes_Resize(&w->heap, (Py_ssize_t)want) < 0) {
        /* heap is NULL now and the old object is gone; fall back to a valid empty region */
        set_region(w, w->inline_buf, BR_INLINE_BUF, w->inline_buf);
        return NULL;
    }
    uint8_t *base = (uint8_t *)PyBytes_AS_STRING(w->heap);
    set_region(w, base, want, base + used);
    return base + used;
}

PyObject *br_writer_finish(br_writer *w, uint8_t *p)
{
    Py_ssize_t used = p - w->base;
    BR_COMMIT(w, p);
    disarm(w);
    if (w->heap == NULL) {
        return PyBytes_FromStringAndSize((const char *)w->base, used);
    }
    PyObject *b = w->heap;
    w->heap = NULL;
    /* Shrinks the allocation and writes the trailing NUL; on failure sets b to NULL. */
    (void)_PyBytes_Resize(&b, used);
    return b;
}

void br_writer_abort(br_writer *w)
{
    disarm(w);
    Py_CLEAR(w->heap);
}
