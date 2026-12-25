/* One value stack is kept for the next call. Otherwise each call with a long list gets its stack
 * from the system and gives it back, and pays for a page fault every 4 KiB; on Windows that can
 * take as long as the parsing.
 *
 * The parser calls these functions like the ones of CPython, and they must not become a part of it.
 * Code that does more there, even where it hardly ever runs, makes other instructions of the whole
 * parser: some documents took 7 % longer on Windows with a Cobalt 200. */
#include "stack.h"

/* Both blocks below are changed with the GIL held, by one call at a time. */
#ifdef Py_GIL_DISABLED
#error "builds without the GIL are not supported"
#endif

#define SPARE_MAX ((size_t)1 << 20)

typedef struct {
    void *at; /* or NULL */
    size_t size;
} block;

static block spare;  /* in use by nobody */
static block latest; /* in use: the one that br_stack_realloc returned last */

/* A call that runs inside another one, from a finalizer, finds no spare block and allocates its own. The size
 * of the outer one's block is then forgotten, so that one is neither kept nor known to be large enough. */
__attribute__((noinline)) void *br_stack_realloc(void *at, size_t size)
{
    void *new;
    if (at == NULL) {
        if (spare.at != NULL && spare.size >= size) {
            latest = spare;
            spare = (block){NULL, 0};
            return latest.at;
        }
    }
    else if (at == latest.at && latest.size >= size) {
        return at; /* it was a spare one, which can be larger than it had to be */
    }
    new = PyMem_Realloc(at, size);
    if (new != NULL) {
        latest = (block){new, size};
    }
    return new;
}

/* Keeps the larger one of this block and the spare one. */
__attribute__((noinline)) void br_stack_free(void *at)
{
    if (at != NULL && at == latest.at) {
        if (latest.size <= SPARE_MAX && latest.size > spare.size) {
            at = spare.at;
            spare = latest;
        }
        latest = (block){NULL, 0}; /* the address can come back with another size */
    }
    PyMem_Free(at);
}

void br_stack_forget(void)
{
    spare = latest = (block){NULL, 0};
}

void br_stack_release(void)
{
    PyMem_Free(spare.at);
    br_stack_forget();
}

#ifdef _WIN32
__attribute__((used)) void *(*br_stack_realloc_at)(void *block, size_t size) = br_stack_realloc;
__attribute__((used)) void (*br_stack_free_at)(void *block) = br_stack_free;
#endif
