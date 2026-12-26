/* braced loads: the states without the GIL (see pool.h). */
#include "pool.h"

#ifdef Py_GIL_DISABLED

_Static_assert(BR_POOL_SLOTS > 0 && (BR_POOL_SLOTS & (BR_POOL_SLOTS - 1)) == 0, "the number of slots");

/* A slot has two cache lines, because some processors fetch them in pairs: threads with different slots do not slow
 * each other down. */
static struct {
    _Alignas(128) br_state *state; /* or NULL; only with atomic operations */
} slots[BR_POOL_SLOTS];
static int keep = 0; /* between br_pool_open and br_pool_release; only with atomic operations */

/* Where this thread starts to look. The ids of threads are often addresses that differ in a few bits somewhere in the
 * middle. A bit of the product depends on those of the id that are not above it, so take high ones. */
static size_t first_slot(void)
{
    const uint64_t x = (uint64_t)PyThread_get_thread_ident() * 0x9e3779b97f4a7c15ULL;
    return (size_t)(x >> 48);
}

/* PyMem_RawCalloc aligns to 16 bytes, so there is room for its address in front of the state. The system provides the
 * pages of so large a block when they are used first. */
static br_state *allocate(void)
{
    char *block = PyMem_RawCalloc(1, sizeof(br_state) + BR_STATE_ALIGN);
    if (block == NULL) {
        return NULL;
    }
    char *at = block + BR_STATE_ALIGN - (uintptr_t)block % BR_STATE_ALIGN;
    BR_CHECK((size_t)(at - block) >= sizeof(void *));
    ((void **)(void *)at)[-1] = block;
    return (br_state *)(void *)at;
}

static void discard(br_state *state)
{
    br_state_release(state);
    PyMem_RawFree(((void **)state)[-1]);
}

static BR_COLD br_state *make(void)
{
    br_state *state = allocate();
    if (state == NULL) {
        PyErr_NoMemory();
        return NULL;
    }
    if (br_state_init(state) < 0) {
        discard(state);
        return NULL;
    }
    return state;
}

br_state *br_pool_take(void)
{
    const size_t first = first_slot();
    for (size_t i = 0; i < BR_POOL_SLOTS; i++) {
        br_state **const at = &slots[(first + i) % BR_POOL_SLOTS].state;
        /* Look first: the exchange takes the cache line away from others even if there is nothing. */
        if (__atomic_load_n(at, __ATOMIC_RELAXED) != NULL) {
            br_state *const state = __atomic_exchange_n(at, NULL, __ATOMIC_ACQUIRE);
            if (BR_LIKELY(state != NULL)) {
                return state;
            }
        }
    }
    return make();
}

void br_pool_give(br_state *state)
{
    if (BR_LIKELY(__atomic_load_n(&keep, __ATOMIC_RELAXED))) {
        const size_t first = first_slot();
        for (size_t i = 0; i < BR_POOL_SLOTS; i++) {
            br_state **const at = &slots[(first + i) % BR_POOL_SLOTS].state;
            br_state *none = NULL;
            if (__atomic_load_n(at, __ATOMIC_RELAXED) == NULL &&
                __atomic_compare_exchange_n(at, &none, state, 0, __ATOMIC_RELEASE, __ATOMIC_RELAXED)) {
                return;
            }
        }
    }
    discard(state);
}

void br_pool_open(void)
{
    __atomic_store_n(&keep, 1, __ATOMIC_RELAXED);
}

void br_pool_release(void)
{
    __atomic_store_n(&keep, 0, __ATOMIC_RELAXED);
    for (size_t i = 0; i < BR_POOL_SLOTS; i++) {
        br_state *const state = __atomic_exchange_n(&slots[i].state, NULL, __ATOMIC_ACQUIRE);
        if (state != NULL) {
            discard(state);
        }
    }
}

void br_pool_forget(void)
{
    __atomic_store_n(&keep, 0, __ATOMIC_RELAXED);
    for (size_t i = 0; i < BR_POOL_SLOTS; i++) {
        __atomic_store_n(&slots[i].state, NULL, __ATOMIC_RELAXED);
    }
}

#endif
