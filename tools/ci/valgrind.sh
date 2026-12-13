#!/bin/sh
# Runs the fuzzing suites on the in-place build under Valgrind, which also watches the Rust code.
# Usage, after `make build`: tools/ci/valgrind.sh [SEED [CASES]]
set -eu
cd "$(dirname "$0")/../.."
seed=${1:-1} cases=${2:-6000}
export PYTHONPATH=src:. PYTHONMALLOC=malloc # so that Valgrind sees each object
for suite in fuzz_dumps fuzz_loads fuzz_dumps_hostile; do
    n=$cases
    [ $suite = fuzz_dumps_hostile ] && n=$((cases / 6))
    report=$(mktemp)
    echo "$suite, $n cases, seed $seed"
    valgrind --quiet --num-callers=20 --error-exitcode=99 \
        "${PY:-python3}" verify/$suite.py --worker --lib braced --seed "$seed" --batch-size "$n" --report-file "$report"
    # The last line says how many cases ran; any other line is a wrong result.
    cat "$report"
    "${PY:-python3}" - "$report" "$n" <<'P'
import json, sys
records = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
sys.exit([r["type"] for r in records] != ["summary"] or records[0]["done"] != int(sys.argv[2]))
P
    rm -f "$report"
done
