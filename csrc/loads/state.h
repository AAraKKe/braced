/* braced loads: everything that one document leaves behind for the next.
 *
 * It is one struct, which the parser gets as an argument, and each part belongs to the header that declares it.
 * One parse uses it at a time, except that before CPython 3.12 a finalizer can start another one in the middle,
 * see parser.c. With the GIL there is one, in loads.c; without it there are several, in pool.c. All bytes zero is the
 * state in which nothing is held: with the GIL the struct is a static variable, and with other values its 450 KB would be
 * in the file of the module. br_state_init has to follow before a parse.
 *
 * Not in here is what belongs to the process and not to a document: the switches of the fast objects and the hand-off to
 * the garbage collector (fastobj.c), and whether the module is in use (loads.c). A new static variable that a parse writes
 * to belongs in here.
 *
 * It is aligned to a cache line (BR_LINE_ALIGNED). A static variable is, but malloc, calloc and PyMem_Malloc promise 16 bytes
 * at most: whoever allocates one has to ask for BR_STATE_ALIGN, or the compiler may use instructions that need it. */
#ifndef BRACED_STATE_H
#define BRACED_STATE_H

#include "cache.h"
#include "number.h"
#include "shape.h"
#include "stack.h"

typedef struct br_state {
    br_stacks stacks;
    br_ints ints;
    br_cache cache;
    br_shapes shapes;
} br_state;

#define BR_STATE_ALIGN 64
_Static_assert(_Alignof(br_state) == BR_STATE_ALIGN, "the alignment of br_state");

/* 0, or -1 with an exception set. What there is then has to be released, too. */
static inline int br_state_init(br_state *state)
{
    return br_ints_init(&state->ints) < 0 || br_cache_init(&state->cache) < 0 ? -1 : 0;
}

/* Lets go of everything that it holds, and leaves the pointers. None of this runs Python code. */
static inline void br_state_release(br_state *state)
{
    br_stack_release(&state->stacks);
    br_shape_release(&state->shapes);
    br_cache_release(&state->cache);
    br_ints_release(&state->ints);
}

#endif
