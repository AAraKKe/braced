/* braced loads: key and value-string caches (see cache.h). */
#include "cache.h"

br_key_entry br_keys[BR_KEY_SLOTS + 1];
br_val_entry br_vals[BR_VAL_SLOTS];
uint64_t br_seed;

#define M(n) ((1ULL << (8 * (n))) - 1)
const uint64_t br_head_mask[17][2] = {
    {0, 0},       {M(1), 0},    {M(2), 0},    {M(3), 0},    {M(4), 0},    {M(5), 0},
    {M(6), 0},    {M(7), 0},    {~0ULL, 0},   {~0ULL, M(1)}, {~0ULL, M(2)}, {~0ULL, M(3)},
    {~0ULL, M(4)}, {~0ULL, M(5)}, {~0ULL, M(6)}, {~0ULL, M(7)}, {~0ULL, ~0ULL},
};
#undef M

int br_cache_init(void)
{
    for (size_t i = 0; i <= BR_KEY_SLOTS; i++) {
        if (br_keys[i].key == NULL) {
            br_keys[i].a = 1; /* with ma == 0 this matches nothing */
        }
    }
    /* Slot choice follows CPython's per-process string hash seed, so slot collisions
     * cannot be precomputed. They would only cost time, never correctness. */
    PyObject *s = PyUnicode_FromString("braced key cache seed");
    if (s == NULL) {
        return -1;
    }
    Py_hash_t h = PyObject_Hash(s);
    Py_DECREF(s);
    if (h == -1) {
        return -1;
    }
    br_seed = (uint64_t)h;
    return 0;
}

void br_cache_forget(void)
{
    memset(br_keys, 0, sizeof(br_keys));
    memset(br_vals, 0, sizeof(br_vals));
    br_seed = 0;
}

void br_cache_release(void)
{
    for (size_t i = 0; i <= BR_KEY_SLOTS; i++) {
        Py_XDECREF(br_keys[i].key);
    }
    for (size_t i = 0; i < BR_VAL_SLOTS; i++) {
        Py_XDECREF(br_vals[i].str);
    }
    br_cache_forget();
}

BR_NOINLINE PyObject *br_key_insert(br_key_entry *e, const uint8_t *s, size_t n, PyObject *str)
{
    BR_CHECK(n <= BR_KEY_MAX);
    PyObject *u = str;
    if (u == NULL) {
        u = n == 0 ? PyUnicode_New(0, 0) : br_str_ascii(s, n);
        if (u == NULL) {
            return NULL;
        }
    }
    if (PyObject_Hash(u) == -1) { /* cannot fail for an exact str; fills its hash cache */
        Py_DECREF(u);
        return NULL;
    }
    uint8_t head[16] = {0};
    memcpy(head, s, n < 16 ? n : 16);
    PyObject *old = e->key;
    e->a = br_load64(head);
    e->b = br_load64(head + 8);
    e->ma = br_head_mask[n < 16 ? n : 16][0];
    e->mb = br_head_mask[n < 16 ? n : 16][1];
    e->len = (uint32_t)n;
    memset(e->tail, 0, sizeof(e->tail));
    if (n > 16) {
        memcpy(e->tail, s + 16, n - 16);
    }
    e->key = Py_NewRef(u);
    Py_XDECREF(old);
    return u;
}
