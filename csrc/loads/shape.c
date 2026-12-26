/* braced loads: object shapes (see shape.h). */
#include "shape.h"

#if BR_FAST_DICT

#define TABLE_SIZE BR_SHAPE_TABLE
_Static_assert(BR_SHAPE_NODES >= 2 && BR_SHAPE_NODES <= TABLE_SIZE / 2, "shape table too small");

#define FIRST_PAUSE 64

void br_shape_release(br_shapes *t)
{
    /* Releasing a str or a template runs no code that could come back here. */
    for (uint32_t i = 1; i <= t->used; i++) {
        br_template_clear(&t->nodes[i].tmpl);
        Py_XDECREF(t->nodes[i].e.key);
    }
}

static void empty_trie(br_shapes *t)
{
    const uint32_t n = t->used + 1;
    br_shape_release(t);
    memset(t->nodes, 0, n * sizeof(t->nodes[0]));
    memset(t->table, 0, sizeof(t->table));
    t->used = 0;
    if (t->earned >= (uint64_t)n * (BR_SHAPE_MISS + BR_SHAPE_NODE)) {
        t->last_pause = 0;
    }
    else {
        const uint32_t pause = t->last_pause == 0 ? FIRST_PAUSE : t->last_pause * 2;
        t->pause_left = t->last_pause = pause < BR_SHAPE_MAX_PAUSE ? pause : BR_SHAPE_MAX_PAUSE;
    }
    t->earned = 0;
}

int br_shape_enter(br_shapes *t)
{
    if (BR_UNLIKELY(t->used == BR_SHAPE_NODES - 1) && t->parsing == 0) {
        empty_trie(t);
    }
    t->parsing++;
    if (BR_UNLIKELY(t->pause_left != 0)) {
        t->pause_left--;
        return -1;
    }
    return br_fast_dict ? BR_SHAPE_CREDIT : -1;
}

void br_shape_leave(br_shapes *t)
{
    t->parsing--;
}

static int same_key(const br_key_entry *a, const br_key_entry *b)
{
    return a->len == b->len && a->a == b->a && a->b == b->b &&
           memcmp(a->tail, b->tail, sizeof(a->tail)) == 0;
}

BR_NOINLINE br_shape *br_shape_step(br_shapes *t, uint64_t seed, br_shape *nd, PyObject *k, const br_key_entry *src,
                                    int *credit)
{
    *credit -= BR_SHAPE_MISS;
    if (nd->depth >= BR_TMPL_MAX || src->key != k) {
        return NULL;
    }
    /* The hash only picks where to look; a node is found by its parent and its bytes. */
    uint64_t h = ((src->a ^ seed) * 0x9e3779b97f4a7c15ULL) ^ src->b ^ ((uint64_t)src->len << 56);
    h = (h ^ (h >> 32) ^ (uint64_t)(nd - t->nodes)) * 0xd6e8feb86659fd93ULL;
    if (src->len > 16) {
        for (size_t i = 0; i < sizeof(src->tail); i += 8) {
            h = (h ^ (h >> 32) ^ br_load64(src->tail + i)) * 0x9e3779b97f4a7c15ULL;
        }
    }
    size_t slot = (size_t)(h >> 40) & (TABLE_SIZE - 1);
    for (; t->table[slot] != 0; slot = (slot + 1) & (TABLE_SIZE - 1)) {
        br_shape *c = &t->nodes[t->table[slot]];
        if (c->parent == nd && same_key(&c->e, src)) {
            return c;
        }
    }
    if (t->used == BR_SHAPE_NODES - 1) {
        return NULL;
    }
    for (const br_shape *q = nd; q->depth != 0; q = q->parent) {
        if (same_key(&q->e, src)) {
            return NULL; /* repeated key: the last value wins, in the place of the first */
        }
    }
    *credit -= BR_SHAPE_NODE;
    br_shape *c = &t->nodes[++t->used];
    t->table[slot] = (uint16_t)t->used;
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
