"""Test the installed package, not the source tree: the test-suite, then orjson's own.

    python tools/test_installed.py [pytest arguments]

On a CPython release that csrc/loads/fastobj.h does not list, the direct construction of objects is
off. The loads tests then run a second time with it on: if they pass, the release can be listed.
"""
import os
import platform
import signal
import subprocess
import sys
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


def main():
    where = Path(braced.__file__).resolve()
    if ROOT / "src" in where.parents:
        sys.exit(f"{where} is the source tree")
    core = braced._braced
    print(f"{where.parent}\n{platform.platform()} {platform.machine()}, Python {sys.version}\n"
          f"fast objects {core.fast_objects}, off {dict(core.fast_objects_off)}", flush=True)
    # `make test` covers the tests that rebuild the C module. Here they would take most of the time.
    os.environ["BRACED_INSTALLED_ONLY"] = "1"
    tests = ["-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "-n", "auto"]
    failed = run(*tests, *(sys.argv[1:] or ["tests"]))
    if "untested version" in core.fast_objects_off.values():
        both = [str(p.relative_to(ROOT)) for name in ("loads", "dumps") for p in sorted(ROOT.glob(f"tests/**/test_{name}*.py"))]
        failed |= run(*tests, *both, BRACED_UNTESTED_OBJECTS="1")
    failed |= run("tools/run_orjson_suite.py", "-q")
    sys.exit(failed)


if __name__ == "__main__":
    main()
