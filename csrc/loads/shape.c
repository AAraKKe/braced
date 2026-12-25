/* braced loads: object shapes (see shape.h). */
#include "shape.h"

#if BR_FAST_DICT

#define TABLE_SIZE 4096 /* power of two, at least twice BR_SHAPE_NODES */
_Static_assert(BR_SHAPE_NODES >= 2 && BR_SHAPE_NODES <= TABLE_SIZE / 2, "shape table too small");

br_shape br_shapes[BR_SHAPE_NODES];
static uint32_t used = 1;           /* nodes in use, including the root */
static uint16_t table[TABLE_SIZE];  /* (parent, key) -> node index, 0 = empty; linear probing */
static int parsing = 0;             /* parses in progress (a finalizer can start another) */
static uint32_t pause_left = 0;     /* parses to go without shapes */
static uint32_t pause_next = 64;
uint64_t br_shape_earned = 0;

static void empty_trie(void)
{
    const uint32_t n = used;
    /* Releasing a str or a template runs no code that could come back here. */
    for (uint32_t i = 1; i < n; i++) {
        br_template_clear(&br_shapes[i].tmpl);
        Py_XDECREF(br_shapes[i].e.key);
    }
    memset(br_shapes, 0, n * sizeof(br_shapes[0]));
    memset(table, 0, sizeof(table));
    used = 1;
    if (br_shape_earned >= (uint64_t)n * (BR_SHAPE_MISS + BR_SHAPE_NODE)) {
        pause_next = 64;
    }
    else {
        pause_left = pause_next < BR_SHAPE_MAX_PAUSE ? pause_next : BR_SHAPE_MAX_PAUSE;
        pause_next = pause_left * 2;
    }
    br_shape_earned = 0;
}

int br_shape_enter(void)
{
    if (BR_UNLIKELY(used == BR_SHAPE_NODES) && parsing == 0) {
        empty_trie();
    }
    parsing++;
    if (BR_UNLIKELY(pause_left != 0)) {
        pause_left--;
        return -1;
    }
    return br_fast_dict ? BR_SHAPE_CREDIT : -1;
}

void br_shape_leave(void)
{
    parsing--;
}

void br_shape_forget(void)
{
    memset(br_shapes, 0, sizeof(br_shapes));
    memset(table, 0, sizeof(table));
    used = 1;
    parsing = 0;
    br_shape_earned = 0;
    pause_left = 0;
    pause_next = 64;
}

void br_shape_release(void)
{
    empty_trie();
    br_shape_forget();
}

static int same_key(const br_key_entry *a, const br_key_entry *b)
{
    return a->len == b->len && a->a == b->a && a->b == b->b &&
           memcmp(a->tail, b->tail, sizeof(a->tail)) == 0;
}

BR_NOINLINE br_shape *br_shape_step(br_shape *nd, PyObject *k, const br_key_entry *src, int *credit)
{
    *credit -= BR_SHAPE_MISS;
    if (nd->depth >= BR_TMPL_MAX || src->key != k) {
        return NULL;
    }
    /* The hash only picks where to look; a node is found by its parent and its bytes. */
    uint64_t h = ((src->a ^ br_seed) * 0x9e3779b97f4a7c15ULL) ^ src->b ^ ((uint64_t)src->len << 56);
    h = (h ^ (h >> 32) ^ (uint64_t)(nd - br_shapes)) * 0xd6e8feb86659fd93ULL;
    if (src->len > 16) {
        for (size_t i = 0; i < sizeof(src->tail); i += 8) {
            h = (h ^ (h >> 32) ^ br_load64(src->tail + i)) * 0x9e3779b97f4a7c15ULL;
        }
    }
    size_t slot = (size_t)(h >> 40) & (TABLE_SIZE - 1);
    for (; table[slot] != 0; slot = (slot + 1) & (TABLE_SIZE - 1)) {
        br_shape *c = &br_shapes[table[slot]];
        if (c->parent == nd && same_key(&c->e, src)) {
            return c;
        }
    }
    if (used == BR_SHAPE_NODES) {
        return NULL;
    }
    for (const br_shape *q = nd; q->depth != 0; q = q->parent) {
        if (same_key(&q->e, src)) {
            return NULL; /* repeated key: the last value wins, in the place of the first */
        }
    }
    *credit -= BR_SHAPE_NODE;
    br_shape *c = &br_shapes[used];
    table[slot] = (uint16_t)used++;
    c->e = *src;
    Py_INCREF(k);
    c->parent = nd;
    c->depth = nd->depth + 1;
    return c;
}

BR_NOINLINE int br_shape_fill_slow(PyObject *d, br_shape *nd, PyObject *const *v)
{
    const Py_ssize_t n = nd->depth;
    PyObject *k[BR_TMPL_MAX];
    for (const br_shape *q = nd; q->depth != 0; q = q->parent) {
        k[q->depth - 1] = q->e.key;
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        if (BR_UNLIKELY(PyDict_SetItem(d, k[i], v[i]) < 0)) {
            return -1;
        }
    }
    if (nd->seen == 0) {
        nd->seen = 1; /* most shapes that occur twice occur often */
    }
    else if (nd->tmpl.keys == NULL) {
        br_template_make(&nd->tmpl, d, k, n);
    }
    for (Py_ssize_t i = 0; i < n; i++) {
        Py_DECREF(v[i]);
    }
    return 0;
}

#endif
