/* braced loads: object shapes.
 *
 * A shape is a sequence of keys. Shapes form a trie: a node stands for the keys on the way
 * from the root to it, and the parser moves down one node per key while it reads an object.
 * While it does, it keeps no keys at all, only values: the node knows the keys. The node
 * reached at the closing brace holds a template from which the dict is built in one step.
 *
 * Every step is predicted: the key that followed last time is compared, byte by byte and
 * with its closing quote, against the input. A node owns its str and its own copy of the key
 * bytes, so nothing that happens to the key cache can change what a node stands for, and no
 * hash is involved in deciding what a key is.
 *
 * An object leaves shape mode, and is built from key/value pairs as usual, when it has more
 * than BR_TMPL_MAX keys, a repeated key, a key that cannot be cached (escapes, more than
 * BR_KEY_MAX bytes), or when the trie is full.
 *
 * Bounds: BR_SHAPE_NODES nodes (160 KiB), each with at most one str of at most BR_KEY_MAX
 * bytes of UTF-8 and at most one template of at most 1.6 KiB, which makes less than 2 MiB
 * in the worst case. A full trie is emptied before the next parse, never during one. */
#ifndef BRACED_SHAPE_H
#define BRACED_SHAPE_H

#include "cache.h"
#include "fastobj.h"

#ifndef BR_SHAPE_NODES
#define BR_SHAPE_NODES 1024 /* test builds use fewer, to empty the trie all the time */
#endif

typedef struct br_shape {
    br_key_entry e;          /* the last key: bytes and owned str */
    struct br_shape *next;   /* the node after the key that followed last time */
    struct br_shape *sub;    /* the node of the first key of the last object in this value */
    struct br_shape *parent;
    uint32_t depth;          /* number of keys; 0 = root */
    uint32_t seen;           /* an object has ended here */
    br_template tmpl;
} br_shape;

/* Shapes have to earn their keep in every document: a dict built from a template earns one
 * point per key, a wrong prediction costs 2 and a new node 4 more. A document that is out
 * of points uses no shapes for its remaining objects. */
#define BR_SHAPE_CREDIT 1024
#define BR_SHAPE_MISS 2
#define BR_SHAPE_NODE 4

/* The same across documents: a trie that has filled up without earning what its nodes cost
 * holds shapes that do not come back in time. Shapes are then not used for the next 64
 * parses, for twice as many if it happens again, and so on up to this many. */
#ifndef BR_SHAPE_MAX_PAUSE
#define BR_SHAPE_MAX_PAUSE 8192
#endif

#if BR_FAST_DICT
extern br_shape br_shapes[BR_SHAPE_NODES]; /* [0] is the root */
#define BR_SHAPE_ROOT (&br_shapes[0])

/* Bracket a parse. br_shape_enter returns the points the document starts with, negative if
 * it must not use shapes. */
int br_shape_enter(void);
void br_shape_leave(void);
void br_shape_release(void); /* back to the initial state */
void br_shape_forget(void);  /* the same after the end of the interpreter */
extern uint64_t br_shape_earned; /* since the trie was last emptied */
BR_INLINE void br_shape_earn(uint32_t points) { br_shape_earned += points; }

/* The node after nd for key k, created if necessary. src is the cache entry of k, or some
 * other entry if k was not cacheable. NULL: the object has to leave shape mode. Adjusts
 * *credit. */
br_shape *br_shape_step(br_shape *nd, PyObject *k, const br_key_entry *src, int *credit);

/* Fill the empty dict d with the keys of nd and the values v[0..nd->depth) item by item, and
 * make a template the second time. Contract of br_dict_fill. */
int br_shape_fill_slow(PyObject *d, br_shape *nd, PyObject *const *v);
#else
#define BR_SHAPE_ROOT ((br_shape *)NULL)
BR_INLINE void br_shape_earn(uint32_t points) {}
BR_INLINE int br_shape_enter(void) { return -1; }
BR_INLINE void br_shape_leave(void) {}
BR_INLINE void br_shape_release(void) {}
BR_INLINE void br_shape_forget(void) {}
BR_INLINE br_shape *br_shape_step(br_shape *nd, PyObject *k, const br_key_entry *src, int *credit)
{
    return NULL;
}
BR_INLINE int br_shape_fill_slow(PyObject *d, br_shape *nd, PyObject *const *v) { return -1; }
#endif

#endif
