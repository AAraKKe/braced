"""Pythons that braced is not built for: each part of the build says so, instead of making a module with wrong structures."""
import os
import shutil
import subprocess
import sys

import pytest

import needs

MESSAGE = "free-threaded builds of Python on 64-bit systems only"
# The compilers run without the sanitizer that is loaded before Python: with it, rustc never ends on Linux.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "LD_PRELOAD"))}


def test_setup_refuses_free_threaded_builds_for_32_bits():
    code = """
import runpy, sys, sysconfig
sysconfig.get_config_vars()["Py_GIL_DISABLED"], sys.maxsize = 1, 2**31 - 1
sys.argv = ["setup.py", "--version"]
runpy.run_path("setup.py", run_name="__main__")
"""
    p = subprocess.run([sys.executable, "-c", code], cwd=needs.ROOT, capture_output=True, text=True)
    assert p.returncode != 0 and p.stderr.strip().endswith(MESSAGE)


def test_c_refuses_free_threaded_builds_for_32_bits(tmp_path):
    """With headers that have only what the check looks at."""
    def compile(pointer):
        (tmp_path / "Python.h").write_text(
            f"#define PY_VERSION_HEX 0x030E0BF0\n#define Py_GIL_DISABLED 1\n#define SIZEOF_VOID_P {pointer}\n", encoding="utf-8")
        (tmp_path / "check.c").write_text('#include "braced.h"\n', encoding="utf-8")
        output = ["/clang:-E"] if sys.platform == "win32" else ["-E"]
        return subprocess.run([needs.compiler(), *output, "-I" + str(tmp_path), "-I" + str(needs.ROOT / "csrc" / "common"), "check.c"],
                              cwd=tmp_path, env=ENV, capture_output=True, text=True, timeout=300)
    p = compile(4)
    assert p.returncode != 0 and MESSAGE in p.stderr
    assert MESSAGE not in compile(8).stderr


def test_rust_refuses_free_threaded_builds_for_32_bits(tmp_path):
    """The build script stops before it needs anything but these variables."""
    env = needs.rust_build().toolchain_env(ENV)
    if shutil.which("rustc", path=env.get("PATH")) is None:
        needs.missing("rustc")
    script = tmp_path / ("build.exe" if sys.platform == "win32" else "build")
    subprocess.run(["rustc", "--edition=2024", "-o", str(script), str(needs.ROOT / "rust" / "braced-py" / "build.rs")],
                   env=env, check=True, capture_output=True, timeout=300)
    env.update(BRACED_PYTHON_GIL_DISABLED="1", CARGO_CFG_TARGET_POINTER_WIDTH="32", OUT_DIR=str(tmp_path))
    p = subprocess.run([script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode != 0 and "without the GIL is supported on 64-bit systems only" in p.stderr
