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
import sys
import sysconfig
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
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
    wheels = machine in ("x86_64", "aarch64", "arm64", "AMD64") or machine == "ARM64" and sys.version_info >= (3, 11)
    if not wheels and importlib.util.find_spec("numpy") is None:
        pytest.skip("NumPy has no wheels for this platform", allow_module_level=True)
    return module("numpy")


def data():
    """What tools/fetch_test_data.py downloads."""
    if not (ROOT / "reference/orjson-git/data").is_dir() or not (ROOT / "bench/data/twitter.json").is_file():
        missing("the test data (python tools/fetch_test_data.py)")


def compiler():
    """Path of a C compiler."""
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    return cc or missing("a C compiler")


def build():
    """Whatever it takes to build the C module with setup.py."""
    module("setuptools")
    if shutil.which((os.environ.get("CC") or sysconfig.get_config_var("CC")).split()[0]) is None:
        missing("a C compiler")


def libpython():
    """Compiler arguments for a program that embeds this Python."""
    var = sysconfig.get_config_var
    name = "python" + var("LDVERSION")
    suffix = "dylib" if sys.platform == "darwin" else "so"
    for folder in (Path(sys.base_prefix, "lib"), var("LIBDIR"), var("LIBPL")):
        if folder and Path(folder, f"lib{name}.{suffix}").exists():
            return ["-I" + sysconfig.get_path("include"), f"-L{folder}", f"-l{name}", f"-Wl,-rpath,{folder}"]
    missing("Python as a shared library")
