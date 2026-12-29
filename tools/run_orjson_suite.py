#!/usr/bin/env python
"""Run orjson's own test suite against braced.

    python tools/run_orjson_suite.py [--lib NAME] [pytest arguments]

The tests come from tools/fetch_test_data.py. They are copied to build/compat/, or to the directory
in BRACED_COMPAT_STAGE, next to a conftest.py that makes `import orjson` give braced.

The braced under test is the one this Python imports: from PYTHONPATH, else the installed one, else
the one that `make build` leaves in src/. `--lib orjson` runs the tests on orjson itself.
"""

import glob
import importlib.metadata
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import sysconfig

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.join(ROOT, "reference", "orjson-git")
STAGE = os.path.abspath(os.environ.get("BRACED_COMPAT_STAGE") or os.path.join(ROOT, "build", "compat"))

CONFTEST = '''\
import importlib
import os
import sys

_lib = importlib.import_module(os.environ.get("BRACED_COMPAT_LIB", "braced"))
sys.modules["orjson"] = _lib
'''

# These compare a name with "orjson" and cannot pass for another library.
NAMES = ("test/test_api.py::TestApi::test_dumps_module_str", "test/test_api.py::TestApi::test_loads_module_str",
         "test/test_fragment.py::TestFragment::test_fragment_repr")

# On free-threaded Python `loads` takes a memoryview and a bytearray, which the suite expects to be errors there.
FREE_THREADED = ("test/test_type.py::TestType::test_memoryview_loads_unsupported",
                 "test/test_type.py::TestType::test_bytesio_loads_unsupported")


def main():
    args = sys.argv[1:]
    lib = "braced"
    if "--lib" in args:
        i = args.index("--lib")
        lib = args[i + 1]
        del args[i:i + 2]
    if not os.path.isdir(os.path.join(REF, "test")):
        sys.exit(f"missing {REF}: run tools/fetch_test_data.py")

    # The tests run in another directory, where a relative path would lead nowhere.
    path = [os.path.abspath(p) for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    spec = importlib.util.find_spec(lib)
    where = spec.origin if spec else None
    if where is None and lib == "braced" and glob.glob(os.path.join(ROOT, "src", "braced", "_braced.*")):
        path.append(os.path.join(ROOT, "src"))
        where = os.path.join(ROOT, "src", "braced", "__init__.py")
    if where is None:
        sys.exit(f"{lib} is not installed" + (" and not built in src/: run `make build`" if lib == "braced" else ""))
    free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    if free_threaded and lib == "braced" and importlib.util.find_spec("numpy"):
        numpy = importlib.metadata.version("numpy")
        if tuple(int(n) for n in re.findall(r"\d+", numpy)[:3]) < (2, 4, 2):
            sys.exit(f"NumPy {numpy} is installed: on free-threaded Python, braced writes the arrays of NumPy 2.4.2 or newer")
    print(f"testing {os.path.abspath(where)}", flush=True)

    shutil.rmtree(os.path.join(STAGE, "test"), ignore_errors=True)
    shutil.copytree(os.path.join(REF, "test"), os.path.join(STAGE, "test"))
    data = os.path.join(STAGE, "data")
    if os.path.islink(data):
        os.remove(data)
    shutil.rmtree(data, ignore_errors=True)
    try:
        os.symlink(os.path.join(REF, "data"), data)
    except OSError:     # not every user of Windows may do that
        shutil.copytree(os.path.join(REF, "data"), data)
    with open(os.path.join(STAGE, "conftest.py"), "w") as f:
        f.write(CONFTEST)
    env = dict(os.environ, BRACED_COMPAT_LIB=lib, PYTHONPATH=os.pathsep.join(path))
    if lib != "orjson":
        leave_out = NAMES + (FREE_THREADED if free_threaded else ())
        args += [a for name in leave_out for a in ("--deselect", name)]
    cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--rootdir", STAGE,
           os.path.join(STAGE, "test")] + args
    return subprocess.call(cmd, cwd=STAGE, env=env)


if __name__ == "__main__":
    sys.exit(main())
