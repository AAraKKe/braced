#!/bin/sh
# On 32-bit x86, after `make build`: a processor that lacks what the modules are compiled for gets an
# ImportError, and the oldest one that has it works. Needs qemu-i386, which emulates them. BRACED_DIR is
# where braced is, src by default; for a wheel, the directory it was installed into.
set -eu
cd "$(dirname "$0")/../.."
export PYTHONPATH="${BRACED_DIR:-src}"
py=$(command -v "${PY:-python3}")

expect() {      # PROCESSOR, the last line of the output, the program
    echo "$1: $2"
    out=$(qemu-i386 -cpu "$1" "$py" -c "$3" 2>&1) || true
    [ "$(printf '%s\n' "$out" | tail -n 1)" = "$2" ] || { printf '%s\n' "$out"; exit 1; }
}

refused="ImportError: braced needs a CPU with SSSE3 and SSE4.1"
expect pentium3 "$refused" "import braced"      # no SSE2 either
expect core2duo "$refused" "import braced"      # no SSE4.1
for feature in sse2 sse3 ssse3 sse4.1; do       # each one alone is missed, too
    expect "Penryn,-$feature" "$refused" "import braced"
done
expect Penryn "the same" "
import json, braced
text = open('bench/data/twitter.json', 'rb').read()
value = json.loads(text)
out = braced.dumps(value)
print('the same' if braced.loads(text) == value == json.loads(out) else 'wrong')"
