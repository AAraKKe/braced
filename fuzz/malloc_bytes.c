/* Counts the bytes that malloc has handed out, for musl, which cannot tell. To be preloaded; tests/memory.py asks it.
 *
 * musl's calloc and posix_memalign call the malloc and aligned_alloc of this file, and its realloc moves a block by itself. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <malloc.h>
#include <stdatomic.h>
#include <stddef.h>

#define REAL(type, name) ((type)dlsym(RTLD_NEXT, #name))
static atomic_long bytes;

static void *counted(void *p)
{
    if (p) atomic_fetch_add(&bytes, (long)malloc_usable_size(p));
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
    const long before = p ? (long)malloc_usable_size(p) : 0;
    void *q = REAL(void *(*)(void *, size_t), realloc)(p, n);
    if (q) {
        atomic_fetch_sub(&bytes, before);
        counted(q);
    }
    return q;
}

void free(void *p)
{
    if (p) atomic_fetch_sub(&bytes, (long)malloc_usable_size(p));
    REAL(void (*)(void *), free)(p);
}

long malloc_bytes(void)
{
    return bytes;
}
