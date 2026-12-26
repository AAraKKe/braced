/* braced loads: UTF-8 to the characters of a str, 16 bytes at a time (see text.c). */
#ifndef BRACED_TEXT_H
#define BRACED_TEXT_H

#include "reader.h"

#if BR_SIMD
/* Shorter texts are left to the decoders in strings.c. */
#define BR_TEXT_LEAST (BR_SSE ? 40 : 24)

/* Whether br_decode_text is quicker than the decoders in strings.c for at least BR_TEXT_LEAST bytes, from the number of
 * bytes and characters and the largest byte. Its time depends on the number of bytes only, so it pays where characters of
 * different lengths take turns, but not for four-byte characters among others. The limits are from measurements. */
BR_INLINE int br_text_pays(size_t n, size_t chars, uint8_t max)
{
    if (max >= 0xf0) {
        return n == 4 * chars;
    }
#if BR_SSE
    return max < 0xe0 || n >= 64;
#else
    /* strings.c has loops for runs of ASCII and of characters of two and three bytes there. They are quicker if the runs are
     * long, so this needs one character in 16 that is not ASCII and, in other scripts than Latin, enough that are. */
    const size_t two = n - chars, ascii = chars - two;
    return max < 0xe0 && 16 * two >= chars && (max < 0xc4 || (n < 40 ? 8 : 16) * ascii >= chars);
#endif
}

/* Strict (RFC 3629). `chars` is the number of bytes in s[0..n) that are not continuation bytes, which is the number of
 * characters if s is valid; d has room for exactly that many. `max` is the largest byte, at least 0x80; it decides the
 * size of a character in d: 1 byte below 0xc4, 4 from 0xf0 on, else 2. -1 if s is not valid; then the contents of d
 * mean nothing. Only for texts for which br_text_pays says yes: AArch64 has no code for three-byte characters here. Reads
 * only s[0..n) (rule J1) and writes only the `chars` characters. */
int br_decode_text(void *d, size_t chars, const uint8_t *s, size_t n, uint8_t max);
#endif

#endif
