#!/bin/sh
# Rust tests: rust/test.sh [cargo arguments], or rust/test.sh miri [cargo arguments].
# PY selects the Python whose layouts are used, python3 by default. Miri (needs a nightly toolchain with
# the component miri) runs no C code and takes the minor version in BRACED_MIRI_MINOR. Without that and without
# arguments it runs everything for 14, and then what concerns the dicts of 10, which have another layout.
# BRACED_MIRI_TOOLCHAIN names another toolchain for it than `nightly`.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-python3}"
export BRACED_PYTHON_LIBS="$("$PY" -c 'import os, sys; sys.stdout.write(os.path.join(sys.base_exec_prefix, "libs"))')"  # for Windows
export BRACED_PYTHON_INCLUDE="$("$PY" -c 'import sys, sysconfig; sys.stdout.write(sysconfig.get_config_var("INCLUDEPY"))')"
case "$(uname -s)" in     # the compiler that setup.py uses, which may not be on the PATH
    MINGW* | MSYS* | CYGWIN*) CC="$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import build; sys.stdout.write(build.clang_cl())' "$ROOT/rust")"; export CC ;;
esac
BR_ROOT="$ROOT"; . "$ROOT/tools/rustenv.sh"
TARGET="${BUILD:-$ROOT/build}/rust/test"
case "$TARGET" in /*) ;; *) TARGET="$PWD/$TARGET" ;; esac
export CARGO_TARGET_DIR="$TARGET"
cd "$ROOT/rust"
HOST="$(rustc -vV | sed -n 's/^host: //p')"
case "$HOST" in     # as in build.py
    x86_64-*) [ "${BRACED_X86_BASELINE:-}" = 1 ] && cpu=x86-64 || cpu=x86-64-v2
              export RUSTFLAGS="${RUSTFLAGS:-} -Ctarget-cpu=$cpu" ;;
esac
export RUST_MIN_STACK=67108864   # 254 nested levels of unoptimised frames
if [ "$1" = miri ]; then
    shift
    nightly="${BRACED_MIRI_TOOLCHAIN:-nightly}"
    export MIRI_SYSROOT="$CARGO_TARGET_DIR/miri-sysroot"
    [ -d "$MIRI_SYSROOT" ] || cargo "+$nightly" miri setup
    if [ $# = 0 ] && [ -z "${BRACED_MIRI_MINOR:-}" ]; then
        cargo "+$nightly" miri test
        export BRACED_MIRI_MINOR=10
        set -- -p braced-py -- 310 hostile
    fi
    cargo "+$nightly" miri test "$@"
    # The SSE2 backend of braced-simd exists only on x86-64: on other machines, Miri runs its tests
    # for an x86-64 target as well.
    case "$HOST" in
        x86_64-*) ;;
        *) x86=x86_64-unknown-linux-gnu
           export MIRI_SYSROOT="$CARGO_TARGET_DIR/miri-sysroot-$x86"
           [ -d "$MIRI_SYSROOT" ] || cargo "+$nightly" miri setup --target "$x86"
           cargo "+$nightly" miri test -p braced-simd --target "$x86" ;;
    esac
    exit
fi
exec cargo test "$@"
