/* braced loads without the GIL: every parse has a br_state of its own while it runs.
 *
 * Between two parses a state waits in one of a fixed number of slots. To take one is to exchange the pointer in the slot
 * with NULL, so two threads cannot have the same. There is no lock: nobody waits, and a child that a process forks while
 * another thread parses can parse, too. It only never sees that thread's state again.
 *
 * A thread looks first where it has put its last one, because the objects in there are its own: CPython counts
 * references to them without atomic operations. But it takes any other before it makes a new one. So there are never more
 * states than parses have run at the same time, and no more than BR_POOL_SLOTS wait. How much one can hold is in shape.h,
 * cache.h, number.h and stack.c: up to 4 MiB if documents are made for it, and well below 1 MiB otherwise. Fewer slots would
 * make programs with more threads than that build and drop the caches in every call. */
#ifndef BRACED_POOL_H
#define BRACED_POOL_H

#include "state.h"

#ifdef Py_GIL_DISABLED

#ifndef BR_POOL_SLOTS
#define BR_POOL_SLOTS 64 /* a power of two */
#endif

/* A state that nobody else uses, or NULL with MemoryError set. */
br_state *br_pool_take(void);
/* Puts it back. Without a free slot, and before br_pool_open or after br_pool_release, it is freed with all it holds. */
void br_pool_give(br_state *state);

/* From now on states are kept. */
void br_pool_open(void);
/* The interpreter is ending: free the states that wait, and keep no others. No other thread can run then. */
void br_pool_release(void);
/* The interpreter is gone: forget the states that are still there, without looking at what they refer to. */
void br_pool_forget(void);

#endif
#endif
