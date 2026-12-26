/* One value stack is kept for the next call. Otherwise each call with a long list gets its stack
 * from the system and gives it back, and pays for a page fault every 4 KiB; on Windows that can
 * take as long as the parsing.
 *
 * The parser calls these functions like the ones of CPython, and they must not become a part of it.
 * Code that does more there, even where it hardly ever runs, makes other instructions of the whole
 * parser: some documents took 7 % longer on Windows with a Cobalt 200. */
#include "stack.h"

/* What the parser keeps for the next document is changed with the GIL held, by one call at a time. */
#ifdef Py_GIL_DISABLED
#error "builds without the GIL are not supported"
#endif

#define SPARE_MAX ((size_t)1 << 20)

/* A call that runs inside another one, from a finalizer, finds no spare block and allocates its own. The size
 * of the outer one's block is then forgotten, so that one is neither kept nor known to be large enough. */
__attribute__((noinline)) void *br_stack_realloc(br_stacks *stacks, void *at, size_t size)
{
    void *new;
    if (at == NULL) {
        if (stacks->spare.at != NULL && stacks->spare.size >= size) {
            stacks->latest = stacks->spare;
            stacks->spare = (br_block){NULL, 0};
            return stacks->latest.at;
        }
    }
    else if (at == stacks->latest.at && stacks->latest.size >= size) {
        return at; /* it was a spare one, which can be larger than it had to be */
    }
    new = PyMem_Realloc(at, size);
    if (new != NULL) {
        stacks->latest = (br_block){new, size};
    }
    return new;
}

/* Keeps the larger one of this block and the spare one. */
__attribute__((noinline)) void br_stack_free(br_stacks *stacks, void *at)
{
    if (at != NULL && at == stacks->latest.at) {
        if (stacks->latest.size <= SPARE_MAX && stacks->latest.size > stacks->spare.size) {
            at = stacks->spare.at;
            stacks->spare = stacks->latest;
        }
        stacks->latest = (br_block){NULL, 0}; /* the address can come back with another size */
    }
    PyMem_Free(at);
}

void br_stack_release(br_stacks *stacks)
{
    PyMem_Free(stacks->spare.at);
}

#ifdef _WIN32
__attribute__((used)) void *(*br_stack_realloc_at)(br_stacks *stacks, void *block, size_t size) = br_stack_realloc;
__attribute__((used)) void (*br_stack_free_at)(br_stacks *stacks, void *block) = br_stack_free;
#endif
