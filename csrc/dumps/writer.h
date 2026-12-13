/* braced output writer kernel.
 *
 * The output position `p` is passed and returned by value so the compiler can keep it in a
 * register; everything else lives in br_writer.
 *
 * Invariants:
 *   I1  base <= p <= end at every token boundary.
 *   I2  bytes are written only into [p, p+n) after BR_RESERVE(w, p, n) succeeded, where n is
 *       the worst case of the token about to be written, including any SIMD slack.
 *   I3  the position handed to BR_COMMIT is inside that reservation.
 *   I4  a reservation covers one token: the structural byte in front of a value plus the value
 *       itself (or one bounded chunk of a long string). It is never carried across a call that
 *       can reserve, and never computed from a number of siblings.
 *   I5  growth failure or size overflow raises MemoryError and yields NULL; nothing is written
 *       afterwards.
 *
 * Sanitizer builds keep every byte from the current reservation's end to `end` poisoned, and
 * BR_COMMIT ends the reservation: a write past a token's own worst case, or without reserving at
 * all, faults even though it is inside the buffer. */
#ifndef BR_WRITER_H
#define BR_WRITER_H

#include "braced.h"
#include <string.h>

#if defined(BRACED_SANITIZE)
#include <sanitizer/asan_interface.h>
#include <stdio.h>
#include <stdlib.h>
#else
#define ASAN_POISON_MEMORY_REGION(a, n) ((void)0)
#define ASAN_UNPOISON_MEMORY_REGION(a, n) ((void)0)
#endif

#define BR_INLINE static inline __attribute__((always_inline))
#define BR_COLD __attribute__((cold, noinline))
#define BR_NOINLINE __attribute__((noinline))

#define BR_INLINE_BUF 3584 /* keeps the frame of br_dumps() under one 4 KiB stack probe */

typedef struct {
    uint8_t *end;   /* one past the last usable byte */
    uint8_t *base;
    PyObject *heap; /* bytes object owning [base, end), or NULL while inline_buf is in use */
#if defined(BRACED_SANITIZE)
    uint8_t *lim;   /* end of the open reservation, or the position if none; [lim, end) is poisoned */
#endif
    uint8_t inline_buf[BR_INLINE_BUF];
} br_writer;

/* All return/accept the output position; see writer.c. */
uint8_t *br_writer_init(br_writer *w);
uint8_t *br_writer_grow(br_writer *w, uint8_t *p, size_t n);
PyObject *br_writer_finish(br_writer *w, uint8_t *p); /* releases the writer */
void br_writer_abort(br_writer *w);

#if defined(BRACED_SANITIZE)
BR_INLINE void br_writer_arm(br_writer *w, uint8_t *p, size_t n)
{
    if (p != w->lim) {
        fprintf(stderr, "braced: ERROR: reservation without commit of the previous token\n");
        abort();
    }
    w->lim = p + n;
    ASAN_UNPOISON_MEMORY_REGION(p, n);
}
BR_INLINE void br_writer_commit(br_writer *w, uint8_t *p)
{
    if (p < w->base || p > w->lim) {
        fprintf(stderr, "braced: ERROR: commit outside the reservation\n");
        abort();
    }
    ASAN_POISON_MEMORY_REGION(p, (size_t)(w->lim - p));
    w->lim = p;
}
#define BR_ARM(w, p, n) br_writer_arm((w), (p), (n))
#define BR_COMMIT(w, p) br_writer_commit((w), (p))
#else
#define BR_ARM(w, p, n) ((void)0)
#define BR_COMMIT(w, p) ((void)0)
#endif

/* Make [p, p+n) writable, growing if needed. Returns NULL from the enclosing function (with
 * MemoryError set) on failure. `p` must be an lvalue; growth moves the buffer. */
#define BR_RESERVE(w, p, n)                                        \
    do {                                                           \
        size_t br_need_ = (n);                                     \
        if (BR_UNLIKELY((size_t)((w)->end - (p)) < br_need_)) {    \
            (p) = br_writer_grow((w), (p), br_need_);              \
            if ((p) == NULL) {                                     \
                return NULL;                                       \
            }                                                      \
        }                                                          \
        BR_ARM((w), (p), br_need_);                                \
    } while (0)

/* Structural byte in front of a value; 0 means "none" (root value). Writes 1 byte always. */
BR_INLINE uint8_t *br_put_prefix(uint8_t *p, uint8_t pre)
{
    *p = pre;
    return p + (pre != 0);
}

#endif
