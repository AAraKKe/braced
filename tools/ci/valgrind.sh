#!/bin/sh
# Runs the fuzzing suites on the in-place build under Valgrind, which also watches the Rust code.
# Usage, after `make build`: tools/ci/valgrind.sh [SEED [CASES]]
set -eu
cd "$(dirname "$0")/../.."
seed=${1:-1} cases=${2:-6000}
export PYTHONPATH=src:. PYTHONMALLOC=malloc # so that Valgrind sees each object
check() { valgrind --quiet --num-callers=20 --error-exitcode=99 "$@"; }

# Valgrind takes some of the code of Python 3.11 on Arm for a use of values that nobody has set, before any code of
# ours is loaded. If it says that of Python alone, such a report is left out where it is Python's own code that uses the
# value. All others count: values that our modules or the C library use, and reads and writes outside an object.
own=$(mktemp)
trap 'rm -f "$own"' EXIT
if ! check "${PY:-python3}" -c "import datetime, json, random, uuid" 2> "$own"; then
    grep -q 'uninitialised value' "$own" || { cat "$own" >&2; exit 1; }
    echo "Valgrind reports Python itself: values not set that Python's own code uses are left out"
    for kind in Cond Value4 Value8; do
        for file in "*/libpython3*" "*/bin/python3*"; do
            printf '{\n   python-itself\n   Memcheck:%s\n   obj:%s\n}\n' "$kind" "$file"
        done
    done > "$own"
else
    : > "$own"
fi
for suite in fuzz_dumps fuzz_loads fuzz_dumps_hostile; do
    n=$cases
    [ $suite = fuzz_dumps_hostile ] && n=$((cases / 6))
    report=$(mktemp)
    echo "$suite, $n cases, seed $seed"
    check --suppressions="$own" "${PY:-python3}" verify/$suite.py --worker --lib braced --seed "$seed" --batch-size "$n" --report-file "$report"
    # The last line says how many cases ran; any other line is a wrong result.
    cat "$report"
    "${PY:-python3}" - "$report" "$n" <<'P'
import json, sys
records = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
sys.exit([r["type"] for r in records] != ["summary"] or records[0]["done"] != int(sys.argv[2]))
P
    rm -f "$report"
done
