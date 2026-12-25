"""Builds and runs fuzz/dumps_kernels.c under ASan + UBSan: kernels never read outside the source
string or write outside their stated bound, and SIMD equals the portable code."""

import os
import platform
import subprocess
import sys
import sysconfig
import warnings
from pathlib import Path

import pytest

import needs

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def sanitizing_compiler():
    """GCC's sanitizer runtimes are separate packages on many systems."""
    cc = needs.compiler()
    p = subprocess.run([cc, "-fsanitize=address,undefined", "-x", "c", "-", "-o", os.devnull],
                       input="int main(void) { return 0; }", capture_output=True, text=True)
    return cc if p.returncode == 0 else needs.missing("a C compiler with ASan and UBSan")


def kernels_on_windows(tmp_path, defines):
    if platform.machine().upper() == "ARM64":
        pytest.skip("Clang has no AddressSanitizer for Windows on Arm")
    exe = needs.host(Path(ROOT, "fuzz", "dumps_kernels.c"), tmp_path / "kernels", windows=[
        "-fsanitize=address,undefined", "-fno-sanitize-recover=undefined", *("/D" + d for d in defines),
        "/I" + os.path.join(ROOT, "csrc", "common"), "/I" + os.path.join(ROOT, "csrc", "dumps")])
    folder = subprocess.run([needs.compiler(), "/clang:-print-file-name=clang_rt.asan_dynamic-x86_64.dll"],
                            capture_output=True, text=True).stdout.strip()
    env = needs.host_env(dict(os.environ, ASAN_OPTIONS="abort_on_error=0:detect_stack_use_after_return=0"))
    env["PATH"] = os.path.dirname(folder) + os.pathsep + env["PATH"]
    p = subprocess.run([exe, os.environ.get("BRACED_KERNEL_ITERATIONS", "50000")], capture_output=True, text=True, env=env)
    assert p.returncode == 0, (p.returncode, folder, p.stderr[-4000:])


@pytest.mark.parametrize("defines", [(), ("BRACED_NO_SIMD",),
                                     ("BRACED_NO_SIMD", "BRACED_NO_INT128")])
def test_kernels(tmp_path, defines):
    if sys.platform == "win32":
        return kernels_on_windows(tmp_path, defines)
    cc, exe = sanitizing_compiler(), tmp_path / "kernels"
    # A sanitizer runtime preloaded for the interpreter must not end up in the compiler: GCC leaks.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "LD_PRELOAD"))}
    # The last one is off on macOS anyway, and takes 70 times as long with GCC on Linux.
    env["ASAN_OPTIONS"] = "abort_on_error=0:full_address_space=1:detect_stack_use_after_return=0"
    subprocess.run(
        [cc, "-std=c11", "-g", "-O1", "-fsanitize=address,undefined",
         "-fno-sanitize-recover=undefined", *("-D" + d for d in defines),
         "-I" + sysconfig.get_path("include"), "-Icsrc/common", "-Icsrc/dumps",
         "fuzz/dumps_kernels.c", "-o", str(exe)],
        cwd=ROOT, env=env, check=True)
    command = [str(exe), os.environ.get("BRACED_KERNEL_ITERATIONS", "50000")]
    p = subprocess.run(command, capture_output=True, text=True, env=env)
    if "LeakSanitizer has encountered a fatal error" in p.stderr:
        # It cannot look for leaks where it cannot stop the process, as under QEMU.
        warnings.warn("LeakSanitizer cannot run here: tested without its check")
        env["ASAN_OPTIONS"] += ":detect_leaks=0"
        p = subprocess.run(command, capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr[-4000:]
