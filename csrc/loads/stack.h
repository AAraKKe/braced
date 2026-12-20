/* Memory for the value stack of the parser, of which one block is kept for the next call. */
#ifndef BR_STACK_H
#define BR_STACK_H

#include "braced.h"

/* Like PyMem_Realloc and PyMem_Free, with the GIL held. A block from here goes back here. */
void *br_stack_realloc(void *block, size_t size);
void br_stack_free(void *block);

/* Frees the block that is kept. */
void br_stack_release(void);

#endif
