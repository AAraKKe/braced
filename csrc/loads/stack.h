/* Memory for the value stack of the parser, of which one block is kept for the next call. */
#ifndef BR_STACK_H
#define BR_STACK_H

#include "braced.h"

/* Like PyMem_Realloc and PyMem_Free, with the GIL held. A block from here goes back here. */
void *br_stack_realloc(void *block, size_t size);
void br_stack_free(void *block);

/* How the parser calls them: with the same instructions as CPython's, which on Windows is through a
 * pointer. The linker must not see where it leads, or it puts the functions into the parser. That is why
 * the pointers are not const and have the attribute `used`: something unknown may change them. */
#ifdef _WIN32
extern void *(*br_stack_realloc_at)(void *block, size_t size);
extern void (*br_stack_free_at)(void *block);
#define BR_STACK_REALLOC br_stack_realloc_at
#define BR_STACK_FREE br_stack_free_at
#else
#define BR_STACK_REALLOC br_stack_realloc
#define BR_STACK_FREE br_stack_free
#endif

/* Frees the block that is kept. */
void br_stack_release(void);
void br_stack_forget(void); /* the same after the end of the interpreter */

#endif
