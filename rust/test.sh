#!/bin/sh
# Rust tests: rust/test.sh [cargo arguments], or rust/test.sh miri [cargo arguments].
# PY selects the Python whose layouts are used, python3 by default. Miri (needs a nightly toolchain with
# the component miri) runs no C code and takes the minor version in BRACED_MIRI_MINOR. Without that and without
# arguments it runs everything for 14, and then, on a 64-bit target, what concerns the dicts of 10, which have
# another layout.
# BRACED_MIRI_TOOLCHAIN names another toolchain for it than `nightly`, and BRACED_MIRI_TARGET another target
# than this machine, such as i686-unknown-linux-gnu.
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
case "$1 $(rustc -vV | sed -n 's/^host: //p')" in     # as in build.py
    miri\ *) ;;       # uses the portable code, perhaps for another target
    *\ x86_64-*) export RUSTFLAGS="${RUSTFLAGS:-} -Ctarget-cpu=x86-64-v2" ;;
    *\ i686-*) export RUSTFLAGS="${RUSTFLAGS:-} -Ctarget-feature=+sse3,+ssse3,+sse4.1" ;;
esac
export RUST_MIN_STACK=67108864   # 254 nested levels of unoptimised frames
if [ "$1" = miri ]; then
    shift
    nightly="${BRACED_MIRI_TOOLCHAIN:-nightly}"
    [ -n "${BRACED_MIRI_MINOR:-}" ] || unset BRACED_MIRI_MINOR   # empty is the default, as in CI
    target="${BRACED_MIRI_TARGET:-}"
    export MIRI_SYSROOT="$CARGO_TARGET_DIR/miri-sysroot$target"
    [ -d "$MIRI_SYSROOT" ] || cargo "+$nightly" miri setup ${target:+--target "$target"}
    if [ $# = 0 ] && [ -z "${BRACED_MIRI_MINOR:-}" ]; then
        cargo "+$nightly" miri test ${target:+--target "$target"}
        case "$target" in       # the tables of dicts of 3.10 are read only on 64-bit systems
            "" | x86_64-* | aarch64-*) ;;
            *) exit 0 ;;
        esac
        export BRACED_MIRI_MINOR=10
        set -- -p braced-py -- 310 hostile
    fi
    exec cargo "+$nightly" miri test ${target:+--target "$target"} "$@"
fi
exec cargo test "$@"
