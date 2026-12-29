"""Test the installed package, not the source tree: the test-suite, then orjson's own.

    python tools/test_installed.py [--wheel] [pytest arguments]

On a CPython release that csrc/loads/fastobj.h does not list, the direct construction of objects is
off. The loads tests then run a second time with it on: if they pass, the release can be listed.

With --wheel, which CI gives for the wheels it builds, also fails if the wheel lacks a fast path that its
Python version has: if it was built with a release that is not listed for its system, it has every fast
path off wherever it is installed, and a wheel built with an early release lacks those of later ones.
Wheels for 32-bit systems have no fast objects.
"""
import os
import platform
import signal
import subprocess
import sys
import sysconfig
from pathlib import Path

import braced

ROOT = Path(__file__).resolve().parent.parent


def run(*args, **env):
    print("+", *args, *(f"{k}={v}" for k, v in env.items()), flush=True)
    status = subprocess.call([sys.executable, *args], cwd=ROOT, env={**os.environ, **env})
    if status < 0:
        print(f"ended by {signal.Signals(-status).name}", flush=True)
    elif status >= 0x80000000 or status == 0x40000015:     # the latter from abort()
        print(f"ended by exception {status:#x}", flush=True)
    return status != 0


# The fast objects of the newest listed release of each version, which a wheel has to use when it is tested
# on the release it was built with. Then those that `dumps` reads directly.
NEWEST = {(3, 11): {"list", "dict"}}
ALL = {"list", "dict", "gc"}
READ = {(3, 11): {"fast_dicts"}, (3, 12): {"fast_dicts"}}
ALL_READ = {"fast_dicts", "fast_attributes"}
FREE_THREADED = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def lacking(version, core, dumps, free_threaded=FREE_THREADED):
    """What a wheel for this version of Python should use, but does not."""
    # The collector is another one without the GIL.
    objects = NEWEST.get(version, ALL - {"gc"} if free_threaded else ALL) - set(core.fast_objects)
    return sorted(objects) + sorted(name for name in READ.get(version, ALL_READ) if getattr(dumps, name) is not True)


def main():
    wheel = sys.argv[1:2] == ["--wheel"]
    args = sys.argv[1 + wheel:]
    where = Path(braced.__file__).resolve()
    if ROOT / "src" in where.parents:
        sys.exit(f"{where} is the source tree")
    core = braced._braced
    print(f"{where.parent}\n{platform.platform()} {platform.machine()}, Python {sys.version}\n"
          f"fast objects {core.fast_objects}, off {dict(core.fast_objects_off)}\n"
          f"dumps: fast_dicts {braced._dumps_rs.fast_dicts}, fast_attributes {braced._dumps_rs.fast_attributes}\n"
          f"built with {core.built_with:#010x}, listed as tested: {core.built_with_tested_release}", flush=True)
    # `make test` covers the tests that rebuild the C module. Here they would take most of the time.
    os.environ["BRACED_INSTALLED_ONLY"] = "1"
    tests = ["-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "-n", "auto"]
    failed = run(*tests, *(args or ["tests"]))
    # On 32-bit systems there are no fast objects. The list of releases decides there only whether dumps reads the counter of
    # Py_EnterRecursiveCall, before 3.12.
    is_32bit = sys.maxsize < 2**32
    list_matters = not is_32bit or sys.version_info < (3, 12)
    if "untested version" in core.fast_objects_off.values() or is_32bit and list_matters and not core.layouts_allowed:
        both = [str(p.relative_to(ROOT)) for name in ("loads", "dumps") for p in sorted(ROOT.glob(f"tests/**/test_{name}*.py"))]
        failed |= run(*tests, *both, BRACED_UNTESTED_OBJECTS="1")
    failed |= run("tools/run_orjson_suite.py", "-q")
    missing = lacking(sys.version_info[:2], core, braced._dumps_rs)
    if is_32bit:
        missing = []
        if core.fast_objects:       # their layouts are those of 64-bit systems
            failed = True
            print(f"The fast objects {core.fast_objects} are on in a 32-bit Python.", flush=True)
    if wheel and list_matters and core.built_with_tested_release is not True:
        failed = True
        print("This wheel was built with a CPython release that csrc/loads/fastobj.h does not list for this system, or "
              "with a build that has no fast objects, so every path that depends on the list is off in it. List the release "
              "(docs/building.md) or build with a listed one.", flush=True)
    elif wheel and missing:
        failed = True
        print(f"This wheel does not use {missing}, which later releases of Python "
              f"{sys.version_info.major}.{sys.version_info.minor} have. Build it with one of those.", flush=True)
    sys.exit(failed)


if __name__ == "__main__":
    main()
