#!/bin/sh
# Starts a container with a 32-bit system, the official image of Python, and installs what the tests need:
#
#     [NUMPY=1] tools/ci/start_32bit.sh linux/386|linux/arm/v7 3.14 [Debian packages]
#     docker exec py make test
#
# The repository is /braced in it. There are no wheels of NumPy for 32-bit systems. NUMPY=1 builds it, for
# Python 3.12 and later: that takes minutes, or hours with QEMU, where it is left out.
set -eu
platform=$1 python=$2
shift 2
if [ "$platform" = linux/arm/v7 ]; then tools/ci/arm32.sh; fi
docker run -d --name py --platform "$platform" -v "$PWD:/braced" -w /braced -e PY=python -e BRACED_REQUIRE_ALL=1 \
    -e PATH=/root/.cargo/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin "python:$python-bookworm" sleep infinity
docker exec py apt-get -qq update
docker exec py apt-get -qq install -y --no-install-recommends jq "$@"      # jq is for tests/test_release.py
docker exec py tools/ci/install_rust.sh
# The version that cibuildwheel uses. The pip of the older images does not know --build-constraint.
echo "pip==26.3.1 --hash=sha256:5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb" |
    docker exec -i py python -m pip install -q --require-hashes -r /dev/stdin
# A 64-bit kernel gives its own name unless asked not to, and pip would look for that machine's packages.
# Where the processor cannot run these programs itself, QEMU gives the right name.
docker exec py sh -c 'if setarch linux32 true 2> /dev/null; then set -- setarch linux32 "$@"; fi; exec "$@"' sh \
    python -m pip install --build-constraint tools/ci/requirements-build.txt --require-hashes -r tools/ci/requirements-test.txt
case "$platform $(uname -m)" in
    "linux/386 x86_64" | "linux/386 i"?86 | "linux/arm/v7 armv"*) native=true ;;
    "linux/arm/v7 aarch64") if setarch linux32 true 2> /dev/null; then native=true; else native=false; fi ;;
    *) native=false ;;
esac
if [ -n "${NUMPY:-}" ] && $native; then
    # The entry of the lock for these versions of Python, with its hashes and without its condition on the machine.
    sed -n "/^numpy==.*>= '3\.12'/,/[^\\\\]\$/p" tools/ci/requirements-test.txt | sed '1s/ ;.*/ \\/' |
        docker exec -i py python -m pip install --require-hashes --no-binary numpy -Csetup-args=-Dallow-noblas=true -r /dev/stdin
    docker exec py python -c "import numpy"     # fails if the lock has no such entry any more
fi
docker exec py sh -c 'uname -m; lscpu; gcc --version; python -c "import sys; print(sys.version, sys.int_info)"'
