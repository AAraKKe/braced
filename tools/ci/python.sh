#!/bin/sh
# Runs the Python to measure with: tools/ci/python.sh ARGUMENTS
# With CONTAINER=linux/386 it is a 32-bit one, for which CI has no other source: that of the official
# image for PYTHON, such as 315, in a container that the first call starts. It runs at full speed.
set -eu
if [ -z "${CONTAINER:-}" ]; then
    exec python "$@"
fi
if ! docker inspect braced-python > /dev/null 2>&1; then
    sudo sysctl -qw kernel.perf_event_paranoid=1
    docker run -d --name braced-python --privileged --platform "$CONTAINER" -v "$PWD:/braced" -w /braced \
        -e GITHUB_SHA -e ImageOS -e ImageVersion "python:3.${PYTHON#3}-slim-trixie" sleep infinity > /dev/null
fi
# Without setarch the kernel says that this is a 64-bit machine, and pip would look for its packages.
exec docker exec braced-python setarch linux32 python "$@"
