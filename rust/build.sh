#!/bin/sh
# Builds braced._dumps_rs for one Python and copies it into the package directory DEST:
#   rust/build.sh python3 src/braced
# One build per Python version. docs/building.md lists the variables it reads.
#
# STD=private rebuilds the Rust standard library, see small.toml, for a file that is 150 KB smaller.
# That needs the component rust-src and unstable flags. The default, STD=prebuilt, takes the one that
# comes with Rust. The code of braced is the same in both.
set -e
PY="$1"; DEST="$2"
test -n "$DEST" || { echo "usage: $0 PYTHON DEST" >&2; exit 2; }
eval "$("$PY" -c 'import sysconfig as s; g = s.get_config_var
print("BRACED_PYTHON_INCLUDE=%r SUFFIX=%r TAG=%r" % (g("INCLUDEPY"), g("EXT_SUFFIX"), g("SOABI")))')"
export BRACED_PYTHON_INCLUDE
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BR_ROOT="$ROOT"; . "$ROOT/tools/rustenv.sh"
PROFILE="${PROFILE:-release}"
# SSE4.2 and older, which every x86-64 CPU since 2009 has. csrc/common/module.c checks it at import.
case "${TRIPLE:-$(rustc -vV | sed -n 's/^host: //p')}" in
    x86_64-*) export RUSTFLAGS="${RUSTFLAGS:-} -Ctarget-cpu=x86-64-v2" ;;
esac
# The speed of a short loop depends on its address, and that changes with any change elsewhere. With all functions
# on a multiple of 32, a comparison of two builds shows what the change does, see docs/benchmarks.md.
export RUSTFLAGS="${RUSTFLAGS:-} -Cllvm-args=-align-all-functions=5"
# One target directory per ABI, or cargo would rebuild braced-py for every switch. The wheels set
# BRACED_RUST_TARGET instead: they build each ABI once, and then share the standard library.
TARGET="${BRACED_RUST_TARGET:-${BUILD:-$ROOT/build}/rust/$TAG}"
case "$TARGET" in /*) ;; *) TARGET="$PWD/$TARGET" ;; esac
if [ "${STD:-prebuilt}" = private ] && [ "$PROFILE" = release ]; then
    if [ ! -d "$(rustc --print sysroot)/lib/rustlib/src/rust/library" ]; then
        echo "rust/build.sh: the source of the standard library is missing." >&2
        echo "Install it with: rustup component add rust-src, or use STD=prebuilt." >&2
        exit 1
    fi
    TRIPLE="${TRIPLE:-$(rustc -vV | sed -n 's/^host: //p')}"
    export RUSTC_BOOTSTRAP=1
    # No source positions and no derived Debug output in panic messages, and unwind tables that are
    # right at calls only, where panics come from.
    export RUSTFLAGS="${RUSTFLAGS:-} -Zlocation-detail=none -Zfmt-debug=none -Zuse-sync-unwind=yes"
    CARGO_ARGS="--config $ROOT/rust/small.toml --target $TRIPLE ${CARGO_ARGS:-}"
fi
cargo build --manifest-path "$ROOT/rust/Cargo.toml" --target-dir "$TARGET" --profile "$PROFILE" -p braced-py ${CARGO_ARGS:-}
for lib in "$TARGET/${TRIPLE:+$TRIPLE/}$PROFILE"/libdumps_rs.dylib "$TARGET/${TRIPLE:+$TRIPLE/}$PROFILE"/libdumps_rs.so; do
    if [ -f "$lib" ]; then
        mkdir -p "$DEST"
        # A new file, not new contents: a running Python may have the old one mapped.
        cp "$lib" "$DEST/_dumps_rs$SUFFIX.new" && mv -f "$DEST/_dumps_rs$SUFFIX.new" "$DEST/_dumps_rs$SUFFIX"
    fi
done
