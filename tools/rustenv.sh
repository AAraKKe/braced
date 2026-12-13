# Source this to use the project-local Rust toolchain in .rust/ if there is one (nothing is
# installed in $HOME), otherwise the cargo on the PATH:
#   . tools/rustenv.sh
# A sourced file cannot find itself in plain sh (dash, busybox), so scripts set BR_ROOT first;
# bash and zsh work it out. Without either, the current directory is taken as the root.
if [ -n "${BR_ROOT:-}" ]; then
    _br_root="$BR_ROOT"
elif [ -n "${BASH_VERSION:-}" ]; then
    eval '_br_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"'
elif [ -n "${ZSH_VERSION:-}" ]; then
    _br_root="$(cd "$(dirname "$0")/.." && pwd)"
else
    _br_root="$(pwd)"
fi
if [ -d "$_br_root/.rust/cargo" ]; then
    export RUSTUP_HOME="$_br_root/.rust/rustup"
    export CARGO_HOME="$_br_root/.rust/cargo"
    export PATH="$CARGO_HOME/bin:$PATH"
fi
unset _br_root
