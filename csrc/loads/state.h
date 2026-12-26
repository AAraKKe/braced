/* braced loads: everything that one document leaves behind for the next.
 *
 * It is one struct, which the parser gets as an argument, and each part belongs to the header that declares it.
 * One parse uses it at a time, except that before CPython 3.12 a finalizer can start another one in the middle,
 * see parser.c. All bytes zero is the state in which nothing is held: the struct is a static variable, and with other
 * values its 450 KB would be in the file of the module. br_cache_init and br_ints_init have to follow before a parse.
 *
 * Not in here is what belongs to the process and not to a document: the switches of the fast objects and the hand-off to
 * the garbage collector (fastobj.c), and whether the module is in use (loads.c). A new static variable that a parse writes
 * to belongs in here. */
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

#endif
