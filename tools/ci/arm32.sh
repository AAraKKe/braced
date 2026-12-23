#!/bin/sh
# Lets a 64-bit Arm machine run programs for 32-bit Arm. Some of GitHub's processors do it themselves
# (Neoverse-N2), others cannot (Neoverse-V3) and get QEMU, from the image that Docker recommends for it.
# With QEMU everything is several times slower, and EMULATED=true is set for the next steps of the job.
set -eu
[ "$(uname -m)" = aarch64 ] || exit 0
lscpu | grep "Model name" || true
if setarch linux32 true 2> /dev/null; then
    echo "runs 32-bit programs itself"
else
    echo "needs QEMU"
    docker run --rm --privileged \
        tonistiigi/binfmt:qemu-v10.2.3@sha256:400a4873b838d1b89194d982c45e5fb3cda4593fbfd7e08a02e76b03b21166f0 --install arm
    if [ -n "${GITHUB_ENV:-}" ]; then echo EMULATED=true >> "$GITHUB_ENV"; fi
fi
