#!/bin/sh
# Installs what bench/bench.py needs into the Python of python.sh: tools/ci/install_to_measure.sh WHEEL...
# Of the wheels it takes the one for this Python: `cp315-*` in a pattern also matches the wheel for free-threaded Python.
#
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
wheel=$(sh tools/ci/python.sh -c '
import sys, sysconfig
abi = "cp%d%d" % sys.version_info[:2] + "t" * bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
fitting = [w for w in sys.argv[1:] if w.split("-")[-2:-1] == [abi]]
if len(fitting) != 1:
    sys.exit(f"expected one wheel for {abi}, found {fitting} in {sys.argv[1:]}")
sys.stdout.write(fitting[0])     # no line end: on Windows, the shell would keep a part of it
' "$@")
sh tools/ci/python.sh -m pip install --no-index "$wheel"
