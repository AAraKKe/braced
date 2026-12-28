/* Memory for the value stack of the parser, of which one block is kept for the next call. */
#ifndef BR_STACK_H
#define BR_STACK_H

#include "braced.h"

typedef struct {
    void *at; /* or NULL */
    size_t size;
} br_block;

typedef struct {
    br_block spare;  /* in use by nobody */
    br_block latest; /* in use: the one that br_stack_realloc returned last */
} br_stacks;

/* Like PyMem_Realloc and PyMem_Free. A block from here goes back here, with the same br_stacks. */
void *br_stack_realloc(br_stacks *stacks, void *block, size_t size);
void br_stack_free(br_stacks *stacks, void *block);

/* How the parser calls them: with the same instructions as CPython's, which on Windows is through a
 * pointer. The linker must not see where it leads, or it puts the functions into the parser. That is why
 * the pointers are not const and have the attribute `used`: something unknown may change them. */
#ifdef _WIN32
extern void *(*br_stack_realloc_at)(br_stacks *stacks, void *block, size_t size);
extern void (*br_stack_free_at)(br_stacks *stacks, void *block);
#define BR_STACK_REALLOC br_stack_realloc_at
#define BR_STACK_FREE br_stack_free_at
#else
#define BR_STACK_REALLOC br_stack_realloc
#define BR_STACK_FREE br_stack_free
#endif

/* Frees the block that is kept, and leaves the pointer to it, see state.h. */
void br_stack_release(br_stacks *stacks);

#endif
