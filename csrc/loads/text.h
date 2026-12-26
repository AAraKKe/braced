/* braced loads: UTF-8 to the characters of a str, 16 bytes at a time (see text.c). */
#ifndef BRACED_TEXT_H
#define BRACED_TEXT_H

#include "reader.h"

/* Strict (RFC 3629). `cap` is the number of bytes in s[0..n) that are not continuation bytes, which is the
 * number of characters if s is valid; d has room for exactly that many of `width` bytes. `max` is the largest
 * byte, from which the caller chose the width. -1 if s is not valid; d then has undefined contents. */
int br_decode_utf8(void *d, int width, size_t cap, const uint8_t *s, size_t n, uint8_t max);

#endif
