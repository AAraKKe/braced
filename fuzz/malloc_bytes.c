/* Counts the blocks that malloc has handed out, and their bytes, for musl, which cannot tell. To be preloaded; tests/memory.py
 * asks it. The bytes are those that were asked for, so only the number of blocks shows a leak of very small ones.
 *
 * musl's calloc and posix_memalign call the malloc and aligned_alloc of this file, and its realloc moves a block by itself. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <malloc.h>
#include <stdatomic.h>
#include <stddef.h>

#ifdef __GLIBC__
#error "glibc has mallinfo, and its dlsym can call calloc, which would come back here"
#endif

/* The function of the C library. The threads that look it up at the same time find the same one. */
#define REAL(type, name) ((type)find(&real_##name, #name))
static _Atomic(void *) real_malloc, real_aligned_alloc, real_realloc, real_free;
static atomic_long blocks, bytes;

static void *find(_Atomic(void *) *place, const char *name)
{
    void *p = atomic_load(place);
    if (!p) {
        p = dlsym(RTLD_NEXT, name);
        atomic_store(place, p);
    }
    return p;
}

static void *counted(void *p)
{
    if (p) {
        atomic_fetch_add(&blocks, 1);
        atomic_fetch_add(&bytes, (long)malloc_usable_size(p));
    }
    return p;
}

void *malloc(size_t n)
{
    return counted(REAL(void *(*)(size_t), malloc)(n));
}

void *aligned_alloc(size_t align, size_t n)
{
    return counted(REAL(void *(*)(size_t, size_t), aligned_alloc)(align, n));
}

void *realloc(void *p, size_t n)
{
    if (!p) return malloc(n);
    const long before = (long)malloc_usable_size(p);
    void *q = REAL(void *(*)(void *, size_t), realloc)(p, n);
    if (q) atomic_fetch_add(&bytes, (long)malloc_usable_size(q) - before);
    return q;
}

void free(void *p)
{
    if (p) {
        atomic_fetch_sub(&blocks, 1);
        atomic_fetch_sub(&bytes, (long)malloc_usable_size(p));
    }
    REAL(void (*)(void *), free)(p);
}

long malloc_blocks(void)
{
    return blocks;
}

long malloc_bytes(void)
{
    return bytes;
}
