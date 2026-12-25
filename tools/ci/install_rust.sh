#!/bin/sh
# Install the pinned Rust toolchain inside a Linux build container (cibuildwheel before-all).
# rustup-init is fetched by exact version and checked against a known SHA-256, instead of piping
# a script from the network into a shell. Update RUSTUP and the four sums together, from
# https://static.rust-lang.org/rustup/archive/<version>/<target>/rustup-init.sha256
set -eu

RUSTUP=1.29.3
TOOLCHAIN="${1:-1.100.1}"

case "$(uname -m)$(getconf LONG_BIT)" in
    x86_6464) arch=x86_64 ;;
    aarch6464 | arm6464) arch=aarch64 ;;
    i?8632 | x86_6432) arch=i686 ;;
    armv7l32 | armv8l32 | aarch6432) arch=armv7 ;;
    *) echo "install_rust.sh: unsupported machine $(uname -m)" >&2; exit 1 ;;
esac
if [ -e /etc/alpine-release ] || (ldd --version 2>&1 | grep -qi musl); then libc=musl; else libc=gnu; fi
if [ "$arch" = armv7 ]; then libc="${libc}eabihf"; fi
target="$arch-unknown-linux-$libc"

case "$target" in
    x86_64-unknown-linux-gnu) sum=b1c8cb14e30889e7e2999e6b69e62d9e9b9ffc0f4df8180564d306d9680e6c55 ;;
    aarch64-unknown-linux-gnu) sum=9f608c142e0e38a78957d0661ba1dfaf0b6fb37184cfaa4b9a0aa57af6184282 ;;
    i686-unknown-linux-gnu) sum=ef58377096e940ed8ba0d7f8841e6d125922d9d218e04897a05b7f667cf6f5c5 ;;
    armv7-unknown-linux-gnueabihf) sum=3d5771c716551ee55368be40e02859705f06d725b31df07c15e3593be2d2a5de ;;
    x86_64-unknown-linux-musl) sum=1552169aba2836777136ccff7a381e95c17233b5d8250cd5e10ae3cb971bfcfc ;;
    aarch64-unknown-linux-musl) sum=956deacdc27ab82ae7ac821d5d3e9e95e4795d476d17efe99743bb8531ca1031 ;;
esac

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl --proto '=https' --tlsv1.2 -sSf -o "$tmp/rustup-init" \
    "https://static.rust-lang.org/rustup/archive/$RUSTUP/$target/rustup-init"
echo "$sum  $tmp/rustup-init" | sha256sum -c -
chmod +x "$tmp/rustup-init"
# The target is named because rustup would ask the kernel, which can be a 64-bit one.
"$tmp/rustup-init" -y --default-host "$target" --profile minimal --default-toolchain "$TOOLCHAIN" --component rust-src
