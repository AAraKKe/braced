/* Memory for the value stack of the parser, of which one block is kept for the next call. */
#ifndef BR_STACK_H
#define BR_STACK_H

#include "braced.h"

/* Like PyMem_Realloc and PyMem_Free, with the GIL held. A block from here goes back here. */
void *br_stack_realloc(void *block, size_t size);
void br_stack_free(void *block);

/* How the parser calls them: like CPython's, which on Windows is through a pointer. It is volatile
 * because the linker would otherwise see where it leads, and put the functions into the parser. */
#ifdef _WIN32
extern void *(*const volatile br_stack_realloc_at)(void *block, size_t size);
extern void (*const volatile br_stack_free_at)(void *block);
#define BR_STACK_REALLOC br_stack_realloc_at
#define BR_STACK_FREE br_stack_free_at
#else
#define BR_STACK_REALLOC br_stack_realloc
#define BR_STACK_FREE br_stack_free
#endif

/* Frees the block that is kept. */
void br_stack_release(void);

#endif
