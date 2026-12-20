#!/bin/sh
# Starts a container with a 32-bit system, the official image of Python, and installs what the tests need:
#
#     tools/ci/start_32bit.sh linux/386|linux/arm/v7 3.14 [Debian packages]
#     docker exec py make test
#
# The repository is /braced in it.
set -eu
platform=$1 python=$2
shift 2
if [ "$platform" = linux/arm/v7 ]; then tools/ci/arm32.sh; fi
docker run -d --name py --platform "$platform" -v "$PWD:/braced" -w /braced -e PY=python -e BRACED_REQUIRE_ALL=1 \
    -e PATH=/root/.cargo/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin "python:$python-bookworm" sleep infinity
docker exec py apt-get -qq update
# Valgrind needs libc6-dbg on 32-bit systems
docker exec py apt-get -qq install -y --no-install-recommends valgrind libc6-dbg "$@"
docker exec py tools/ci/install_rust.sh
docker exec py python -m pip install --upgrade pip
# A 64-bit kernel gives its own name unless asked not to, and pip would look for that machine's packages.
# Where the processor cannot run these programs itself, QEMU gives the right name.
docker exec py sh -c 'if setarch linux32 true 2> /dev/null; then set -- setarch linux32 "$@"; fi; exec "$@"' sh \
    python -m pip install --group test
# There are no wheels of NumPy, and building it takes minutes, but hours with QEMU.
case "$platform $(uname -m)" in
    "linux/386 x86_64" | "linux/386 i"?86 | "linux/arm/v7 armv"*) native=true ;;
    "linux/arm/v7 aarch64") if setarch linux32 true 2> /dev/null; then native=true; else native=false; fi ;;
    *) native=false ;;
esac
if [ "$python" = 3.14 ] && $native; then
    docker exec py python -m pip install --no-binary numpy -Csetup-args=-Dallow-noblas=true numpy
fi
docker exec py sh -c 'uname -m; lscpu; gcc --version; python -c "import sys; print(sys.version, sys.int_info)"'
