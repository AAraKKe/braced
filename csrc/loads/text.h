/* braced loads: UTF-8 to the characters of a str, 16 bytes at a time (see text.c). */
#ifndef BRACED_TEXT_H
#define BRACED_TEXT_H

#include "reader.h"

/* For x86-64 only: the loops in strings.c have vector code for 64-bit Arm. The same method with NEON made German and Russian
 * up to twice as fast there, but text that stayed with the loops, such as Chinese with English words, 1 to 4 % slower.
 * 32-bit x86 has BR_SSE too, but keeps the loops: it has half as many vector registers, and nothing was measured there. */
#if BR_SSE && defined(__x86_64__)
#define BR_TEXT 1

/* Shorter texts are left to the decoders in strings.c. */
#define BR_TEXT_LEAST 24

/* Whether br_decode_text is quicker than the decoders in strings.c for at least BR_TEXT_LEAST bytes, from the number of
 * bytes and characters and the largest byte. The limits are from measurements; a wrong answer costs time and nothing
 * else. */
BR_INLINE int br_text_pays(size_t n, size_t chars, uint8_t max)
{
    if (max >= 0xf0) {
        return n == 4 * chars;      /* a few of them among others are quicker one by one */
    }
    return max < 0xe0 || n >= 48;
}

/* Strict (RFC 3629). `chars` is the number of bytes in s[0..n) that are not continuation bytes, which is the number of
 * characters if s is valid; d has room for exactly that many. `max` is the largest byte, at least 0x80; it decides the
 * size of a character in d: 1 byte below 0xc4, 4 from 0xf0 on, else 2. -1 if s is not valid; then the contents of d
 * mean nothing. Reads only s[0..n) (rule J1) and writes only the `chars` characters. */
int br_decode_text(void *d, size_t chars, const uint8_t *s, size_t n, uint8_t max);
#else
#define BR_TEXT 0
#endif

#endif
