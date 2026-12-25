#!/bin/sh
# quiet.sh NAME COMMAND...: runs a command whose output stays in a file on this machine. Prints the name, the counts and the exit status.
name=$1
shift
dir=${RUNNER_TEMP:-/tmp}/quiet
mkdir -p "$dir"
log=$(mktemp "$dir/XXXXXX")
{ "$@"; } > "$log" 2>&1 < /dev/null
status=$?
# Only numbers and these words leave the file.
counts=$(awk '
    # pytest: the last line of each run
    /^(=+ )?[0-9]+ (passed|failed|error|skipped).* in [0-9.]+s/ { runs++; add("passed failed errors skipped deselected") }
    # the unit tests in Rust
    /^test result:/ { runs++; add("passed failed ignored") }
    # verify/run_all.py
    /^[0-9]+ cases in / { cases += $1 }
    function add(words,    w, n, i, at) {
        n = split(words, w, " ")
        for (i = 1; i <= n; i++)
            if (match($0, "[0-9]+ " substr(w[i], 1, length(w[i]) - (w[i] == "errors"))))
                sum[w[i]] += substr($0, RSTART, RLENGTH) + 0
    }
    END {
        n = split("passed failed errors skipped deselected ignored", w, " ")
        for (i = 1; i <= n; i++) if (w[i] in sum) printf ", %d %s", sum[w[i]], w[i]
        if (cases) printf ", %d cases", cases
        if (runs) printf ", in %d runs", runs
    }' "$log")
echo "$name: exit status $status$counts"
exit $status
