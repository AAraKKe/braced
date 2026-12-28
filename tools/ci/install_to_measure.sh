#!/bin/sh
# Installs what bench/bench.py needs into the Python of python.sh: tools/ci/install_to_measure.sh WHEEL
# orjson and NumPy come from the lock of the tests. On 32-bit systems it is orjson alone: there is no wheel of
# NumPy, and other test packages would have to be compiled.
set -eu
lock=tools/ci/requirements-test.txt
if [ -n "${CONTAINER:-}" ]; then
    sed -n '/^orjson==/,/[^\\]$/p' "$lock" > orjson.txt
    sh tools/ci/python.sh -m pip install --only-binary :all: --require-hashes -r orjson.txt
    rm orjson.txt
else
    python -m pip install --build-constraint tools/ci/requirements-build.txt --require-hashes -r "$lock"
fi
sh tools/ci/python.sh -m pip install --no-index "$1"
