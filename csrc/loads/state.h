/* braced loads: everything that one document leaves behind for the next.
 *
 * It has four parts, and each belongs to the header that declares it. One parse uses them at a time, except that before
 * CPython 3.12 a finalizer can start another one in the middle, see parser.c. All bytes zero is the state in which nothing
 * is held: with the GIL the parts are static variables, and with other values their 450 KB would be in the file of the
 * module. br_state_init has to follow before a parse.
 *
 * Without the GIL there are several states: a br_state is a struct with the four parts, from pool.c. With the GIL there is
 * one, in loads.c, and its parts are variables of their own. Their addresses are constants then, which take no registers;
 * br_parse has none left. In one struct, documents with many objects took up to 1 % longer on a Neoverse-N2 with GCC 14.
 * BR_PART finds a part in both cases. A function that needs one gets it as an argument: read from br_ctx it would be a
 * value in memory.
 *
 * Not in here is what belongs to the process and not to a document: the switches of the fast objects and the hand-off to
 * the garbage collector (fastobj.c), and whether the module is in use (loads.c). A new static variable that a parse writes
 * to belongs in here.
 *
 * The arrays of entries are aligned to a cache line (BR_LINE_ALIGNED). A static variable is, but malloc, calloc and
 * PyMem_Malloc promise 16 bytes at most: whoever allocates a br_state has to ask for BR_STATE_ALIGN, or the compiler may
 * use instructions that need it. */
#ifndef BRACED_STATE_H
#define BRACED_STATE_H

#include "cache.h"
#include "number.h"
#include "shape.h"
#include "stack.h"

#ifdef Py_GIL_DISABLED
typedef struct {
    br_cache cache;
    br_ints ints;
    br_shapes shapes;
    br_stacks stacks;
} br_state;
#define BR_PART(state, part) (&(state)->part)
#define BR_STATE_ALIGN 64
_Static_assert(_Alignof(br_state) == BR_STATE_ALIGN, "the alignment of br_state");
#else
typedef struct br_state br_state; /* nobody has one: pointers to it are NULL */
extern br_cache br_the_cache;
extern br_ints br_the_ints;
extern br_shapes br_the_shapes;
extern br_stacks br_the_stacks;
#define BR_PART(state, part) (&br_the_##part)
#endif

/* 0, or -1 with an exception set. What there is then has to be released, too. */
static inline int br_state_init(br_state *state)
{
    return br_ints_init(BR_PART(state, ints)) < 0 || br_cache_init(BR_PART(state, cache)) < 0 ? -1 : 0;
}

/* Lets go of everything that it holds, and leaves the pointers. None of this runs Python code. */
static inline void br_state_release(br_state *state)
{
    br_stack_release(BR_PART(state, stacks));
    br_shape_release(BR_PART(state, shapes));
    br_cache_release(BR_PART(state, cache));
    br_ints_release(BR_PART(state, ints));
}

#endif
