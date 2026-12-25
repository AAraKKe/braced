#!/bin/sh
# tools/ci/valgrind.sh, but its output stays in files on the machine. Prints the result and the number of errors only.
# (With XML it also looks for leaks, which valgrind.sh does not do: they are not counted.)
cd "$(dirname "$0")/../.."
dir=$(mktemp -d)
VALGRIND_OPTS="--show-leak-kinds=none --errors-for-leak-kinds=none --xml=yes --xml-file=$dir/%p.xml" tools/ci/valgrind.sh "$@" > "$dir/output" 2>&1 && result=passed || result=failed
echo "$result, errors: $(cat "$dir"/*.xml 2> /dev/null | grep -c '<error>')"
[ $result = passed ]
