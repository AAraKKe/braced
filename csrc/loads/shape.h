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
#define BR_SHAPE_TABLE 4096 /* power of two, at least twice BR_SHAPE_NODES */
typedef struct {
    uint64_t earned;     /* points since the trie was last emptied */
    uint32_t used;       /* nodes in use besides the root */
    int parsing;         /* parses in progress (a finalizer can start another) */
    uint32_t pause_left; /* parses to go without shapes */
    uint32_t last_pause; /* how long the last pause was at its start; 0 = none, or the trie has earned enough since */
    BR_LINE_ALIGNED br_shape nodes[BR_SHAPE_NODES]; /* [0] is the root */
    BR_LINE_ALIGNED uint16_t table[BR_SHAPE_TABLE]; /* (parent, key) -> node index, 0 = empty; linear probing */
} br_shapes;

BR_INLINE br_shape *br_shape_root(br_shapes *t) { return &t->nodes[0]; }

/* Bracket a parse. br_shape_enter returns the points the document starts with, negative if
 * it must not use shapes. */
int br_shape_enter(br_shapes *t);
void br_shape_leave(br_shapes *t);
void br_shape_release(br_shapes *t); /* leaves pointers to what it has released, see state.h */
BR_INLINE void br_shape_earn(br_shapes *t, uint32_t points) { t->earned += points; }

/* The node after nd for key k, created if necessary. src is the cache entry of k, or some
 * other entry if k was not cacheable. NULL: the object has to leave shape mode. Adjusts
 * *credit. seed is the one of the cache. */
br_shape *br_shape_step(br_shapes *t, uint64_t seed, br_shape *nd, PyObject *k, const br_key_entry *src, int *credit);

/* Fill the empty dict d with the keys of nd and the values v[0..nd->depth) item by item, and
 * make a template the second time. Takes over the references on success (0); on failure returns -1. */
int br_shape_fill_slow(PyObject *d, br_shape *nd, PyObject *const *v);
#else
typedef struct { char unused; } br_shapes;
BR_INLINE br_shape *br_shape_root(br_shapes *t) { return NULL; }
BR_INLINE void br_shape_earn(br_shapes *t, uint32_t points) {}
BR_INLINE int br_shape_enter(br_shapes *t) { return -1; }
BR_INLINE void br_shape_leave(br_shapes *t) {}
BR_INLINE void br_shape_release(br_shapes *t) {}
BR_INLINE br_shape *br_shape_step(br_shapes *t, uint64_t seed, br_shape *nd, PyObject *k, const br_key_entry *src, int *credit)
{
    return NULL;
}
BR_INLINE int br_shape_fill_slow(PyObject *d, br_shape *nd, PyObject *const *v) { return -1; }
#endif

#endif
