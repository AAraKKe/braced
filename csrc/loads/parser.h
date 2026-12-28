/* braced loads: parser entry point. */
#ifndef BRACED_PARSER_H
#define BRACED_PARSER_H

#include "state.h"

/* Parse one JSON document of len >= 1 bytes that stay readable and unmodified for the
 * duration of the call. Returns a new reference, or NULL: either *err != BR_E_NONE and
 * *errpos is the byte offset of the problem, or a Python exception is set. credit is what
 * br_shape_enter returned. */
PyObject *br_parse(br_state *state, const uint8_t *begin, size_t len, int credit, br_err *err, size_t *errpos);

#endif
