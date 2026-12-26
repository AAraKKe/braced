#!/bin/sh
# CI: in a musllinux container, build braced with the oldest supported Rust and run the tests.
#   sh tools/ci/oldest_rust_musl.sh       (the checkout mounted at /src, read-only)
# The other jobs build the module with that Rust only on glibc. With musl the module links GCC's
# unwinder statically, and what the unwinder needs from libgcc with it (setup.py).
set -eu
sh /src/tools/ci/install_rust.sh 1.89.0
export PATH="$HOME/.cargo/bin:$PATH" RUSTUP_TOOLCHAIN=1.89.0 CARGO_BUILD_JOBS=2
# Neither files of an earlier run, nor the toolchain that a checkout may have in .rust/ for another system.
rm -rf /work /build
cp -a /src /work
cd /work
rm -rf .rust
/opt/python/cp314-cp314/bin/python -m venv /venv
/venv/bin/python -m pip install -q --build-constraint tools/ci/requirements-build.txt --require-hashes -r tools/ci/requirements-test.txt
# Not in build/, which may have files of another build if this is run by hand.
make build PY=/venv/bin/python BUILD=/build
grep -q 'release: 1\.89\.0' /build/release/rust/*/.rustc_info.json
# The Rust dumps is the one in use, as the tests of it skip otherwise.
PYTHONPATH="$PWD/src" /venv/bin/python -c "import braced; assert braced.dumps.__module__ == 'braced._dumps_rs', braced.dumps.__module__"
/venv/bin/python tools/fetch_test_data.py
PYTHONPATH="$PWD/src" /venv/bin/python -m pytest -q -rs -p no:cacheprovider -n 2 tests
