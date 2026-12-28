#!/bin/sh
# The tests with several threads under ThreadSanitizer, which finds accesses to memory that nothing puts in an order, also
# if they did no harm this time. For Linux.
# Usage: tools/ci/tsan.sh DIR [pytest arguments]
#
# Everything has to be instrumented, or the sanitizer does not see what orders the accesses. So this builds a
# free-threaded Python in DIR, which takes some minutes the first time, and both modules in DIR/braced: the C module
# with clang, and the Rust module with the nightly toolchain BRACED_TSAN_TOOLCHAIN, `nightly` by default, and its
# component rust-src. JOBS is the number of processes that build.
#
# tools/ci/tsan.supp has the races inside of CPython that are left out, with the reasons. CPython has a list for its own
# tests, too. It is not used: some of its entries match a whole stack, and so whatever the named function calls.
set -eu
VERSION=3.14.11
SUM=700b6544c39dab58dcde2d9358e77a3408995aa1bf9fa6eb51105432fe4e6335

mkdir -p "$1"
dir=$(cd "$1" && pwd)
shift
cd "$(dirname "$0")/../.."
python=$dir/python-$VERSION
source=$dir/Python-$VERSION
jobs=${JOBS:-$(nproc)}

if [ ! -e "$python/done" ]; then
    curl --proto '=https' --tlsv1.2 -sSf -o "$dir/python.tar.xz" \
        "https://www.python.org/ftp/python/$VERSION/Python-$VERSION.tar.xz"
    echo "$SUM  $dir/python.tar.xz" | sha256sum -c -
    tar xf "$dir/python.tar.xz" -C "$dir"
    (cd "$source" && ./configure -q CC=clang CXX=clang++ --disable-gil --with-thread-sanitizer --prefix="$python" &&
        make -s -j"$jobs" && make -s install COMPILEALL_OPTS="-j$jobs") > "$dir/python.log" 2>&1 || { tail -n 40 "$dir/python.log"; exit 1; }
    "$python/bin/python3" -m pip install -q --only-binary ':all:' --require-hashes \
        -c tools/ci/requirements-test.txt pytest setuptools
    touch "$python/done"
fi

unset BRACED_DUMPS BRACED_NO_RUST BRACED_C_DUMPS BRACED_DEFINES BRACED_SAFE_OBJECTS
export BRACED_SANITIZE=thread   # also for the variants of the C module that some tests build
RUSTUP_TOOLCHAIN=${BRACED_TSAN_TOOLCHAIN:-nightly} \
    "$python/bin/python3" setup.py -q build_ext --build-lib "$dir/braced" --build-temp "$dir/build"
cp src/braced/__init__.py src/braced/__init__.pyi src/braced/py.typed "$dir/braced/braced/"
for module in "$dir"/braced/braced/*.so; do     # without this, the tests would pass whatever they do
    nm -D "$module" | grep -q __tsan_write8 || { echo "$module is not instrumented"; exit 1; }
done

# Files for the reports, because the tests shorten what a child process writes.
rm -f "$dir"/report.*
export BRACED_REQUIRE_ALL=1     # a variant that cannot be built is a failure
export TSAN_OPTIONS="suppressions=$PWD/tools/ci/tsan.supp log_path=$dir/report exitcode=66 history_size=7${TSAN_OPTIONS:+ $TSAN_OPTIONS}"
[ $# -gt 0 ] || set -- tests/security/test_loads_threads.py tests/security/test_dumps_threads.py
status=0
PYTHONPATH="$dir/braced" "$python/bin/python3" -m pytest -q -rs -p no:cacheprovider "$@" || status=$?
for report in "$dir"/report.*; do
    [ ! -e "$report" ] || { cat "$report"; status=1; }
done
exit $status
