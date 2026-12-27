/* braced loads: UTF-8 to the characters of a str, 16 bytes at a time (see text.c). */
#ifndef BRACED_TEXT_H
#define BRACED_TEXT_H

#include "reader.h"

#if BR_SIMD
/* Shorter texts are left to the decoders in strings.c. */
#define BR_TEXT_LEAST 24

/* Whether br_decode_text is quicker than the decoders in strings.c for at least BR_TEXT_LEAST bytes, from the number of
 * bytes and characters and the largest byte. Its time depends on the number of bytes only, so it pays where characters of
 * different lengths take turns. The limits are from measurements; a wrong answer costs time and nothing else. */
BR_INLINE int br_text_pays(size_t n, size_t chars, uint8_t max)
{
    if (max >= 0xf0) {
        return n == 4 * chars;      /* a few of them among others are quicker one by one */
    }
#if BR_SSE
    return max < 0xe0 || n >= 48;
#else
    /* strings.c has loops for runs of ASCII and of characters of two and of three bytes there, and they are quicker if the
     * runs are long. So only text without characters of three bytes gains, and only if there are enough characters that are
     * not ASCII and, outside of Latin, enough that are (chars - extra, if the text is valid). The shorter the text, the more of them it takes. */
    const size_t extra = n - chars, half = n < 40 ? 2 : 1;
    if (max < 0xc4) {
        return 32 * extra >= half * chars;
    }
    return max < 0xe0 && 32 * extra >= chars && (16 - half) * chars >= 16 * extra;
#endif
}

/* Strict (RFC 3629). `chars` is the number of bytes in s[0..n) that are not continuation bytes, which is the number of
 * characters if s is valid; d has room for exactly that many. `max` is the largest byte, at least 0x80; it decides the
 * size of a character in d: 1 byte below 0xc4, 4 from 0xf0 on, else 2. -1 if s is not valid; then the contents of d
 * mean nothing. Reads only s[0..n) (rule J1) and writes only the `chars` characters. */
int br_decode_text(void *d, size_t chars, const uint8_t *s, size_t n, uint8_t max);
#endif

#endif
