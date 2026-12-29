"""What some tests need besides braced and pytest.

A test whose need is missing is skipped. With BRACED_REQUIRE_ALL=1, which CI sets, it fails instead,
so that a test does not stop running without anyone noticing. Tests that are for some Python
versions or platforms only are skipped in both cases, with the usual marks.

Except for `module` and `numpy`, call these inside of a test or a fixture.
"""

import importlib
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
# Has CPython take everything from malloc. A free-threaded Python does not know that setting.
FROM_MALLOC = {} if FREE_THREADED else {"PYTHONMALLOC": "malloc"}
REQUIRE_ALL = os.environ.get("BRACED_REQUIRE_ALL", "") not in ("", "0")


def missing(what):
    if REQUIRE_ALL:
        pytest.fail(f"needs {what}, and BRACED_REQUIRE_ALL is set", pytrace=False)
    pytest.skip(f"needs {what}", allow_module_level=True)


def module(name):
    """The imported module. At the top of a file, all its tests need it."""
    try:
        return importlib.import_module(name)
    except ImportError:
        pass
    missing(f"the module {name} (pip install --group test)")


def numpy():
    """NumPy. Where it has no wheels, see the group `test` in pyproject.toml, its absence is no mistake."""
    machine = platform.machine()
    wheels = sys.maxsize > 2**32 and machine in ("x86_64", "aarch64", "arm64", "AMD64", "ARM64")
    if not wheels and importlib.util.find_spec("numpy") is None:
        version = "{}.{}".format(*sys.version_info)
        bits = 64 if sys.maxsize > 2**32 else 32
        pytest.skip(f"NumPy has no wheels for {bits}-bit Python {version} on {sys.platform} {machine}", allow_module_level=True)
    np = module("numpy")
    if FREE_THREADED and np.lib.NumpyVersion(np.__version__) < "2.4.2":
        missing("NumPy 2.4.2 or newer: without the GIL, dumps leaves the arrays of older versions to default")
    return np


def data():
    """What tools/fetch_test_data.py downloads."""
    if not (ROOT / "reference/orjson-git/data").is_dir() or not (ROOT / "bench/data/twitter.json").is_file():
        missing("the test data (python tools/fetch_test_data.py)")


def memory_fault(status):
    """Whether the exit status of a child means a crash. It may be the number of a signal, from a
    handler that exits like that. On Windows it is the code of the exception, 0xC0000005 or so, where
    SIGABRT is 22 and abort() may end with STATUS_FATAL_APP_EXIT."""
    return status < 0 or status in (4, 5, 6, 7, 8, 10, 11, 12, 22, 0x40000015) or status >= 0x80000000


def rust_build():
    """The module rust/build.py."""
    spec = importlib.util.spec_from_file_location("braced_rust_build", ROOT / "rust" / "build.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def compiler():
    """Path of a C compiler."""
    if sys.platform == "win32":
        try:
            return rust_build().clang_cl()
        except SystemExit:
            missing("clang-cl")
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    return cc or missing("a C compiler")


def build():
    """Whatever it takes to build the C module with setup.py."""
    module("setuptools")
    if sys.platform == "win32":
        compiler()
    elif shutil.which((os.environ.get("CC") or sysconfig.get_config_var("CC")).split()[0]) is None:
        missing("a C compiler")


def _build_windows(source, out, *args):
    out = str(Path(out).absolute())
    if FREE_THREADED:       # the headers are those of both builds, and choose the objects and the library by this
        args = ("/DPy_GIL_DISABLED=1", *args)
    subprocess.run([compiler(), "/nologo", "--target=" + rust_build().target(os.environ), "/std:c11", "/O1", "/W3", "/MD",
                    "/I" + sysconfig.get_path("include"), f"/Fo{out}.obj", f"/Fe{out}", str(source), "-fuse-ld=lld",
                    *args, "/link", "/NOIMPLIB", "/LIBPATH:" + str(Path(sys.base_exec_prefix, "libs"))], check=True)
    return out


def library(source, folder, *flags):
    """Compiles a C file that uses Python's API to a library for ctypes. Returns its path. `flags` are
    for GCC and Clang."""
    if sys.platform == "win32":
        return _build_windows(source, Path(folder, Path(source).stem + ".dll"), "/LD")
    out = Path(folder, Path(source).stem + ".so")
    # not a bundle, which cannot be preloaded
    link = ["-dynamiclib", "-undefined", "dynamic_lookup"] if sys.platform == "darwin" else ["-shared"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("DYLD_")}
    subprocess.run([compiler(), "-std=c11", "-O1", "-fPIC", *link, "-I" + sysconfig.get_path("include"),
                    *flags, str(source), "-o", str(out)], env=env, check=True)
    return str(out)


def preload(library):
    """The environment variable that has a child process load `library` before all others."""
    return {"DYLD_INSERT_LIBRARIES" if sys.platform == "darwin" else "LD_PRELOAD": library}


def host(source, out, *flags, windows=()):
    """Compiles a C program that embeds this Python. Returns its path. `flags` are for GCC and
    Clang, `windows` for clang-cl."""
    if sys.platform == "win32":
        return _build_windows(source, f"{out}.exe", *windows)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "LD_PRELOAD"))}
    subprocess.run([compiler(), "-O1", *flags, str(source), "-o", str(out), *libpython()], check=True, env=env)
    return str(out)


def host_env(env):
    """`env`, with what a program from `host` needs to find Python."""
    env = dict(env, PYTHONHOME=sys.base_prefix)
    if sys.platform == "win32":
        env["PATH"] = sys.base_prefix + os.pathsep + env.get("PATH", "")
    return env


def libpython():
    """Compiler arguments for a program that embeds this Python."""
    var = sysconfig.get_config_var
    name = "python" + var("LDVERSION")
    suffix = "dylib" if sys.platform == "darwin" else "so"
    for folder in (Path(sys.base_prefix, "lib"), var("LIBDIR"), var("LIBPL")):
        if folder and Path(folder, f"lib{name}.{suffix}").exists():
            return ["-I" + sysconfig.get_path("include"), f"-L{folder}", f"-l{name}", f"-Wl,-rpath,{folder}"]
    missing("Python as a shared library")
