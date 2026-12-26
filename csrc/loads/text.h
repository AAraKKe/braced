/* braced loads: UTF-8 to the characters of a str, 16 bytes at a time (see text.c). */
#ifndef BRACED_TEXT_H
#define BRACED_TEXT_H

#include "reader.h"

#if BR_SIMD
/* Shorter texts are left to the decoders in strings.c. */
#ifndef BR_TEXT_LEAST
#define BR_TEXT_LEAST 24
#endif

/* Whether br_decode_text is quicker than the decoders in strings.c, from the number of bytes and characters and the
 * largest byte. It takes the same time for 16 bytes of any text, so it pays where characters of different lengths take
 * turns, but not for four-byte characters among others. On AArch64 strings.c has loops for runs of characters of two and
 * three bytes and of ASCII, which are as good for CJK text. */
BR_INLINE int br_text_pays(size_t n, size_t chars, uint8_t max)
{
    if (max >= 0xf0) {
        return n == 4 * chars;
    }
    return max < 0xe0 ? BR_SSE || max < 0xc4 || n != 2 * chars : BR_SSE;
}

/* Strict (RFC 3629). `chars` is the number of bytes in s[0..n) that are not continuation bytes, which is the number of
 * characters if s is valid; d has room for exactly that many. `max` is the largest byte, at least 0x80; it decides the
 * size of a character in d: 1 byte below 0xc4, 4 from 0xf0 on, else 2. -1 if s is not valid; then the contents of d
 * mean nothing. Reads only s[0..n) (rule J1) and writes only the `chars` characters. */
int br_decode_text(void *d, size_t chars, const uint8_t *s, size_t n, uint8_t max);
#endif

#endif
