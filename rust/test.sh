#!/bin/sh
# Rust tests: rust/test.sh [cargo arguments], or rust/test.sh miri [cargo arguments].
# PY selects the Python whose layouts are used, python3 by default. Miri (needs a nightly toolchain with
# the component miri) runs no C code and takes the minor version in BRACED_MIRI_MINOR. Without that and without
# arguments it runs three parts, or those that BRACED_MIRI_PARTS names: `14` is everything for 3.14, `11` the tests of what
# differs before 3.12, and `14t` the tests of braced-py for 3.14 without the GIL. BRACED_MIRI_GIL_DISABLED=1 selects the latter
# together with arguments or a minor version, and changes nothing for the parts.
# BRACED_MIRI_TOOLCHAIN names another toolchain for it than `nightly`, and BRACED_MIRI_TARGET another target
# than this machine, such as i686-unknown-linux-gnu. For one with 32 bits there is no part `14t`.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-python3}"
export BRACED_PYTHON_LIBS="$("$PY" -c 'import os, sys; sys.stdout.write(os.path.join(sys.base_exec_prefix, "libs"))')"  # for Windows
export BRACED_PYTHON_INCLUDE="$("$PY" -c 'import sys, sysconfig; sys.stdout.write(sysconfig.get_config_var("INCLUDEPY"))')"
export BRACED_PYTHON_GIL_DISABLED="$("$PY" -c 'import sys, sysconfig; sys.stdout.write(str(int(bool(sysconfig.get_config_var("Py_GIL_DISABLED")))))')"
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
    export BRACED_PYTHON_GIL_DISABLED="${BRACED_MIRI_GIL_DISABLED:-0}"
    [ -d "$MIRI_SYSROOT" ] || cargo "+$nightly" miri setup ${target:+--target "$target"}
    if [ $# = 0 ] && [ -z "${BRACED_MIRI_MINOR:-}" ]; then
        case "$target" in i?86-* | arm*) parts="14 11" ;; *) parts="14 11 14t" ;; esac
        for part in ${BRACED_MIRI_PARTS:-$parts}; do
            case "$part" in
                14) BRACED_PYTHON_GIL_DISABLED=0 cargo "+$nightly" miri test ${target:+--target "$target"} ;;
                11) BRACED_PYTHON_GIL_DISABLED=0 BRACED_MIRI_MINOR=11 cargo "+$nightly" miri test ${target:+--target "$target"} -p braced-py -- class_changes hostile no_memory owed recursi values ;;
                14t) BRACED_PYTHON_GIL_DISABLED=1 cargo "+$nightly" miri test ${target:+--target "$target"} -p braced-py ;;
                *) echo "BRACED_MIRI_PARTS: unknown part $part" >&2; exit 2 ;;
            esac
        done
        exit
    fi
    exec cargo "+$nightly" miri test ${target:+--target "$target"} "$@"
fi
exec cargo test "$@"
